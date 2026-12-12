"""Consumer binding of the Tier 2 provider: anonymous sessions, uniform 404s and DSP JSON errors."""

import asyncio
import logging
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Self

import pytest
from httk.core import Dataset, DatasetDistribution, Service
from httk.serve.jsondata import JsonValue
from prototype_app import create_prototype_app
from starlette.testclient import TestClient
from starlette.types import Receive, Scope, Send
from starlette.websockets import WebSocketDisconnect
from startup_prototype import DATASET4 as DATASET4_FILE
from startup_prototype import PARTNER_SERVICE

from mc_server.anonymous_session import AnonymousSessions, SessionIdentity
from mc_server.dsp.errors import DSP_CONTEXT, DspProtocolError
from mc_server.limits import Limits
from mc_server.profiles import DCAT_AP_MEDIA_TYPE
from mc_server.publications import IANA_MEDIA_TYPE_CSV, MCDSPDatasetPublication, MCDSPPublicationRecord
from mc_server.tier2 import Tier2Provider, create_tier2_app
from mc_server.tier2.api import _dsp_app
from mc_server.tier2.connector.service import HTTP_ENDPOINT_TYPE
from mc_server.tier2.validation import mcdsp_contract

BASE = "https://provider.example"
KEY = bytes(range(32, 64))
START = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)
DATASET = f"{BASE}/datasets/dataset1"
CSV = "http://publications.europa.eu/resource/authority/file-type/CSV"
CALLBACK = "https://consumer.example/callback"
MISSING = "urn:uuid:00000000-0000-4000-8000-000000000000"
ERROR_SCHEMAS = {
    "CatalogError": "https://w3id.org/dspace/2025/1/catalog/catalog-error-schema.json",
    "ContractNegotiationError": "https://w3id.org/dspace/2025/1/negotiation/contract-negotiation-error-schema.json",
    "TransferError": "https://w3id.org/dspace/2025/1/transfer/transfer-error-schema.json",
}
OFFER: dict[str, JsonValue] = {
    "@id": f"{DATASET}#offer",
    "@type": "Offer",
    "target": DATASET,
    "permission": [{"action": "use"}],
}


def _message(type_name: str, **members: JsonValue) -> dict[str, JsonValue]:
    return {"@context": [DSP_CONTEXT], "@type": type_name, **members}


def _wire(response, *, ignore: tuple[str, ...] = ()) -> tuple[object, ...]:
    """Return what a client can observe of a response, for byte-for-byte comparisons.

    Every header but ``date`` and ``server`` counts, so a difference in any of them shows.
    """
    skipped = {"date", "server", *ignore}
    headers = sorted((name, value) for name, value in response.headers.multi_items() if name not in skipped)
    return (response.status_code, response.content, tuple(headers))


def _validated_error(response) -> dict[str, JsonValue]:
    """Return a JSON DSP error body after validating it against its vendored schema."""
    assert response.headers["content-type"] == "application/json"
    document = response.json()
    mcdsp_contract().validate(ERROR_SCHEMAS[document["@type"]], document)
    return document


@dataclass
class Harness:
    """One composed application with a fixed session key, a settable clock and recorded callbacks."""

    now: datetime = START
    fail_callbacks: bool = False
    hold_terminations: bool = False
    gate: asyncio.Event | None = None
    """While set to an unset event, start callbacks wait for it before answering."""
    limits: Limits | None = None
    base_url: str = BASE
    """The prototype's public origin, as configured: with or without a trailing slash."""
    callbacks: list[tuple[str, dict[str, JsonValue]]] = field(default_factory=list)

    def __post_init__(self) -> None:
        async def sender(url: str, message: dict[str, JsonValue]) -> int:
            self.callbacks.append((url, message))
            if self.hold_terminations and "Termination" in str(message["@type"]):
                await asyncio.Event().wait()
            if self.gate is not None and message["@type"] == "TransferStartMessage":
                await self.gate.wait()
            return 503 if self.fail_callbacks else 204

        self.sessions = AnonymousSessions(key=KEY, clock=lambda: self.now)
        self.app = create_prototype_app(
            self.base_url, callback_sender=sender, sessions=self.sessions, limits=self.limits
        )
        self.provider: Tier2Provider = self.app.state.provider
        self.client = TestClient(self.app, follow_redirects=False)

    def __enter__(self) -> Self:
        self.client.__enter__()
        return self

    def __exit__(self, *exc_info: object) -> None:
        if self.gate is not None and self.client.portal is not None:
            self.client.portal.call(self.gate.set)  # a failed test never leaves a held start hanging
        self.client.__exit__(*exc_info)

    def token(self) -> str:
        response = self.client.post("/mc-anonymous-session/")
        assert response.status_code == 200
        return response.json()["access_token"]

    def identity(self, token: str) -> str:
        identity = self.sessions.authenticate(f"Bearer {token}")
        assert identity is not None
        return identity.party

    def drain(self) -> None:
        self.client.portal.call(self.provider.connector.drain_automatic)  # type: ignore[union-attr]

    def sweep(self) -> None:
        """Run one expiry sweep and wait for the terminations it started."""
        self.call(self.provider.connector.terminate_expired)
        self.drain()

    def call(self, action: Callable[[], object]) -> None:
        async def run() -> None:
            await action()  # type: ignore[misc]

        self.client.portal.call(run)  # type: ignore[union-attr]

    def negotiate(
        self, token: str, consumer_pid: str = "c1", *, automatic: bool = True, offer: dict[str, JsonValue] = OFFER
    ) -> str:
        self.provider.connector.automatic_progression = automatic
        response = self.client.post(
            "/dsp/2025-1/negotiations/request",
            json=_message("ContractRequestMessage", consumerPid=consumer_pid, callbackAddress=CALLBACK, offer=offer),
            headers=_bearer(token),
        )
        assert response.status_code == 201, response.text
        self.drain()
        return response.json()["providerPid"]

    def finalize(self, token: str, consumer_pid: str = "c1", *, offer: dict[str, JsonValue] = OFFER) -> tuple[str, str]:
        """Negotiate, verify and finalize through HTTP; return the process and agreement identifiers."""
        pid = self.negotiate(token, consumer_pid, offer=offer)
        agreement = self.callbacks[-1][1]["agreement"]
        assert isinstance(agreement, dict)
        response = self.client.post(
            f"/dsp/2025-1/negotiations/{pid}/agreement/verification",
            json=_message("ContractAgreementVerificationMessage", providerPid=pid, consumerPid=consumer_pid),
            headers=_bearer(token),
        )
        assert response.status_code == 200, response.text
        self.drain()
        assert self.negotiation_state(token, pid) == "FINALIZED"
        return pid, str(agreement["@id"])

    def transfer(self, token: str, agreement: str, consumer_pid: str = "t1", *, automatic: bool = True):
        self.provider.connector.automatic_progression = automatic
        response = self.client.post(
            "/dsp/2025-1/transfers/request",
            json=_message(
                "TransferRequestMessage",
                consumerPid=consumer_pid,
                callbackAddress=CALLBACK,
                agreementId=agreement,
                format=CSV,
            ),
            headers=_bearer(token),
        )
        self.drain()
        return response

    def negotiation_state(self, token: str, pid: str) -> str:
        response = self.client.get(f"/dsp/2025-1/negotiations/{pid}", headers=_bearer(token))
        assert response.status_code == 200, response.text
        return response.json()["state"]

    def transfer_state(self, token: str, pid: str) -> str:
        response = self.client.get(f"/dsp/2025-1/transfers/{pid}", headers=_bearer(token))
        assert response.status_code == 200, response.text
        return response.json()["state"]


def _bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _expired_token() -> str:
    """A token under the harness key that expired before the harness clock starts."""
    issued = AnonymousSessions(key=KEY, lifetime=timedelta(seconds=60), clock=lambda: START - timedelta(hours=1))
    return issued.issue()


def _tampered(token: str) -> str:
    middle = len(token) // 2
    return token[:middle] + ("A" if token[middle] != "A" else "B") + token[middle + 1 :]


def test_full_http_flow_with_a_session_token_binds_the_agreement_to_the_session() -> None:
    """Automatic agreement, verification, finalization, transfer request and start, all through HTTP."""
    with Harness() as harness:
        token = harness.token()
        pid, agreement_id = harness.finalize(token)
        agreement = next(message for _url, message in harness.callbacks if "agreement" in message)["agreement"]
        assert isinstance(agreement, dict)
        assert agreement["assignee"] == harness.identity(token)
        assert agreement["assignee"] != token and token not in str(harness.callbacks)
        assert [message["@type"] for _url, message in harness.callbacks] == [
            "ContractAgreementMessage",
            "ContractNegotiationEventMessage",
        ]
        response = harness.transfer(token, agreement_id)
        assert response.status_code == 201, response.text
        assert response.headers["cache-control"] == "no-store"
        transfer = response.json()["providerPid"]
        assert transfer.startswith("urn:uuid:") and "/" not in transfer
        assert harness.transfer_state(token, transfer) == "STARTED"
        start = harness.callbacks[-1][1]
        assert start["@type"] == "TransferStartMessage"
        assert start["dataAddress"] == {
            "@type": "DataAddress",
            "endpointType": "https://w3id.org/idsa/v4.1/HTTP",
            "endpoint": f"{BASE}/files/dataset1.csv",
        }
        assert pid != transfer


_NEGOTIATION_EVENT = _message(
    "ContractNegotiationEventMessage", providerPid="{pid}", consumerPid="c1", eventType="ACCEPTED"
)
_TRANSFER_COMPLETION = _message("TransferCompletionMessage", providerPid="{pid}", consumerPid="t1")


_REALM = 'Bearer realm="tag:materialscommons.eu,2026:dsp/prototype-anonymous-session"'
_REQUIRED = (401, _REALM, "authentication-required")
_INVALID = (
    401,
    f'{_REALM}, error="invalid_token", error_description="the access token is not a valid anonymous-session token"',
    "invalid_token",
)
_EXPIRED = (
    401,
    f'{_REALM}, error="invalid_token", error_description="the access token expired; obtain a new session"',
    "invalid_token",
)
_DUPLICATED = (
    400,
    f'{_REALM}, error="invalid_request", error_description="send exactly one Authorization field"',
    "invalid_request",
)
_EMPTY = (
    400,
    f'{_REALM}, error="invalid_request", error_description="the Bearer credential holds no token"',
    "invalid_request",
)


def _request(endpoint: str, negotiation: str, transfer: str, agreement: str):
    return {
        "negotiation_request": (
            "POST",
            "/dsp/2025-1/negotiations/request",
            _message("ContractRequestMessage", consumerPid="c9", callbackAddress=CALLBACK, offer=OFFER),
        ),
        "negotiation_state": ("GET", f"/dsp/2025-1/negotiations/{negotiation}", None),
        "negotiation_event": (
            "POST",
            f"/dsp/2025-1/negotiations/{negotiation}/events",
            {**_NEGOTIATION_EVENT, "providerPid": negotiation, "consumerPid": "c2"},
        ),
        "transfer_request": (
            "POST",
            "/dsp/2025-1/transfers/request",
            _message(
                "TransferRequestMessage",
                consumerPid="t9",
                callbackAddress=CALLBACK,
                agreementId=agreement,
                format=CSV,
            ),
        ),
        "transfer_state": ("GET", f"/dsp/2025-1/transfers/{transfer}", None),
        "transfer_completion": (
            "POST",
            f"/dsp/2025-1/transfers/{transfer}/completion",
            {**_TRANSFER_COMPLETION, "providerPid": transfer},
        ),
    }[endpoint]


_ENDPOINTS = [
    "negotiation_request",
    "negotiation_state",
    "negotiation_event",
    "transfer_request",
    "transfer_state",
    "transfer_completion",
]


@pytest.mark.parametrize("endpoint", _ENDPOINTS)
def test_authentication_failures_get_an_rfc6750_challenge_that_ignores_the_addressed_process(endpoint: str) -> None:
    """Missing, foreign-scheme, malformed, tampered, expired or duplicated authorizations (RFC 6750, Section 3).

    The answer is the same whether the addressed process exists or not, and comes before the body is read.
    """
    with Harness() as harness, Harness() as empty:
        owner = harness.token()
        foreign = harness.token()
        _pid, agreement = harness.finalize(owner)
        transfer = harness.transfer(owner, agreement).json()["providerPid"]
        negotiation = harness.negotiate(owner, "c2")
        method, path, body = _request(endpoint, negotiation, transfer, agreement)
        variants: list[tuple[list[tuple[str, str]], tuple[int, str, str]]] = [
            ([], _REQUIRED),
            ([("Authorization", "")], _REQUIRED),
            ([("Authorization", owner)], _REQUIRED),
            ([("Authorization", f"Basic {owner}")], _REQUIRED),
            ([("Authorization", "Bearer")], _EMPTY),
            ([("Authorization", "bearer \t ")], _EMPTY),
            ([("Authorization", f"Bearer\t{owner}")], _INVALID),
            ([("Authorization", f"Bearer {owner}x")], _INVALID),
            ([("Authorization", f"bearer {_tampered(owner)}")], _INVALID),
            ([("Authorization", f"Bearer {_expired_token()}")], _EXPIRED),
            ([("Authorization", f"Bearer {owner}"), ("Authorization", f"Bearer {owner}")], _DUPLICATED),
            ([("Authorization", ""), ("Authorization", f"Bearer {owner}")], _DUPLICATED),
            ([("Authorization", f"Bearer {owner}"), ("Authorization", f"Bearer {foreign}")], _DUPLICATED),
        ]
        callbacks = len(harness.callbacks)
        for headers, (status, challenge, code) in variants:
            responses = [harness.client.request(method, path, json=body, headers=headers)]
            responses.append(empty.client.request(method, path, json=body, headers=headers))
            if method == "POST":
                responses.append(
                    harness.client.post(
                        path, content=b"{not json", headers=[*headers, ("Content-Type", "application/json")]
                    )
                )
            assert len({_wire(response) for response in responses}) == 1, headers
            response = responses[0]
            assert response.status_code == status, (headers, response.text)
            assert response.headers["www-authenticate"] == challenge
            assert response.headers["cache-control"] == "no-store"
            document = _validated_error(response)
            assert document["code"] == code
            assert document["consumerPid"] == ""
        harness.drain()
        assert len(harness.callbacks) == callbacks
        assert harness.negotiation_state(owner, negotiation) == "AGREED"
        assert harness.transfer_state(owner, transfer) == "STARTED"


@pytest.mark.parametrize("endpoint", [endpoint for endpoint in _ENDPOINTS if endpoint != "negotiation_request"])
def test_an_authenticated_party_gets_the_same_404_for_foreign_and_unknown_processes(endpoint: str) -> None:
    """DSP: "If the client is not authorized, the Consumer or Provider MUST return an HTTP 404 (Not Found) response"."""
    with Harness() as harness, Harness() as empty:
        owner = harness.token()
        foreign = harness.token()
        _pid, agreement = harness.finalize(owner)
        transfer = harness.transfer(owner, agreement).json()["providerPid"]
        negotiation = harness.negotiate(owner, "c2")
        method, path, body = _request(endpoint, negotiation, transfer, agreement)
        callbacks = len(harness.callbacks)
        # A foreign session, and the owner's own session where the process or agreement does not exist.
        responses = [
            harness.client.request(method, path, json=body, headers=_bearer(foreign)),
            empty.client.request(method, path, json=body, headers=_bearer(owner)),
        ]
        if endpoint == "transfer_request":
            responses.append(
                harness.client.request(method, path, json={**body, "agreementId": MISSING}, headers=_bearer(owner))  # type: ignore[dict-item]
            )
        elif method == "POST":
            # The ownership check runs before body validation: a malformed body is a 404, not a 400.
            responses.append(
                harness.client.post(
                    path, content=b"{not json", headers={**_bearer(foreign), "Content-Type": "application/json"}
                )
            )
        for response in responses:
            assert response.status_code == 404, response.text
            assert response.headers["cache-control"] == "no-store"
            assert "www-authenticate" not in response.headers
            document = _validated_error(response)
            assert document["code"] == "not-found"
            assert document["consumerPid"] == ""
        assert len({_wire(response) for response in responses}) == 1
        harness.drain()
        assert len(harness.callbacks) == callbacks
        assert harness.negotiation_state(owner, negotiation) == "AGREED"
        assert harness.transfer_state(owner, transfer) == "STARTED"


@dataclass(frozen=True)
class _Case:
    operation: str
    method: str
    path: str
    body: dict[str, JsonValue] | None
    setup: str

    @property
    def connector_method(self) -> str:
        """Name of the connector operation the route binds."""
        return {
            "negotiation_state": "get_negotiation",
            "negotiation_counter_request": "counter_request",
            "negotiation_event": "negotiation_event",
            "agreement_verification": "verify_agreement",
            "negotiation_termination": "receive_negotiation_termination",
            "negotiation_termination_out_of_sync": "receive_negotiation_termination",
            "transfer_state": "get_transfer",
            "transfer_start": "resume_transfer",
            "transfer_suspension": "receive_transfer_suspension",
            "transfer_completion": "receive_transfer_completion",
            "transfer_termination": "receive_transfer_termination",
            "transfer_termination_out_of_sync": "receive_transfer_termination",
        }[self.operation]


_CASES = [
    _Case("negotiation_state", "GET", "/dsp/2025-1/negotiations/{pid}", None, "agreed"),
    _Case(
        "negotiation_counter_request",
        "POST",
        "/dsp/2025-1/negotiations/{pid}/request",
        _message("ContractRequestMessage", providerPid="{pid}", consumerPid="c1", offer=OFFER),
        "offered",
    ),
    _Case("negotiation_event", "POST", "/dsp/2025-1/negotiations/{pid}/events", _NEGOTIATION_EVENT, "offered"),
    _Case(
        "agreement_verification",
        "POST",
        "/dsp/2025-1/negotiations/{pid}/agreement/verification",
        _message("ContractAgreementVerificationMessage", providerPid="{pid}", consumerPid="c1"),
        "agreed",
    ),
    _Case(
        "negotiation_termination",
        "POST",
        "/dsp/2025-1/negotiations/{pid}/termination",
        _message("ContractNegotiationTerminationMessage", providerPid="{pid}", consumerPid="c1", code="stop"),
        "agreed",
    ),
    _Case(
        "negotiation_termination_out_of_sync",
        "POST",
        "/dsp/2025-1/negotiations/{pid}/termination",
        _message("ContractNegotiationTerminationMessage", providerPid="{pid}", consumerPid="c1", code="stop"),
        "negotiation_out_of_sync",
    ),
    _Case("transfer_state", "GET", "/dsp/2025-1/transfers/{pid}", None, "started"),
    _Case(
        "transfer_start",
        "POST",
        "/dsp/2025-1/transfers/{pid}/start",
        _message("TransferStartMessage", providerPid="{pid}", consumerPid="t1"),
        "suspended",
    ),
    _Case(
        "transfer_suspension",
        "POST",
        "/dsp/2025-1/transfers/{pid}/suspension",
        _message("TransferSuspensionMessage", providerPid="{pid}", consumerPid="t1", code="pause"),
        "started",
    ),
    _Case("transfer_completion", "POST", "/dsp/2025-1/transfers/{pid}/completion", _TRANSFER_COMPLETION, "started"),
    _Case(
        "transfer_termination",
        "POST",
        "/dsp/2025-1/transfers/{pid}/termination",
        _message("TransferTerminationMessage", providerPid="{pid}", consumerPid="t1", code="stop"),
        "started",
    ),
    _Case(
        "transfer_termination_out_of_sync",
        "POST",
        "/dsp/2025-1/transfers/{pid}/termination",
        _message("TransferTerminationMessage", providerPid="{pid}", consumerPid="t1", code="stop"),
        "transfer_out_of_sync",
    ),
]


def _prepare(harness: Harness, owner: str, setup: str) -> tuple[str, Callable[[], str]]:
    """Bring one of the owner's processes into the case's state; return its identifier and a state reader."""
    connector = harness.provider.connector
    if setup in {"agreed", "offered", "negotiation_out_of_sync"}:
        pid = harness.negotiate(owner, automatic=setup == "agreed")
        if setup == "offered":
            harness.call(lambda: connector.send_offer(pid))
        elif setup == "negotiation_out_of_sync":
            harness.fail_callbacks = True
            with pytest.raises(DspProtocolError):
                harness.call(lambda: connector.send_agreement(pid))
            harness.fail_callbacks = False
        return pid, lambda: harness.negotiation_state(owner, pid)
    _negotiation, agreement = harness.finalize(owner)
    response = harness.transfer(owner, agreement, automatic=setup != "transfer_out_of_sync")
    assert response.status_code == 201, response.text
    pid = response.json()["providerPid"]
    if setup == "suspended":
        harness.call(lambda: connector.suspend_transfer(pid))
    elif setup == "transfer_out_of_sync":
        harness.fail_callbacks = True
        with pytest.raises(DspProtocolError):
            harness.call(lambda: connector.start_transfer(pid))
        harness.fail_callbacks = False
    return pid, lambda: harness.transfer_state(owner, pid)


@pytest.mark.parametrize("case", _CASES, ids=[case.operation for case in _CASES])
def test_consumer_operations_only_reach_the_owners_processes(case: _Case) -> None:
    """A second session gets the unknown-process 404 on every operation, and the process is untouched."""
    with Harness() as harness, Harness() as empty:
        owner, foreign = harness.token(), harness.token()
        pid, state = _prepare(harness, owner, case.setup)
        before, callbacks = state(), len(harness.callbacks)
        out_of_sync = case.setup.endswith("out_of_sync")
        path = case.path.format(pid=pid)
        body = None if case.body is None else {**case.body, "providerPid": pid}
        refused = harness.client.request(case.method, path, json=body, headers=_bearer(foreign))
        unknown = empty.client.request(case.method, path, json=body, headers=_bearer(foreign))
        assert refused.status_code == unknown.status_code == 404
        assert _wire(refused) == _wire(unknown)
        # The route's process identifier is never echoed.
        assert _validated_error(refused)["providerPid"] == ""
        # The connector refuses another party on its own, without the HTTP gate.
        method = getattr(harness.provider.connector, case.connector_method)
        arguments = (pid,) if body is None else (pid, body)
        with pytest.raises(DspProtocolError) as refusal:
            harness.call(lambda: method(*arguments, consumer=harness.identity(foreign)))
        assert refusal.value.status_code == 404
        assert refusal.value.as_document() == refused.json()
        harness.drain()
        assert state() == before
        assert len(harness.callbacks) == callbacks
        # The owner's identical request is accepted.
        accepted = harness.client.request(case.method, path, json=body, headers=_bearer(owner))
        assert accepted.status_code == 200, accepted.text
        if out_of_sync:
            assert state() == "TERMINATED"


def test_foreign_verification_never_finalizes() -> None:
    with Harness() as harness:
        owner, foreign = harness.token(), harness.token()
        pid = harness.negotiate(owner)
        callbacks = len(harness.callbacks)
        refused = harness.client.post(
            f"/dsp/2025-1/negotiations/{pid}/agreement/verification",
            json=_message("ContractAgreementVerificationMessage", providerPid=pid, consumerPid="c1"),
            headers=_bearer(foreign),
        )
        assert refused.status_code == 404
        harness.drain()
        assert harness.negotiation_state(owner, pid) == "AGREED"
        assert len(harness.callbacks) == callbacks


def test_transfers_are_bound_to_the_agreements_session() -> None:
    with Harness() as harness:
        alice, bob = harness.token(), harness.token()
        _pid, alices = harness.finalize(alice)
        _other, bobs = harness.finalize(bob)
        stolen = harness.transfer(bob, alices, "1")
        unknown = harness.transfer(bob, MISSING, "1")
        assert stolen.status_code == unknown.status_code == 404
        assert _wire(stolen) == _wire(unknown)
        first = harness.transfer(alice, alices, "1")
        second = harness.transfer(bob, bobs, "1")
        assert first.status_code == second.status_code == 201
        assert first.json()["providerPid"] != second.json()["providerPid"]
        # An identical retry by the same session recovers its original process; another session's
        # transfer with the same consumerPid is never recovered.
        callbacks = len(harness.callbacks)
        retry = harness.transfer(alice, alices, "1")
        assert retry.status_code == 201
        assert retry.json() == {**first.json(), "state": "STARTED"}
        assert len(harness.callbacks) == callbacks
        assert harness.transfer(bob, alices, "2").status_code == 404


def test_a_second_session_negotiates_independently() -> None:
    with Harness() as harness:
        alice, bob = harness.token(), harness.token()
        first = harness.negotiate(alice, "1")
        second = harness.negotiate(bob, "1")
        assert first != second
        agreements = [message["agreement"] for _url, message in harness.callbacks if "agreement" in message]
        assert [agreement["assignee"] for agreement in agreements] == [  # type: ignore[index]
            harness.identity(alice),
            harness.identity(bob),
        ]


EXPIRY = START + timedelta(hours=24)
"""When a token issued at ``START`` (a whole second) under the default lifetime expires."""


def _terminations(harness: Harness) -> list[tuple[str, dict[str, JsonValue]]]:
    return [(url, message) for url, message in harness.callbacks if "Termination" in str(message["@type"])]


def test_expired_session_processes_are_terminated_by_the_provider() -> None:
    """At expiry, the open processes of that session alone are terminated and the consumer is told."""
    with Harness() as harness:
        alice = harness.token()
        finalized, agreement = harness.finalize(alice, "done")
        transfer = harness.transfer(alice, agreement).json()["providerPid"]
        open_negotiation = harness.negotiate(alice, "open")
        harness.now = START + timedelta(hours=1)
        bob = harness.token()
        unexpired = harness.negotiate(bob, "open")
        connector = harness.provider.connector
        state = connector._state

        harness.now = EXPIRY - timedelta(microseconds=1)
        harness.sweep()
        assert _terminations(harness) == []
        assert harness.transfer_state(alice, transfer) == "STARTED"

        harness.now = EXPIRY
        harness.sweep()
        assert _terminations(harness) == [
            (
                f"{CALLBACK}/transfers/t1/termination",
                _message(
                    "TransferTerminationMessage",
                    providerPid=transfer,
                    consumerPid="t1",
                    code="authorization-expired",
                    reason=["the consumer's authorization expired"],
                ),
            ),
            (
                f"{CALLBACK}/negotiations/open/termination",
                _message(
                    "ContractNegotiationTerminationMessage",
                    providerPid=open_negotiation,
                    consumerPid="open",
                    code="authorization-expired",
                    reason=["the consumer's authorization expired"],
                ),
            ),
        ]
        records = (
            harness.client.portal.call(state.transfer, transfer),  # type: ignore[union-attr]
            harness.client.portal.call(state.negotiation, open_negotiation),  # type: ignore[union-attr]
        )
        assert [(record.state, record.delivery.out_of_sync) for record in records] == [("TERMINATED", False)] * 2
        assert harness.client.portal.call(state.negotiation, finalized).state == "FINALIZED"  # type: ignore[union-attr]
        assert harness.negotiation_state(bob, unexpired) == "AGREED"

        expired = harness.client.get(f"/dsp/2025-1/negotiations/{open_negotiation}", headers=_bearer(alice))
        assert (expired.status_code, expired.headers["www-authenticate"]) == _EXPIRED[:2]

        sent = len(harness.callbacks)
        harness.sweep()
        assert len(harness.callbacks) == sent


@pytest.mark.parametrize("kind", ["negotiation", "transfer"])
def test_a_failed_termination_of_an_expired_session_still_terminates_locally(kind: str) -> None:
    with Harness() as harness:
        token = harness.token()
        state = harness.provider.connector._state
        if kind == "negotiation":
            pid = harness.negotiate(token)
            read = state.negotiation
        else:
            pid = harness.transfer(token, harness.finalize(token)[1]).json()["providerPid"]
            read = state.transfer
        harness.now = EXPIRY
        harness.fail_callbacks = True
        harness.sweep()
        record = harness.client.portal.call(read, pid)  # type: ignore[union-attr]
        assert record.state == "TERMINATED"
        assert record.delivery.out_of_sync and record.delivery.last_error
        assert [message["providerPid"] for _url, message in _terminations(harness)] == [pid] * 2  # both attempts
        harness.sweep()
        assert len(_terminations(harness)) == 2


def test_an_expired_process_with_a_callback_in_flight_waits_for_a_later_sweep() -> None:
    with Harness() as harness:
        token = harness.token()
        pid = harness.negotiate(token, automatic=False)
        state = harness.provider.connector._state
        reserved = harness.client.portal.call(  # type: ignore[union-attr]
            lambda: state.reserve_negotiation(pid, expected_states=frozenset({"REQUESTED"}), transition="offer")
        )
        harness.now = EXPIRY
        harness.sweep()
        assert _terminations(harness) == []
        harness.client.portal.call(  # type: ignore[union-attr]
            lambda: state.fail_negotiation(pid, reserved[1], detail="lost", retries=1)
        )
        harness.sweep()
        assert [message["providerPid"] for _url, message in _terminations(harness)] == [pid]
        assert harness.client.portal.call(state.negotiation, pid).state == "TERMINATED"  # type: ignore[union-attr]


def test_the_running_application_sweeps_expired_sessions_and_stops_with_it() -> None:
    harness = Harness()
    harness.provider.connector._expiry_sweep_seconds = 0.01
    with harness:
        token = harness.token()
        pid = harness.negotiate(token)
        harness.now = EXPIRY
        deadline = time.monotonic() + 10
        while not _terminations(harness) and time.monotonic() < deadline:
            time.sleep(0.01)
        assert [message["providerPid"] for _url, message in _terminations(harness)] == [pid]


def test_expired_processes_stop_at_once_and_terminations_hold_at_most_half_the_callback_slots() -> None:
    """Slow consumers delay only the notices; shutdown still terminates every stopped process locally.

    Expiry terminations are background deliveries: of 8 slots they hold at most 4, whatever the per-host bound.
    """
    harness = Harness(hold_terminations=True, limits={"callback_concurrency": 8, "callback_concurrency_per_host": 8})
    with harness:
        tokens = [harness.token() for _ in range(6)]
        pids = [harness.negotiate(token, f"c{index}") for index, token in enumerate(tokens)]
        harness.now = EXPIRY
        harness.call(harness.provider.connector.terminate_expired)
        deadline = time.monotonic() + 10
        while len(_terminations(harness)) < 4 and time.monotonic() < deadline:
            time.sleep(0.01)
        time.sleep(0.05)
        assert len(_terminations(harness)) == 4
        records = harness.provider.connector._state._negotiations
        assert all(records[pid].pending_transition is not None for pid in pids)
        assert harness.client.portal.call(harness.provider.connector._state.expired, EXPIRY) == ((), ())  # type: ignore[union-attr]
    for pid in pids:
        record = records[pid]
        assert (record.state, record.pending_transition) == ("TERMINATED", None)
        assert record.delivery.out_of_sync
        assert record.delivery.last_error == "callback delivery was cancelled"


def test_the_application_stops_its_sweep_with_it() -> None:
    harness = Harness()
    cancelled: list[bool] = []

    async def sweep() -> None:
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            cancelled.append(True)
            raise

    harness.provider.connector.sweep_expired = sweep  # type: ignore[method-assign]
    with harness:
        assert cancelled == []
    assert cancelled == [True]


def test_a_failing_sweep_is_logged_and_the_next_one_still_runs(caplog: pytest.LogCaptureFixture) -> None:
    harness = Harness()
    connector = harness.provider.connector
    connector._expiry_sweep_seconds = 0.01
    runs: list[bool] = []

    async def terminate_expired() -> None:
        runs.append(True)
        raise RuntimeError("sweep failed")

    connector.terminate_expired = terminate_expired  # type: ignore[method-assign]
    with caplog.at_level(logging.ERROR), harness:
        deadline = time.monotonic() + 10
        while len(runs) < 2 and time.monotonic() < deadline:
            time.sleep(0.01)
    assert len(runs) >= 2
    assert "terminating the processes of expired consumers failed" in caplog.text


def test_consumer_expiry_and_sweep_interval_are_validated() -> None:
    with Harness() as harness:
        token = harness.token()
        request: dict[str, object] = {
            **_message("ContractRequestMessage", consumerPid="c1", callbackAddress=CALLBACK, offer=OFFER)
        }
        connector = harness.provider.connector
        with pytest.raises(TypeError, match="aware datetime"):
            harness.call(
                lambda: connector.request_negotiation(
                    request, consumer=harness.identity(token), consumer_expires_at=START.replace(tzinfo=None)
                )
            )
        assert connector._state._negotiations == {}
        transfer: dict[str, object] = {
            **_message(
                "TransferRequestMessage", consumerPid="t1", callbackAddress=CALLBACK, agreementId="a", format=CSV
            )
        }
        with pytest.raises(TypeError, match="aware datetime"):
            harness.call(
                lambda: connector.request_transfer(
                    transfer, consumer=harness.identity(token), consumer_expires_at=START.replace(tzinfo=None)
                )
            )
        connector._utc_clock = lambda: START.replace(tzinfo=None)
        with pytest.raises(TypeError, match="utc_clock"):
            harness.call(connector.terminate_expired)
    provider = harness.provider
    for interval, error in ((timedelta(0), ValueError), (timedelta(seconds=-1), ValueError), (60, TypeError)):
        with pytest.raises(error, match="expiry_sweep_interval"):
            Tier2Provider(
                authenticator=provider.authenticator,
                publications=provider.catalog.publications(),
                expiry_sweep_interval=interval,  # type: ignore[arg-type]
            )


def test_lowercase_scheme_and_garbage_on_open_endpoints() -> None:
    with Harness() as harness:
        token = harness.token()
        pid = harness.negotiate(token)
        lowercase = harness.client.get(f"/dsp/2025-1/negotiations/{pid}", headers={"Authorization": f"bearer {token}"})
        assert lowercase.status_code == 200
        garbage = {"Authorization": "Bearer !!! garbage"}
        for response in (
            harness.client.get("/dsp/.well-known/dspace-version", headers=garbage),
            harness.client.post("/dsp/2025-1/catalog/request", json=_message("CatalogRequestMessage"), headers=garbage),
            harness.client.get(f"/dsp/2025-1/catalog/datasets/{DATASET}", headers=garbage),
            harness.client.post("/mc-tier1/2025-1/catalog/request", json=_message("CatalogRequestMessage")),
        ):
            assert response.status_code == 200, response.text
            assert "cache-control" not in response.headers
        # The origin's discovery documents are public and briefly cacheable.
        for path in ("/.well-known/mc-tier1-version", "/.well-known/dspace-version"):
            discovery = harness.client.get(path, headers=garbage)
            assert discovery.status_code == 200
            assert discovery.headers["cache-control"] == "public, max-age=60"
            assert discovery.headers["access-control-allow-origin"] == "*"
        profiled = harness.client.post(
            "/dsp/2025-1/catalog/request",
            json=_message("CatalogRequestMessage"),
            headers={"Accept": DCAT_AP_MEDIA_TYPE},
        )
        assert profiled.status_code == 200
        assert profiled.headers["content-type"] == DCAT_AP_MEDIA_TYPE


def test_version_discovery_advertises_the_session_protocol_on_the_provider_entry_only() -> None:
    with Harness() as harness:
        provider = harness.client.get("/dsp/.well-known/dspace-version").json()
        tier1 = harness.client.get("/.well-known/mc-tier1-version").json()
    schema = "https://w3id.org/dspace/2025/1/common/protocol-version-schema.json"
    mcdsp_contract().validate(schema, provider)
    mcdsp_contract().validate(schema, tier1)
    [own] = provider["protocolVersions"]
    assert own["auth"] == {"protocol": "tag:materialscommons.eu,2026:dsp/prototype-anonymous-session", "version": "1"}
    assert "identifierType" not in own
    assert all("auth" not in entry for entry in tier1["protocolVersions"])


def test_the_origin_root_lists_only_the_dsp_provider_with_an_origin_relative_path() -> None:
    """RFC 8615 places well-known URIs at the origin root; the entry's ``<base>`` is the same as from ``/dsp``.

    The Tier 1 catalogue makes no DSP conformance claim, so it is listed only at ``/.well-known/mc-tier1-version``.
    """
    with Harness() as harness:
        connector_root = harness.client.get("/dsp/.well-known/dspace-version").json()
        response = harness.client.get("/.well-known/dspace-version")
        head = harness.client.head("/.well-known/dspace-version")
        post = harness.client.post("/.well-known/dspace-version")
    assert response.status_code == 200
    assert response.headers["content-type"] == "application/json"
    origin = response.json()
    mcdsp_contract().validate("https://w3id.org/dspace/2025/1/common/protocol-version-schema.json", origin)
    assert [entry["path"] for entry in origin["protocolVersions"]] == ["/dsp/2025-1"]
    assert [{**entry, "path": "/dsp" + entry["path"]} for entry in connector_root["protocolVersions"]] == origin[
        "protocolVersions"
    ]
    assert head.status_code == 200
    assert post.status_code == 405
    assert set(post.headers["allow"].split(", ")) == {"GET", "HEAD"}


def test_scope_rejects_unauthenticated_process_requests_without_the_gate() -> None:
    """Defence in depth: the request scope supplies no party, so the operation answers the uniform 404."""
    with Harness() as harness:
        token = harness.token()
        pid = harness.negotiate(token)
        gated = harness.client.get(f"/dsp/2025-1/negotiations/{pid}", headers=_bearer(harness.token()))
    app = _dsp_app(harness.provider, debug=False)  # the DSP endpoints of create_tier2_app
    app.user_middleware.clear()
    with TestClient(app) as client:
        bare = client.get(f"/2025-1/negotiations/{pid}")
        request = client.post(
            "/2025-1/negotiations/request",
            json=_message("ContractRequestMessage", consumerPid="c9", callbackAddress=CALLBACK, offer=OFFER),
        )
    assert bare.status_code == request.status_code == 404
    # The removed gate is what adds Cache-Control: no-store; everything else is identical.
    assert _wire(bare) == _wire(gated, ignore=("cache-control",))
    assert _validated_error(request)["providerPid"] == ""


def test_unknown_paths_and_methods_answer_dsp_json_errors() -> None:
    with Harness() as harness:
        token = harness.token()
        pid = harness.negotiate(token)
        own = _bearer(token)
        checks = [
            ("GET", "/dsp/2025-1/nope", {}, 404, "CatalogError", None),
            ("GET", "/dsp/nope", {}, 404, "CatalogError", None),
            ("POST", "/dsp/2025-1/catalog/request/", {}, 404, "CatalogError", None),
            ("GET", "/dsp/2025-1/catalog/request", {}, 405, "CatalogError", "POST"),
            ("GET", "/mc-tier1/2025-1/nope", {}, 404, "CatalogError", None),
            ("GET", "/mc-tier1/2025-1/catalog/request", {}, 405, "CatalogError", "POST"),
            ("POST", "/mc-tier1/2025-1/negotiations/request", {}, 404, "ContractNegotiationError", None),
            ("GET", "/mc-tier1/2025-1/negotiations/x/events", {}, 404, "ContractNegotiationError", None),
            ("GET", "/mc-tier1/2025-1/transfers/x", {}, 404, "TransferError", None),
            ("PUT", "/mc-tier1/2025-1/transfers/request", {}, 404, "TransferError", None),
            ("GET", f"/dsp/2025-1/negotiations/{pid}/nope", own, 404, "ContractNegotiationError", None),
            ("GET", f"/dsp/2025-1/negotiations/{pid}/events", own, 405, "ContractNegotiationError", "POST"),
            ("PUT", f"/dsp/2025-1/negotiations/{pid}", own, 405, "ContractNegotiationError", "GET, HEAD"),
            ("GET", "/dsp/2025-1/transfers/request", own, 404, "TransferError", None),
            # The provider-process route shadows the creation paths for other methods, but the
            # creation path itself allows only POST.
            ("PUT", "/dsp/2025-1/transfers/request", own, 405, "TransferError", "POST"),
            ("DELETE", "/dsp/2025-1/negotiations/request", own, 405, "ContractNegotiationError", "POST"),
        ]
        for method, path, headers, status, type_name, allow in checks:
            response = harness.client.request(method, path, headers=headers)
            assert response.status_code == status, (method, path, response.text)
            document = _validated_error(response)
            assert document["@type"] == type_name
            assert document["code"] == ("not-found" if status == 404 else "method-not-allowed")
            assert response.headers.get("allow") == allow, (method, path)
            if type_name != "CatalogError":
                # Only a 405 for the party's own process carries that process's stored identifiers.
                owned = path.startswith(f"/dsp/2025-1/negotiations/{pid}") and status == 405
                assert (document["providerPid"], document["consumerPid"]) == ((pid, "c1") if owned else ("", ""))
                assert response.headers["cache-control"] == "no-store", (method, path)
            else:
                assert "cache-control" not in response.headers
        unrouted = harness.client.get(f"/dsp/2025-1/negotiations/{pid}/nope", headers=own)
        foreign = harness.client.get(f"/dsp/2025-1/negotiations/{pid}/nope", headers=_bearer(harness.token()))
        assert _wire(unrouted) == _wire(foreign)


def test_unexpected_failures_answer_a_json_internal_error() -> None:
    harness = Harness()
    harness.app.state.store.save(
        MCDSPPublicationRecord(
            dataset=MCDSPDatasetPublication(
                Dataset(
                    f"{BASE}/datasets/invalid",
                    "Invalid",
                    "A deliberately unlicensed live-store addition.",
                    f"{BASE}/participants/example",
                    "Materials Commons prototype publisher",
                    (DatasetDistribution(access_url="/files/invalid.json"),),
                ),
                license=None,
            )
        )
    )
    with TestClient(harness.app, raise_server_exceptions=False) as client:
        response = client.post("/dsp/2025-1/catalog/request", json=_message("CatalogRequestMessage"))
    assert response.status_code == 500
    document = _validated_error(response)
    assert document == {
        "@context": [DSP_CONTEXT],
        "@type": "CatalogError",
        "reason": ["internal error"],
        "code": "internal-error",
    }


def test_verification_refuses_an_agreement_whose_dataset_left_the_catalogue() -> None:
    """DSP: a Provider MUST respond with an error if the Agreement cannot be validated."""
    with Harness() as harness:
        token = harness.token()
        pid = harness.negotiate(token)
        callbacks = len(harness.callbacks)
        catalog = harness.provider.catalog
        remaining = tuple(
            item for item in catalog.publications() if item.dataset is None or item.dataset.dataset.id != DATASET
        )
        catalog._inline_publications = remaining
        response = harness.client.post(
            f"/dsp/2025-1/negotiations/{pid}/agreement/verification",
            json=_message("ContractAgreementVerificationMessage", providerPid=pid, consumerPid="c1"),
            headers=_bearer(token),
        )
        assert response.status_code == 400
        assert _validated_error(response)["code"] == "invalid-agreement"
        harness.drain()
        assert harness.negotiation_state(token, pid) == "AGREED"
        assert len(harness.callbacks) == callbacks


def _republish(harness: Harness, access_url: str | None, *, partner: bool = False) -> None:
    """Replace the live dataset publication of :data:`DATASET`, or withdraw every dataset when ``None``.

    With ``partner`` the dataset is republished as held at the partner's DSP
    connector, which is then listed as serving it.
    """
    catalog = harness.provider.catalog
    publications = catalog.publications()
    if access_url is None:
        catalog._inline_publications = tuple(item for item in publications if item.dataset is None)
        return
    replaced = []
    for item in publications:
        if item.dataset is not None and item.dataset.dataset.id == DATASET:
            old = item.dataset.dataset
            distribution = (
                DatasetDistribution(access_url=access_url, format_iri=CSV, media_type_iri=IANA_MEDIA_TYPE_CSV)
                if partner
                else DatasetDistribution(access_url=access_url)
            )
            dataset = Dataset(old.id, old.title, old.description, old.publisher_id, old.publisher_name, (distribution,))
            item = MCDSPPublicationRecord(
                dataset=MCDSPDatasetPublication(
                    dataset, license=item.dataset.license, access_service_id=PARTNER_SERVICE if partner else None
                )
            )
        elif partner and item.service is not None and item.service.id == PARTNER_SERVICE:
            service = item.service
            item = MCDSPPublicationRecord(
                service=Service(
                    service.id,
                    service.title,
                    service.endpoint_url,
                    tuple(service.conforms_to),
                    serves_dataset_ids=(*(service.serves_dataset_ids or ()), DATASET),
                )
            )
        replaced.append(item)
    catalog._inline_publications = tuple(replaced)


def _data_address(endpoint: str) -> dict[str, JsonValue]:
    return {"@type": "DataAddress", "endpointType": HTTP_ENDPOINT_TYPE, "endpoint": endpoint}


def _requested_transfer(harness: Harness, token: str) -> str:
    """Finalize an agreement and request a transfer that is not started automatically."""
    _pid, agreement = harness.finalize(token)
    response = harness.transfer(token, agreement, automatic=False)
    assert response.status_code == 201, response.text
    return response.json()["providerPid"]


def test_start_messages_carry_the_live_access_url_of_the_served_distribution() -> None:
    """Tier 1 Section 12.3: the endpoint is the resolved access URL of the distribution selected by format."""
    with Harness() as harness:
        token = harness.token()
        transfer = _requested_transfer(harness, token)
        _republish(harness, "/files/moved.csv")
        connector = harness.provider.connector
        harness.call(lambda: connector.start_transfer(transfer))
        assert harness.callbacks[-1][1]["dataAddress"] == _data_address(f"{BASE}/files/moved.csv")
        harness.call(lambda: connector.suspend_transfer(transfer))
        _republish(harness, "/files/again.csv")
        harness.call(lambda: connector.start_transfer(transfer))
        assert harness.callbacks[-1][1]["@type"] == "TransferStartMessage"
        assert harness.callbacks[-1][1]["dataAddress"] == _data_address(f"{BASE}/files/again.csv")


@pytest.mark.parametrize("change", ["partner-held", "format", "withdrawn"])
def test_a_transfer_is_not_started_for_a_dataset_no_longer_served_in_its_format(change: str) -> None:
    with Harness() as harness:
        token = harness.token()
        transfer = _requested_transfer(harness, token)
        _pid, agreement = harness.finalize(token, "c2")
        if change == "partner-held":
            _republish(harness, "https://partner.example/dsp/2025-1", partner=True)
        elif change == "format":
            _republish(harness, "/files/dataset1.json")
        else:
            _republish(harness, None)
        callbacks = len(harness.callbacks)
        connector = harness.provider.connector
        with pytest.raises(DspProtocolError) as refusal:
            harness.call(lambda: connector.start_transfer(transfer))
        assert refusal.value.status_code == 400
        assert refusal.value.code == "invalid-agreement"
        assert refusal.value.provider_pid == transfer
        assert refusal.value.consumer_pid == "t1"
        assert len(harness.callbacks) == callbacks
        assert harness.transfer_state(token, transfer) == "REQUESTED"
        fresh = harness.transfer(token, agreement, "t2")
        assert fresh.status_code == 400
        expected = "unsupported-format" if change == "format" else "invalid-agreement"
        assert _validated_error(fresh)["code"] == expected
        assert len(harness.callbacks) == callbacks


def test_identical_transfer_replay_survives_a_catalogue_change() -> None:
    with Harness() as harness:
        token = harness.token()
        _pid, agreement = harness.finalize(token)
        first = harness.transfer(token, agreement)
        assert first.status_code == 201, first.text
        _republish(harness, "/files/moved.json")
        replay = harness.transfer(token, agreement)
        assert replay.status_code == 201, replay.text
        assert replay.json() == first.json() | {"state": "STARTED"}
        fresh = harness.transfer(token, agreement, "t2")
        assert fresh.status_code == 400
        assert _validated_error(fresh)["code"] == "unsupported-format"
        _republish(harness, None)
        assert harness.transfer(token, agreement).status_code == 201
        withdrawn = harness.transfer(token, agreement, "t3")
        assert withdrawn.status_code == 400
        assert _validated_error(withdrawn)["code"] == "invalid-agreement"


def test_transfer_agreement_is_resolved_before_the_other_message_checks() -> None:
    with Harness() as harness:
        alice, bob = harness.token(), harness.token()
        _pid, agreement = harness.finalize(alice)
        invalid = _message(
            "TransferRequestMessage",
            consumerPid="t1",
            callbackAddress="http://consumer.example/callback",
            agreementId=agreement,
            format="urn:unsupported",
            dataAddress={"@type": "DataAddress", "endpointType": HTTP_ENDPOINT_TYPE},
        )
        stolen = harness.client.post("/dsp/2025-1/transfers/request", json=invalid, headers=_bearer(bob))
        unknown = harness.client.post(
            "/dsp/2025-1/transfers/request", json={**invalid, "agreementId": MISSING}, headers=_bearer(alice)
        )
        assert stolen.status_code == unknown.status_code == 404
        assert _wire(stolen) == _wire(unknown)
        own = harness.client.post("/dsp/2025-1/transfers/request", json=invalid, headers=_bearer(alice))
        assert own.status_code == 400
        assert _validated_error(own)["code"] == "invalid-callback"


def test_verification_with_no_published_dataset_is_an_invalid_agreement() -> None:
    with Harness() as harness:
        token = harness.token()
        pid = harness.negotiate(token)
        callbacks = len(harness.callbacks)
        _republish(harness, None)
        verification = _message("ContractAgreementVerificationMessage", providerPid=pid, consumerPid="c1")
        path = f"/dsp/2025-1/negotiations/{pid}/agreement/verification"
        response = harness.client.post(path, json=verification, headers=_bearer(token))
        assert response.status_code == 400, response.text
        assert _validated_error(response)["code"] == "invalid-agreement"
        harness.drain()
        assert harness.negotiation_state(token, pid) == "AGREED"
        assert len(harness.callbacks) == callbacks
        # A publication source that is present but invalid is still an internal error.
        catalog = harness.provider.catalog
        unlicensed = Dataset(
            f"{BASE}/datasets/invalid",
            "Invalid",
            "A deliberately unlicensed addition.",
            f"{BASE}/participants/example",
            "Materials Commons prototype publisher",
            (DatasetDistribution(access_url="/files/invalid.json"),),
        )
        catalog._inline_publications = (
            MCDSPPublicationRecord(dataset=MCDSPDatasetPublication(unlicensed, license=None)),
        )
        with TestClient(harness.app, raise_server_exceptions=False) as client:
            failed = client.post(path, json=verification, headers=_bearer(token))
        assert failed.status_code == 500
        assert failed.headers["cache-control"] == "no-store"
        assert _validated_error(failed) == {
            "@context": [DSP_CONTEXT],
            "@type": "ContractNegotiationError",
            "reason": ["internal error"],
            "code": "internal-error",
            # The gate's resolution of the party's process has ended when the 500 is answered.
            "providerPid": "",
            "consumerPid": "",
        }
        assert harness.negotiation_state(token, pid) == "AGREED"


@pytest.mark.parametrize("identifier", ["supplier/1", "supplier\n1", "supplier\x7f1"])
def test_provider_identifiers_must_be_single_path_segments(identifier: str) -> None:
    with Harness() as harness:
        token = harness.token()
        _pid, agreement = harness.finalize(token)
        connector = harness.provider.connector
        connector._uuid_factory = lambda: identifier
        negotiations = dict(connector._state._negotiations)
        request: dict[str, object] = {
            **_message("ContractRequestMessage", consumerPid="c2", callbackAddress=CALLBACK, offer=OFFER)
        }
        with pytest.raises(RuntimeError, match="single path segment"):
            harness.call(lambda: connector.request_negotiation(request, consumer=harness.identity(token)))
        transfer: dict[str, object] = {
            **_message(
                "TransferRequestMessage", consumerPid="t1", callbackAddress=CALLBACK, agreementId=agreement, format=CSV
            )
        }
        with pytest.raises(RuntimeError, match="single path segment"):
            harness.call(lambda: connector.request_transfer(transfer, consumer=harness.identity(token)))
        assert connector._state._negotiations == negotiations
        assert connector._state._transfers == {}
        assert connector._state._transfers_by_consumer == {}


@pytest.mark.parametrize("area", ["negotiations", "transfers"])
def test_only_the_exact_creation_paths_skip_the_ownership_check(area: str) -> None:
    """``/request/request`` addresses a provider process called ``request``: the gate answers before the body."""
    with Harness() as harness:
        token = harness.token()
        unknown = harness.client.post(
            f"/dsp/2025-1/{area}/request/request",
            content=b"{}",
            headers={**_bearer(harness.token()), "Content-Type": "application/json"},
        )
        for suffix in ("request/request", "request/start", "request/termination"):
            response = harness.client.post(
                f"/dsp/2025-1/{area}/{suffix}",
                content=b"{not json",
                headers={**_bearer(token), "Content-Type": "application/json"},
            )
            assert response.status_code == 404, (suffix, response.text)
            document = _validated_error(response)
            assert document["providerPid"] == ""
            assert response.headers["cache-control"] == "no-store"
            assert _wire(response) == _wire(unknown)
        creation = harness.client.post(
            f"/dsp/2025-1/{area}/request",
            content=b"{not json",
            headers={**_bearer(token), "Content-Type": "application/json"},
        )
        assert creation.status_code == 400


def test_control_characters_in_dsp_paths_answer_404_before_routing() -> None:
    with Harness() as harness:
        token = harness.token()
        pid = harness.negotiate(token)
        negotiations = len(harness.provider.connector._state._negotiations)
        request = _message("ContractRequestMessage", consumerPid="c9", callbackAddress=CALLBACK, offer=OFFER)
        checks = [
            ("GET", f"/dsp/2025-1/negotiations/{pid}%0A", None, "ContractNegotiationError"),
            ("POST", "/dsp/2025-1/negotiations/request%0A", request, "ContractNegotiationError"),
            ("GET", f"/dsp/2025-1/transfers/{pid}%7F", None, "TransferError"),
            ("POST", "/dsp/2025-1/catalog/request%0A", _message("CatalogRequestMessage"), "CatalogError"),
            ("POST", "/mc-tier1/2025-1/catalog/request%0A", _message("CatalogRequestMessage"), "CatalogError"),
            ("GET", "/dsp/.well-known/dspace-version%0A", None, "CatalogError"),
        ]
        for method, path, body, type_name in checks:
            response = harness.client.request(method, path, json=body, headers=_bearer(token))
            assert response.status_code == 404, (path, response.text)
            document = _validated_error(response)
            assert document["@type"] == type_name
            assert document["code"] == "not-found"
            if type_name == "CatalogError":
                assert "cache-control" not in response.headers
            else:
                assert document["consumerPid"] == ""
                assert response.headers["cache-control"] == "no-store"
        assert len(harness.provider.connector._state._negotiations) == negotiations
        session = harness.client.post("/mc-anonymous-session%0A")
        assert session.status_code == 404
        assert "access_token" not in session.text


@dataclass(frozen=True)
class _Misbehaving:
    """An authenticator that answers with fixed, possibly malformed, values."""

    identity: object = None
    answer: object = None

    @property
    def auth(self) -> dict[str, JsonValue]:
        return {"protocol": "urn:example:misbehaving", "version": "1"}

    def authenticate(self, authorization: str | None) -> object:
        return self.identity

    def challenge(self, authorizations: object) -> object:
        return self.answer


def _internal_errors(harness: Harness, authenticator: _Misbehaving) -> None:
    """Every negotiation request answers a JSON 500 and nothing is created."""
    with harness:
        token = harness.token()
        pid = harness.negotiate(token)
    harness.provider.authenticator = authenticator  # type: ignore[assignment]  # deliberately malformed
    with TestClient(harness.app, raise_server_exceptions=False) as client:
        responses = [
            client.get(f"/dsp/2025-1/negotiations/{pid}", headers=_bearer(token)),
            client.post(
                "/dsp/2025-1/negotiations/request",
                json=_message("ContractRequestMessage", consumerPid="c9", callbackAddress=CALLBACK, offer=OFFER),
                headers=_bearer(token),
            ),
        ]
    for response in responses:
        assert response.status_code == 500, response.text
        assert "www-authenticate" not in response.headers
        assert _validated_error(response)["code"] == "internal-error"
    assert list(harness.provider.connector._state._negotiations) == [pid]


@pytest.mark.parametrize(
    "identity",
    [
        SessionIdentity("", START + timedelta(days=1)),
        SessionIdentity("urn:uuid:party", START.replace(tzinfo=None)),
        SessionIdentity("urn:uuid:party", "2026-12-02T00:00:00Z"),  # type: ignore[arg-type]
        "urn:uuid:party",
        object(),
    ],
)
def test_a_malformed_party_from_the_authenticator_is_an_internal_error(identity: object) -> None:
    _internal_errors(Harness(), _Misbehaving(identity=identity))


@pytest.mark.parametrize(
    "answer",
    [
        SimpleNamespace(status_code=403, www_authenticate="Bearer", code="c", reason="r"),
        SimpleNamespace(status_code=200, www_authenticate="Bearer", code="c", reason="r"),
        SimpleNamespace(status_code=401.0, www_authenticate="Bearer", code="c", reason="r"),
        SimpleNamespace(status_code=401, www_authenticate="Bearer", code="c", reason="\ud800"),
        SimpleNamespace(status_code=401, www_authenticate="Bearer\r\nSet-Cookie: x=y", code="c", reason="r"),
        SimpleNamespace(status_code=401, www_authenticate="", code="c", reason="r"),
        SimpleNamespace(status_code=401, www_authenticate=b"Bearer", code="c", reason="r"),
        SimpleNamespace(status_code=401, www_authenticate="Bearer", code="", reason="r"),
        SimpleNamespace(status_code=401, www_authenticate="Bearer", code="c", reason=None),
        None,
    ],
)
def test_a_malformed_challenge_from_the_authenticator_is_an_internal_error(answer: object) -> None:
    _internal_errors(Harness(), _Misbehaving(answer=answer))


@pytest.mark.parametrize("method", ["HEAD", "PUT", "DELETE", "OPTIONS", "PATCH"])
def test_other_methods_on_a_foreign_process_get_the_uniform_404(method: str) -> None:
    with Harness() as harness, Harness() as empty:
        owner, foreign = harness.token(), harness.token()
        pid = harness.negotiate(owner)
        for path, allow in (
            (f"/dsp/2025-1/negotiations/{pid}", "GET, HEAD"),
            (f"/dsp/2025-1/negotiations/{pid}/events", "POST"),
        ):
            refused = harness.client.request(method, path, headers=_bearer(foreign))
            unknown = empty.client.request(method, path, headers=_bearer(foreign))
            assert refused.status_code == 404
            assert _wire(refused) == _wire(unknown)
            assert "allow" not in refused.headers
            if method != "HEAD":
                # The route's process identifier is never echoed.
                assert _validated_error(refused)["providerPid"] == ""
            owned = harness.client.request(method, path, headers=_bearer(owner))
            if method == "HEAD" and allow == "GET, HEAD":
                assert owned.status_code == 200
                continue
            assert owned.status_code == 405
            assert owned.headers["allow"] == allow
            assert owned.headers["cache-control"] == "no-store"


def test_internal_errors_under_the_tier1_catalogue_are_json() -> None:
    harness = Harness()
    unlicensed = Dataset(
        f"{BASE}/datasets/invalid",
        "Invalid",
        "A deliberately unlicensed addition.",
        f"{BASE}/participants/example",
        "Materials Commons prototype publisher",
        (DatasetDistribution(access_url="/files/invalid.json"),),
    )
    harness.app.state.store.save(MCDSPPublicationRecord(dataset=MCDSPDatasetPublication(unlicensed, license=None)))
    with TestClient(harness.app, raise_server_exceptions=False) as client:
        response = client.post("/mc-tier1/2025-1/catalog/request", json=_message("CatalogRequestMessage"))
    assert response.status_code == 500
    assert "cache-control" not in response.headers
    assert _validated_error(response) == {
        "@context": [DSP_CONTEXT],
        "@type": "CatalogError",
        "reason": ["internal error"],
        "code": "internal-error",
    }


def test_successful_negotiation_and_transfer_responses_are_not_stored() -> None:
    with Harness() as harness:
        token = harness.token()
        pid = harness.negotiate(token)
        state = harness.client.get(f"/dsp/2025-1/negotiations/{pid}", headers=_bearer(token))
        assert state.status_code == 200
        assert state.headers["cache-control"] == "no-store"
        verified = harness.client.post(
            f"/dsp/2025-1/negotiations/{pid}/agreement/verification",
            json=_message("ContractAgreementVerificationMessage", providerPid=pid, consumerPid="c1"),
            headers=_bearer(token),
        )
        assert verified.status_code == 200
        assert verified.headers["cache-control"] == "no-store"


def _unlicensed() -> MCDSPPublicationRecord:
    """A publication that makes the catalogue invalid."""
    dataset = Dataset(
        f"{BASE}/datasets/invalid",
        "Invalid",
        "A deliberately unlicensed addition.",
        f"{BASE}/participants/example",
        "Materials Commons prototype publisher",
        (DatasetDistribution(access_url="/files/invalid.json"),),
    )
    return MCDSPPublicationRecord(dataset=MCDSPDatasetPublication(dataset, license=None))


def test_a_negotiation_request_with_no_published_dataset_is_an_invalid_offer() -> None:
    with Harness() as harness:
        token = harness.token()
        _republish(harness, None)
        response = harness.client.post(
            "/dsp/2025-1/negotiations/request",
            json=_message("ContractRequestMessage", consumerPid="c1", callbackAddress=CALLBACK, offer=OFFER),
            headers=_bearer(token),
        )
        assert response.status_code == 400, response.text
        assert _validated_error(response)["code"] == "invalid-offer"
        assert harness.provider.connector._state._negotiations == {}


def test_an_agreement_for_a_withdrawn_dataset_terminates_the_negotiation(caplog: pytest.LogCaptureFixture) -> None:
    with Harness() as harness:
        token = harness.token()
        pid = harness.negotiate(token, automatic=False)
        second = harness.negotiate(token, "c2", automatic=False)
        _republish(harness, None)
        connector = harness.provider.connector
        with pytest.raises(DspProtocolError) as refusal:
            harness.call(lambda: connector.send_agreement(pid))
        assert (refusal.value.status_code, refusal.value.code) == (400, "invalid-offer")
        assert (refusal.value.provider_pid, refusal.value.consumer_pid) == (pid, "c1")
        assert harness.negotiation_state(token, pid) == "TERMINATED"
        termination = harness.callbacks[-1][1]
        assert termination["@type"] == "ContractNegotiationTerminationMessage"
        assert termination["code"] == "invalid-offer"
        # As an automatic callback, the refusal is a logged protocol failure, not an unexpected one.
        with caplog.at_level("WARNING", logger="mc_server.tier2.connector.service"):
            harness.call(lambda: connector._run_automatic(connector.send_agreement(second)))
        assert "automatic DSP callback failed" in caplog.text
        assert "unexpected" not in caplog.text
        assert harness.negotiation_state(token, second) == "TERMINATED"
        # In a state that admits no agreement, the state error comes first and nothing is terminated.
        with pytest.raises(DspProtocolError) as wrong_state:
            harness.call(lambda: connector.send_agreement(second))
        assert wrong_state.value.code == "invalid-transition"


@pytest.mark.parametrize("source", ["empty", "invalid"])
def test_a_wrong_state_verification_is_an_invalid_transition_whatever_the_catalogue(source: str) -> None:
    with Harness() as harness:
        token = harness.token()
        pid = harness.negotiate(token, automatic=False)
        if source == "empty":
            _republish(harness, None)
        else:
            harness.provider.catalog._inline_publications = (_unlicensed(),)
        response = harness.client.post(
            f"/dsp/2025-1/negotiations/{pid}/agreement/verification",
            json=_message("ContractAgreementVerificationMessage", providerPid=pid, consumerPid="c1"),
            headers=_bearer(token),
        )
        assert response.status_code == 400, response.text
        assert _validated_error(response)["code"] == "invalid-transition"
        assert harness.negotiation_state(token, pid) == "REQUESTED"


def test_session_and_control_character_paths_are_route_relative_under_a_root_path() -> None:
    harness = Harness()

    async def mounted(scope: Scope, receive: Receive, send: Send) -> None:
        # As behind a server root path or a mount, the prefix is in both root_path and path.
        if scope["type"] == "http":
            scope = {**scope, "root_path": "/api", "path": "/api" + scope["path"]}
        await harness.app(scope, receive, send)

    with TestClient(mounted, follow_redirects=False) as client:
        issued = client.post("/mc-anonymous-session/")
        assert issued.status_code == 200, issued.text
        token = issued.json()["access_token"]
        assert harness.sessions.authenticate(f"Bearer {token}") is not None
        assert client.post("/mc-anonymous-session%0A").status_code == 404
        gated = client.get(f"/dsp/2025-1/negotiations/{MISSING}%0A", headers=_bearer(token))
        assert gated.status_code == 404
        assert gated.headers["cache-control"] == "no-store"
        assert _validated_error(gated)["@type"] == "ContractNegotiationError"
        catalogue = client.post("/dsp/2025-1/catalog/request%0A", json=_message("CatalogRequestMessage"))
        assert catalogue.status_code == 404
        assert _validated_error(catalogue)["@type"] == "CatalogError"
        # Only a whole /dsp segment is a DSP path: anything else is left to routing.
        other = client.get("/dspx%0A")
        assert other.status_code == 404
        assert "@type" not in other.text


# The negotiated-access dataset: no download URL, served by the provider's own data plane.
DATASET4 = f"{BASE}/datasets/dataset4"
OFFER4: dict[str, JsonValue] = {
    "@id": f"{DATASET4}#offer",
    "@type": "Offer",
    "target": DATASET4,
    "permission": [{"action": "use"}],
}
DATA_PATH = "/dsp/data/dataset4.csv"
_DATA_REALM = 'Bearer realm="tag:materialscommons.eu,2026:dsp/prototype-data-plane"'
_DENIED = (
    401,
    f'{_DATA_REALM}, error="invalid_token", error_description="the data credential does not grant this resource"',
)


def _credential(harness: Harness, consumer_pid: str) -> str:
    """Return the credential of the latest start message sent for ``consumer_pid``."""
    start = [
        message
        for _url, message in harness.callbacks
        if message["@type"] == "TransferStartMessage" and message["consumerPid"] == consumer_pid
    ][-1]
    address = start["dataAddress"]
    assert isinstance(address, dict)
    properties = {item["name"]: item["value"] for item in address["endpointProperties"]}  # type: ignore[index,union-attr]
    assert properties["authType"] == "bearer"
    return str(properties["authorization"])


def _negotiated_transfer(harness: Harness, token: str, consumer_pid: str = "p1", *, automatic: bool = True) -> str:
    """Negotiate dataset4 and request its transfer; return the transfer process identifier."""
    _pid, agreement = harness.finalize(token, f"n-{consumer_pid}", offer=OFFER4)
    response = harness.transfer(token, agreement, consumer_pid, automatic=automatic)
    assert response.status_code == 201, response.text
    return response.json()["providerPid"]


def _pull(harness: Harness, credential: str | None, path: str = DATA_PATH, method: str = "GET"):
    headers = {} if credential is None else {"Authorization": f"Bearer {credential}"}
    return harness.client.request(method, path, headers=headers)


def _denied(response) -> bool:
    return (response.status_code, response.headers.get("www-authenticate")) == _DENIED


def test_the_negotiated_access_dataset_is_pulled_with_the_start_messages_credential() -> None:
    with Harness() as harness:
        token = harness.token()
        transfer = _negotiated_transfer(harness, token)
        start = harness.callbacks[-1][1]
        mcdsp_contract().validate("https://w3id.org/dspace/2025/1/transfer/transfer-start-message-schema.json", start)
        address = start["dataAddress"]
        assert isinstance(address, dict)
        assert address["endpoint"] == f"{BASE}{DATA_PATH}"
        credential = _credential(harness, "p1")
        assert address["endpointProperties"] == [
            {"@type": "EndpointProperty", "name": "authorization", "value": credential},
            {"@type": "EndpointProperty", "name": "authType", "value": "bearer"},
        ]
        assert len(credential) >= 43
        pulled = _pull(harness, credential)
        assert pulled.status_code == 200, pulled.text
        assert pulled.content == DATASET4_FILE.read_bytes()
        assert pulled.headers["content-type"].startswith("text/csv")
        assert pulled.headers["cache-control"] == "no-store"
        head = _pull(harness, credential, method="HEAD")
        assert head.status_code == 200 and head.content == b""
        assert head.headers["content-length"] == str(len(pulled.content))
        assert head.headers["content-type"] == pulled.headers["content-type"]
        # The transfer's state and the stored record never reveal the credential.
        state = harness.client.get(f"/dsp/2025-1/transfers/{transfer}", headers=_bearer(token))
        assert state.status_code == 200 and credential not in state.text
        record = harness.client.portal.call(harness.provider.connector._state.transfer, transfer)  # type: ignore[union-attr]
        assert credential not in repr(record)
        # A data credential is not a session token, nor a session token a data credential.
        assert harness.client.get(f"/dsp/2025-1/transfers/{transfer}", headers=_bearer(credential)).status_code == 401
        assert _denied(_pull(harness, token))


def test_a_configured_origin_with_a_trailing_slash_serves_the_same_data_plane() -> None:
    with Harness(base_url=f"{BASE}/") as harness:
        token = harness.token()
        _negotiated_transfer(harness, token)
        pulled = _pull(harness, _credential(harness, "p1"))
    assert pulled.status_code == 200, pulled.text
    assert pulled.content == DATASET4_FILE.read_bytes()


def test_the_data_plane_answers_as_an_rfc6750_protected_resource() -> None:
    with Harness() as harness:
        token = harness.token()
        _negotiated_transfer(harness, token)
        credential = _credential(harness, "p1")
        required = (401, _DATA_REALM)
        cases: list[tuple[str, str, list[tuple[str, str]], tuple[int, str]]] = [
            ("GET", DATA_PATH, [], required),
            ("GET", DATA_PATH, [("Authorization", f"Basic {credential}")], required),
            ("GET", DATA_PATH, [("Authorization", credential)], required),
            (
                "GET",
                DATA_PATH,
                [("Authorization", "Bearer")],
                (
                    400,
                    f'{_DATA_REALM}, error="invalid_request", error_description="the Bearer credential holds no token"',
                ),
            ),
            (
                "GET",
                DATA_PATH,
                [("Authorization", f"Bearer {credential}"), ("Authorization", f"Bearer {credential}")],
                (
                    400,
                    f'{_DATA_REALM}, error="invalid_request", error_description="send exactly one Authorization field"',
                ),
            ),
            ("GET", DATA_PATH, [("Authorization", f"Bearer {credential}x")], _DENIED),
            ("GET", "/dsp/data/unknown.csv", [("Authorization", f"Bearer {credential}")], _DENIED),
            ("GET", "/dsp/data/", [("Authorization", f"Bearer {credential}")], _DENIED),
            ("GET", "/dsp/data/unknown.csv", [], required),
        ]
        for method, path, headers, (status, challenge) in cases:
            response = harness.client.request(method, path, headers=headers)
            assert (response.status_code, response.headers.get("www-authenticate")) == (status, challenge), path
            assert response.headers["cache-control"] == "no-store"
            assert response.headers["x-content-type-options"] == "nosniff"
            assert response.json()["error"]
        # A path holding a control character never reaches the data plane: the request boundary answers it.
        stopped = harness.client.get("/dsp/data/dataset4.csv%0A", headers=_bearer(credential))
        assert (stopped.status_code, stopped.text, stopped.headers.get("www-authenticate")) == (404, "Not Found", None)
        # A credential that grants nothing here looks the same on a known and an unknown path.
        assert _wire(_pull(harness, "x" * 43)) == _wire(_pull(harness, "x" * 43, "/dsp/data/unknown.csv"))
        assert _wire(_pull(harness, credential, "/dsp/data/unknown.csv")) == _wire(_pull(harness, "x" * 43))
        for path in (DATA_PATH, "/dsp/data/unknown.csv"):
            refused = harness.client.post(path, headers=_bearer(credential))
            assert refused.status_code == 405 and refused.headers["allow"] == "GET, HEAD"
            assert refused.headers["cache-control"] == "no-store"
        assert _pull(harness, credential).status_code == 200


def test_an_unreadable_data_plane_file_answers_a_fixed_500(monkeypatch: pytest.MonkeyPatch) -> None:
    with Harness() as harness:
        token = harness.token()
        _negotiated_transfer(harness, token)
        credential = _credential(harness, "p1")
        served = _pull(harness, credential)
        assert served.status_code == 200
        assert served.headers["x-content-type-options"] == "nosniff"

        def unreadable(_path: Path) -> bytes:
            raise PermissionError("denied")

        monkeypatch.setattr(Path, "read_bytes", unreadable)
        failed = _pull(harness, credential)
        assert failed.status_code == 500
        assert failed.json()["error"] == "server_error"
        assert failed.headers["cache-control"] == "no-store"
        assert failed.headers["x-content-type-options"] == "nosniff"
        assert "denied" not in failed.text


def test_the_credential_follows_the_transfer_state() -> None:
    """Suspension, completion, termination and a provider resume end it; a consumer resume restores it."""
    with Harness() as harness:
        token = harness.token()
        connector = harness.provider.connector
        transfer = _negotiated_transfer(harness, token)
        credential = _credential(harness, "p1")
        process = f"/dsp/2025-1/transfers/{transfer}"

        def consumer_message(path_part: str, type_name: str) -> None:
            response = harness.client.post(
                f"{process}/{path_part}",
                json=_message(type_name, providerPid=transfer, consumerPid="p1", code="c", reason=["r"])
                if type_name != "TransferStartMessage"
                else _message(type_name, providerPid=transfer, consumerPid="p1"),
                headers=_bearer(token),
            )
            assert response.status_code == 200, response.text

        consumer_message("suspension", "TransferSuspensionMessage")
        assert _denied(_pull(harness, credential))
        consumer_message("start", "TransferStartMessage")
        assert _pull(harness, credential).status_code == 200

        harness.call(lambda: connector.suspend_transfer(transfer))
        assert _denied(_pull(harness, credential))
        consumer_message("start", "TransferStartMessage")  # a consumer resume undoes a provider suspension
        assert _pull(harness, credential).status_code == 200
        harness.call(lambda: connector.suspend_transfer(transfer))
        harness.call(lambda: connector.start_transfer(transfer))
        renewed = _credential(harness, "p1")
        assert renewed != credential
        assert _denied(_pull(harness, credential))
        assert _pull(harness, renewed).status_code == 200
        assert list(connector._state._data_credentials.values()) == [transfer]

        consumer_message("completion", "TransferCompletionMessage")
        assert _denied(_pull(harness, renewed))

        for index, terminate in enumerate(("consumer", "provider")):
            consumer_pid = f"q{index}"
            other = _negotiated_transfer(harness, token, consumer_pid)
            granted = _credential(harness, consumer_pid)
            assert _pull(harness, granted).status_code == 200
            if terminate == "consumer":
                response = harness.client.post(
                    f"/dsp/2025-1/transfers/{other}/termination",
                    json=_message(
                        "TransferTerminationMessage",
                        providerPid=other,
                        consumerPid=consumer_pid,
                        code="c",
                        reason=["r"],
                    ),
                    headers=_bearer(token),
                )
                assert response.status_code == 200, response.text
            else:
                harness.call(lambda other=other: connector.terminate_transfer(other))
            assert _denied(_pull(harness, granted))


@pytest.mark.parametrize("change", ["expired", "withdrawn", "downloadable", "format"])
def test_the_credential_ends_with_the_session_or_the_datasets_publication(change: str) -> None:
    with Harness() as harness:
        token = harness.token()
        _negotiated_transfer(harness, token)
        credential = _credential(harness, "p1")
        assert _pull(harness, credential).status_code == 200
        catalog = harness.provider.catalog
        if change == "expired":
            harness.now = EXPIRY  # before any sweep has run
        else:
            replaced = []
            for item in catalog.publications():
                if item.dataset is not None and item.dataset.dataset.id == DATASET4:
                    if change == "withdrawn":
                        continue
                    old = item.dataset.dataset
                    distribution = (
                        DatasetDistribution(access_url="/files/dataset4.csv")
                        if change == "downloadable"
                        else DatasetDistribution(access_url="/dsp/data/dataset4.json")
                    )
                    item = MCDSPPublicationRecord(
                        dataset=MCDSPDatasetPublication(
                            Dataset(
                                old.id,
                                old.title,
                                old.description,
                                old.publisher_id,
                                old.publisher_name,
                                (distribution,),
                            ),
                            license=item.dataset.license,
                            access_service_id=None if change == "downloadable" else item.dataset.access_service_id,
                        )
                    )
                replaced.append(item)
            catalog._inline_publications = tuple(replaced)
        assert _denied(_pull(harness, credential))
        if change == "expired":
            harness.now = EXPIRY - timedelta(microseconds=1)
            assert _pull(harness, credential).status_code == 200


def test_a_credential_works_while_its_start_is_in_flight_and_dies_if_delivery_fails() -> None:
    with Harness() as harness:
        token = harness.token()
        connector = harness.provider.connector
        transfer = _negotiated_transfer(harness, token, automatic=False)
        harness.gate = asyncio.Event()
        portal = harness.client.portal
        assert portal is not None
        delivery = portal.start_task_soon(connector.start_transfer, transfer)
        deadline = time.monotonic() + 10
        while not any(m["@type"] == "TransferStartMessage" for _u, m in harness.callbacks):
            assert time.monotonic() < deadline
            time.sleep(0.01)
        credential = _credential(harness, "p1")
        assert portal.call(connector._state.transfer, transfer).state == "REQUESTED"  # type: ignore[union-attr]
        assert _pull(harness, credential).status_code == 200  # the consumer may pull before the commit
        assert list(connector._state._data_credentials.values()) == [transfer]
        harness.fail_callbacks = True
        portal.call(harness.gate.set)
        with pytest.raises(DspProtocolError):
            delivery.result(timeout=10)
        harness.drain()
        assert _denied(_pull(harness, credential))


def test_a_replayed_transfer_request_during_a_pending_start_mints_one_credential() -> None:
    with Harness() as harness:
        token = harness.token()
        connector = harness.provider.connector
        _pid, agreement = harness.finalize(token, "n1", offer=OFFER4)
        harness.gate = asyncio.Event()
        request = _message(
            "TransferRequestMessage", consumerPid="p1", callbackAddress=CALLBACK, agreementId=agreement, format=CSV
        )
        connector.automatic_progression = True
        first = harness.client.post("/dsp/2025-1/transfers/request", json=request, headers=_bearer(token))
        assert first.status_code == 201, first.text
        deadline = time.monotonic() + 10
        while not any(m["@type"] == "TransferStartMessage" for _u, m in harness.callbacks):
            assert time.monotonic() < deadline
            time.sleep(0.01)
        replay = harness.client.post("/dsp/2025-1/transfers/request", json=request, headers=_bearer(token))
        assert replay.status_code == 201 and replay.json() == first.json()
        harness.client.portal.call(harness.gate.set)  # type: ignore[union-attr]
        harness.drain()
        starts = [m for _u, m in harness.callbacks if m["@type"] == "TransferStartMessage"]
        assert len(starts) == 1
        assert list(connector._state._data_credentials.values()) == [first.json()["providerPid"]]
        assert _pull(harness, _credential(harness, "p1")).status_code == 200


def test_a_failed_provider_resume_ends_both_credentials() -> None:
    with Harness() as harness:
        token = harness.token()
        connector = harness.provider.connector
        transfer = _negotiated_transfer(harness, token)
        old = _credential(harness, "p1")
        harness.call(lambda: connector.suspend_transfer(transfer))
        harness.fail_callbacks = True
        with pytest.raises(DspProtocolError):
            harness.call(lambda: connector.start_transfer(transfer))
        harness.drain()
        new = _credential(harness, "p1")
        assert new != old
        assert _denied(_pull(harness, old)) and _denied(_pull(harness, new))


def test_credentials_never_reach_the_logs(caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.DEBUG), Harness() as harness:
        token = harness.token()
        connector = harness.provider.connector
        transfer = _negotiated_transfer(harness, token)
        credentials = [_credential(harness, "p1")]
        harness.call(lambda: connector.suspend_transfer(transfer))
        harness.fail_callbacks = True
        harness.call(lambda: connector._run_automatic(connector.start_transfer(transfer)))
        harness.drain()
        credentials.append(_credential(harness, "p1"))
        _pull(harness, credentials[0])
    assert "automatic DSP callback failed" in caplog.text
    for credential in credentials:
        assert credential not in caplog.text


def test_a_credential_grants_only_its_own_agreements_dataset() -> None:
    """With two datasets on one data plane, a transfer's credential opens only its own dataset's file."""
    with Harness() as harness:
        other = f"{BASE}/datasets/other"
        provider = harness.provider
        catalog = provider.catalog
        catalog._inline_publications = (
            *catalog.publications(),
            MCDSPPublicationRecord(
                dataset=MCDSPDatasetPublication(
                    Dataset(
                        other,
                        "Other",
                        "A second negotiated-access dataset.",
                        f"{BASE}/participants/example",
                        "Materials Commons prototype publisher",
                        (DatasetDistribution(access_url="/dsp/data/other.csv"),),
                    ),
                    license="http://creativecommons.org/licenses/by/4.0/",
                    access_service_id=provider.config.service_id,
                )
            ),
        )
        token = harness.token()
        _negotiated_transfer(harness, token)
        credential = _credential(harness, "p1")
        files = {"/dataset4.csv": (DATASET4, DATASET4_FILE), "/other.csv": (other, DATASET4_FILE)}
        with TestClient(create_tier2_app(provider, data_files=files)) as client:
            own = client.get("/data/dataset4.csv", headers=_bearer(credential))
            foreign = client.get("/data/other.csv", headers=_bearer(credential))
        assert own.status_code == 200
        assert _denied(foreign)


@pytest.mark.parametrize("action", ["suspend", "complete", "terminate"])
def test_an_undelivered_provider_callback_ends_the_credential(action: str) -> None:
    """A consumer that refuses the provider's callbacks keeps no access through the out-of-sync transfer."""
    with Harness() as harness:
        token = harness.token()
        connector = harness.provider.connector
        transfer = _negotiated_transfer(harness, token)
        credential = _credential(harness, "p1")
        harness.fail_callbacks = True
        method = {
            "suspend": connector.suspend_transfer,
            "complete": connector.complete_transfer,
            "terminate": connector.terminate_transfer,
        }[action]
        with pytest.raises(DspProtocolError):
            harness.call(lambda: method(transfer))
        harness.drain()
        record = harness.client.portal.call(connector._state.transfer, transfer)  # type: ignore[union-attr]
        assert record.delivery.out_of_sync
        assert _denied(_pull(harness, credential))


def test_the_expiry_sweep_ends_the_credential() -> None:
    with Harness() as harness:
        token = harness.token()
        _negotiated_transfer(harness, token)
        credential = _credential(harness, "p1")
        harness.now = EXPIRY
        harness.sweep()
        harness.now = EXPIRY - timedelta(microseconds=1)  # only the sweep's termination refuses it now
        assert _denied(_pull(harness, credential))


def test_the_data_plane_closes_websockets_and_resolves_paths_under_a_root_path() -> None:
    harness = Harness()

    async def mounted(scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] in ("http", "websocket"):
            scope = {**scope, "root_path": "/api", "path": "/api" + scope["path"]}
        await harness.app(scope, receive, send)

    with harness, TestClient(mounted) as client:
        token = harness.token()
        _negotiated_transfer(harness, token)
        credential = _credential(harness, "p1")
        assert client.get(DATA_PATH, headers=_bearer(credential)).content == DATASET4_FILE.read_bytes()
        assert _denied(client.get("/dsp/data/unknown.csv", headers=_bearer(credential)))
        with pytest.raises(WebSocketDisconnect), client.websocket_connect(DATA_PATH) as socket:
            socket.receive_text()
