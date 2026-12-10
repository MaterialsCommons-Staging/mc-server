"""Admission limits (``429``), the bounded round-robin callback scheduler, and retention and eviction of DSP records.

Mirrors *httk-serve*'s ``tests/test_dsp_admission.py`` (c8c6f99), adapted to the
connector's structure: a ``REQUESTED`` transfer's start is the only start a
repeated request sends again (a ``STARTED`` transfer's is not repeated), and a
transfer holds one data credential at a time.
"""

import asyncio
import logging
import random
import socket
import threading
import time
from collections import Counter
from collections.abc import Awaitable, Callable, Coroutine, Mapping
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from functools import cache, partial
from typing import Any, Self

import pytest
from httk.serve.http import webhook
from httk.serve.http.webhook import PinnedHttpsJsonPoster, WebhookSender, WebhookTransportError, _ResolvedAddress
from httk.serve.jsondata import JsonValue, freeze_json
from starlette.testclient import TestClient
from test_tier2_sessions import (
    CALLBACK,
    CSV,
    OFFER,
    OFFER4,
    Harness,
    _credential,
    _denied,
    _negotiated_transfer,
    _pull,
)

from mc_server import create_app
from mc_server.anonymous_session import AnonymousSessions
from mc_server.limits import Limits
from mc_server.tier1 import DSP_CONTEXT
from mc_server.tier1.catalogue import CatalogService
from mc_server.tier1.errors import DspProtocolError, process_not_found
from mc_server.tier2.api import create_dsp_app
from mc_server.tier2.connector import service as service_module
from mc_server.tier2.connector._scheduler import MAX_DEFERRALS, CallbackScheduler, DeferredDelivery, Delivery
from mc_server.tier2.connector.models import AgreementRecord, DeliveryStatus, NegotiationRecord, TransferRecord
from mc_server.tier2.connector.service import ConnectorService
from mc_server.tier2.connector.state import DspState

ALICE, BOB, CAROL = "party-alice", "party-bob", "party-carol"
BASE = "https://provider.example"
KEY = bytes(range(32, 64))
NOW = datetime(2026, 12, 10, tzinfo=UTC)
EXPIRY = NOW + timedelta(days=1)
TARPIT = "https://tarpit.example/callback"
FAILING = "https://failing.example/callback"
LOGGER = "mc_server.tier2.connector.service"
REASONS = {
    "too-many-processes": "too many processes are retained; retry later",
    "too-many-callbacks": "too many callbacks are pending; retry later",
}


class _StandInCapacityError(WebhookTransportError):
    """The sender's capacity error where *httk-serve* (2.1.5) has none."""


CAPACITY_ERROR: type[WebhookTransportError] = getattr(webhook, "CallbackCapacityError", _StandInCapacityError)


async def _deliver_with_retries(
    sender: WebhookSender, url: str, document: dict[str, JsonValue], *, attempts: int = 2
) -> None:
    """``deliver_with_retries`` as later *httk-serve* releases define it: a capacity error propagates at once."""
    failure = WebhookTransportError("callback delivery was not attempted")
    for _attempt in range(attempts):
        try:
            status = await sender(url, document)
        except CAPACITY_ERROR:
            raise
        except WebhookTransportError as error:
            failure = error
            continue
        except Exception as error:
            failure = WebhookTransportError(f"callback transport failed: {error.__class__.__name__}")
            continue
        if 200 <= status < 300:
            return
        failure = WebhookTransportError(f"callback returned HTTP {status}")
    raise failure


@pytest.fixture(autouse=True)
def _capacity_errors(monkeypatch: pytest.MonkeyPatch) -> None:
    """On *httk-serve* 2.1.5, give the connector the capacity error of later releases, detected structurally."""
    if CAPACITY_ERROR is _StandInCapacityError:
        monkeypatch.setattr(service_module, "_CAPACITY_ERROR", _StandInCapacityError)
        monkeypatch.setattr(service_module, "deliver_with_retries", _deliver_with_retries)


class Clock:
    """Settable connector clock."""

    def __init__(self) -> None:
        self.now = NOW

    def __call__(self) -> datetime:
        return self.now


class Tarpit:
    """Callback sender: a delivery to the tarpit host waits until released, others are acknowledged at once.

    ``capacity_errors`` upcoming calls raise the sender's capacity error instead. The failing host
    answers every message but a termination with ``500``.
    """

    def __init__(self) -> None:
        self.calls: list[tuple[str, dict[str, JsonValue]]] = []
        self.waiting: list[asyncio.Event] = []
        self.capacity_errors = 0

    async def __call__(self, url: str, document: dict[str, JsonValue]) -> int:
        self.calls.append((url, document))
        if self.capacity_errors:
            self.capacity_errors -= 1
            raise CAPACITY_ERROR("no delivery slot became free in time")
        if url.startswith(TARPIT):
            event = asyncio.Event()
            self.waiting.append(event)
            await event.wait()
        if url.startswith(FAILING) and "Termination" not in str(document["@type"]):
            return 500
        return 204

    def release_one(self) -> None:
        self.waiting.pop(0).set()

    def release_all(self) -> None:
        for event in self.waiting:
            event.set()
        self.waiting.clear()

    def types(self) -> list[str]:
        return [str(document["@type"]) for _url, document in self.calls]

    def for_process(self, provider_pid: str) -> list[str]:
        return [str(document["@type"]) for _url, document in self.calls if document["providerPid"] == provider_pid]


@cache
def _catalog() -> CatalogService:
    """The composed server's Tier 1 catalogue, built once: ``dataset1`` is served in CSV through the connector."""
    return create_app(BASE).state.prototype_provider.catalog


def _connector(
    sender: WebhookSender, clock: Callable[[], datetime] | None = None, *, automatic: bool = True, **limits: int
) -> ConnectorService:
    return ConnectorService(
        _catalog(),
        automatic_progression=automatic,
        callback_sender=sender,
        utc_clock=clock or Clock(),
        limits=limits or None,
    )


class App:
    """The composed application with a settable session clock and the given callback sender and limits."""

    def __init__(self, sender: WebhookSender, clock: Clock | None = None, *, limits: Limits | None = None) -> None:
        self.clock = clock or Clock()
        self.sessions = AnonymousSessions(key=KEY, clock=self.clock)
        app = create_app(BASE, callback_sender=sender, sessions=self.sessions, limits=limits)
        self.connector: ConnectorService = app.state.prototype_provider.connector
        self.client = TestClient(app, follow_redirects=False, raise_server_exceptions=False)

    def __enter__(self) -> Self:
        self.client.__enter__()
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.client.__exit__(*exc_info)

    def party(self) -> tuple[str, dict[str, str]]:
        """Open a session; return its party and its authorization header."""
        response = self.client.post("/dsp/session")
        assert response.status_code == 200, response.text
        token = response.json()["access_token"]
        identity = self.sessions.authenticate(f"Bearer {token}")
        assert identity is not None
        return identity.party, {"Authorization": f"Bearer {token}"}

    def call(self, action: Callable[..., Awaitable[Any]], *args: object) -> Any:
        async def run() -> Any:
            return await action(*args)

        portal = self.client.portal
        assert portal is not None
        return portal.call(run)


def _scheduler(connector: ConnectorService) -> CallbackScheduler:
    scheduler = connector._callback_scheduler
    assert scheduler is not None
    return scheduler


def _message(type_name: str, **members: object) -> dict[str, object]:
    return {"@context": [DSP_CONTEXT], "@type": type_name, **members}


def _negotiation_request(
    consumer_pid: str, callback: str = CALLBACK, offer: dict[str, JsonValue] = OFFER
) -> dict[str, object]:
    return _message("ContractRequestMessage", consumerPid=consumer_pid, callbackAddress=callback, offer=offer)


def _transfer_request(agreement: str, consumer_pid: str) -> dict[str, object]:
    return _message(
        "TransferRequestMessage", consumerPid=consumer_pid, callbackAddress=CALLBACK, agreementId=agreement, format=CSV
    )


async def _until(predicate: Callable[[], bool]) -> None:
    for _round in range(2000):
        if predicate():
            return
        await asyncio.sleep(0)
    raise AssertionError("the expected state was never reached")


async def _negotiation(
    connector: ConnectorService,
    consumer: str = ALICE,
    consumer_pid: str = "n1",
    *,
    expires: datetime | None = None,
    automatic: bool = False,
    tarpit: bool = False,
    offer: dict[str, JsonValue] = OFFER,
) -> str:
    """Request a negotiation, with automatic progression only when asked; return its provider process identifier."""
    previous = connector.automatic_progression
    connector.automatic_progression = automatic
    try:
        message = _negotiation_request(consumer_pid, TARPIT if tarpit else CALLBACK, offer)
        created = await connector.request_negotiation(message, consumer=consumer, consumer_expires_at=expires)
    finally:
        connector.automatic_progression = previous
    return str(created["providerPid"])


async def _finalized(
    connector: ConnectorService,
    consumer: str = ALICE,
    consumer_pid: str = "f1",
    *,
    expires: datetime | None = None,
    offer: dict[str, JsonValue] = OFFER,
) -> tuple[str, str]:
    """Drive a negotiation to FINALIZED without automatic callbacks; return its process and agreement identifiers.

    ``OFFER`` is of the downloadable ``dataset1``; ``OFFER4`` of ``dataset4``, whose start carries a data credential.
    """
    pid = await _negotiation(connector, consumer, consumer_pid, expires=expires, offer=offer)
    previous = connector.automatic_progression
    connector.automatic_progression = False
    try:
        await connector.send_agreement(pid)
        await connector.verify_agreement(
            pid,
            _message("ContractAgreementVerificationMessage", providerPid=pid, consumerPid=consumer_pid),
            consumer=consumer,
        )
        await connector.finalize_negotiation(pid)
    finally:
        connector.automatic_progression = previous
    record = await connector._state.negotiation(pid)
    assert record.agreement is not None
    return pid, record.agreement.id


async def _transfer(
    connector: ConnectorService,
    agreement: str,
    consumer_pid: str,
    consumer: str = ALICE,
    *,
    expires: datetime | None = None,
    start: bool = False,
) -> str:
    """Request a transfer without automatic callbacks, optionally starting it; return its process identifier."""
    previous = connector.automatic_progression
    connector.automatic_progression = False
    try:
        created = await connector.request_transfer(
            _transfer_request(agreement, consumer_pid), consumer=consumer, consumer_expires_at=expires
        )
        pid = str(created["providerPid"])
        if start:
            await connector.start_transfer(pid)
    finally:
        connector.automatic_progression = previous
    return pid


def _consumer_termination(kind: str, pid: str, consumer_pid: str) -> dict[str, object]:
    type_name = "ContractNegotiationTerminationMessage" if kind == "negotiation" else "TransferTerminationMessage"
    return _message(type_name, providerPid=pid, consumerPid=consumer_pid, code="c", reason=["r"])


def _completion(pid: str, consumer_pid: str) -> dict[str, object]:
    return _message("TransferCompletionMessage", providerPid=pid, consumerPid=consumer_pid)


def _assert_429(response, kind: str, code: str, pids: tuple[str, str] = ("", "")) -> None:  # type: ignore[no-untyped-def]
    assert response.status_code == 429, response.text
    assert response.headers["retry-after"] == "30"
    assert response.headers["cache-control"] == "no-store"
    document = response.json()
    assert document["@type"] == ("ContractNegotiationError" if kind == "negotiation" else "TransferError")
    assert (document["code"], document["reason"]) == (code, [REASONS[code]])
    assert (document["providerPid"], document["consumerPid"]) == pids


def _assert_refused(error: pytest.ExceptionInfo[DspProtocolError], code: str) -> None:
    assert (error.value.status_code, error.value.code, error.value.detail) == (429, code, REASONS[code])


def _assert_scheduler_idle(scheduler: CallbackScheduler) -> None:
    """Nothing is pending, queued or running, and no bookkeeping entry is left behind."""
    assert (scheduler.total, scheduler.background_total) == (0, 0)
    assert (scheduler._live.by_party, scheduler._background.by_party) == ({}, {})
    assert (scheduler._queues, list(scheduler._ring), scheduler._running) == ({}, [], {})
    assert (scheduler._running_hosts, scheduler._running_background, scheduler._processes) == ({}, 0, {})


def _assert_indexes_resolve(state: DspState) -> None:
    """Every index entry resolves to the record it names, and every record is indexed and counted."""
    for (consumer, agreement_id), pid in state._agreements.items():
        negotiation = state._negotiations[pid]
        assert negotiation.consumer == consumer
        assert negotiation.agreement is not None and negotiation.agreement.id == agreement_id
    for (consumer, consumer_pid), pid in state._transfers_by_consumer.items():
        transfer = state._transfers[pid]
        assert (transfer.consumer, transfer.consumer_pid) == (consumer, consumer_pid)
    for digest, pid in state._data_credentials.items():
        assert state._transfers[pid].data_credential_sha256 == digest
    for pid, transfer in state._transfers.items():
        assert state._transfers_by_consumer[(transfer.consumer, transfer.consumer_pid)] == pid
        digest = transfer.data_credential_sha256
        assert digest is None or state._data_credentials[digest] == pid
    for pid, negotiation in state._negotiations.items():
        if negotiation.agreement is not None:
            assert state._agreements[(negotiation.consumer, negotiation.agreement.id)] == pid
    records = (*state._negotiations.values(), *state._transfers.values())
    assert state._records_by_party == dict(Counter(record.consumer for record in records))


# Process limits.


def test_a_party_beyond_its_process_limit_is_refused_429_and_nothing_is_stored() -> None:
    with App(Tarpit(), limits={"processes_per_party": 3}) as app:
        connector = app.connector
        connector.automatic_progression = False
        alice, as_alice = app.party()
        _pid, agreement = app.call(_finalized, connector, alice)
        client = app.client
        first = client.post("/dsp/2025-1/transfers/request", json=_transfer_request(agreement, "t1"), headers=as_alice)
        assert first.status_code == 201, first.text
        second = client.post("/dsp/2025-1/transfers/request", json=_transfer_request(agreement, "t2"), headers=as_alice)
        assert second.status_code == 201, second.text
        # A finalized negotiation and two transfers: the party holds its limit.
        refused = client.post("/dsp/2025-1/negotiations/request", json=_negotiation_request("n2"), headers=as_alice)
        _assert_429(refused, "negotiation", "too-many-processes")
        refused = client.post(
            "/dsp/2025-1/transfers/request", json=_transfer_request(agreement, "t3"), headers=as_alice
        )
        _assert_429(refused, "transfer", "too-many-processes")
        assert (len(connector._state._negotiations), len(connector._state._transfers)) == (1, 2)
        # An identical repeated request is no new process and is answered as before.
        replay = client.post("/dsp/2025-1/transfers/request", json=_transfer_request(agreement, "t1"), headers=as_alice)
        assert (replay.status_code, replay.json()) == (201, first.json())
        # A terminal process is retained, and still counts, until it is evicted.
        transfer = first.json()["providerPid"]
        terminated = client.post(
            f"/dsp/2025-1/transfers/{transfer}/termination",
            json=_consumer_termination("transfer", transfer, "t1"),
            headers=as_alice,
        )
        assert terminated.status_code == 200, terminated.text
        refused = client.post(
            "/dsp/2025-1/transfers/request", json=_transfer_request(agreement, "t3"), headers=as_alice
        )
        _assert_429(refused, "transfer", "too-many-processes")
        # Another party has its own allowance.
        _bob, as_bob = app.party()
        bob = client.post("/dsp/2025-1/negotiations/request", json=_negotiation_request("n1"), headers=as_bob)
        assert bob.status_code == 201, bob.text
        _assert_indexes_resolve(connector._state)


def test_the_total_process_limit_refuses_every_party() -> None:
    async def exercise() -> None:
        connector = _connector(Tarpit(), automatic=False, processes=2)
        await _negotiation(connector, ALICE)
        await _negotiation(connector, BOB)
        for consumer in (ALICE, CAROL):
            with pytest.raises(DspProtocolError) as refused:
                await _negotiation(connector, consumer, "n2")
            _assert_refused(refused, "too-many-processes")
        assert len(connector._state._negotiations) == 2

    asyncio.run(exercise())


def test_negotiations_reusing_a_consumer_pid_are_separate_processes_and_each_counts() -> None:
    """A party may reuse a ``consumerPid`` across negotiations (not indexed, as in *httk-serve*); the caps bound it."""

    async def exercise() -> None:
        connector = _connector(Tarpit(), automatic=False, processes_per_party=3)
        pids = {await _negotiation(connector, ALICE, "same") for _index in range(3)}
        assert len(pids) == 3
        with pytest.raises(DspProtocolError) as refused:
            await _negotiation(connector, ALICE, "same")
        _assert_refused(refused, "too-many-processes")
        assert connector._state._records_by_party == {ALICE: 3}

    asyncio.run(exercise())


# Pending-callback limits on every request that schedules an automatic callback.


OPERATIONS = ["negotiation_request", "agreement_verification", "transfer_request", "replay_requested"]


@pytest.mark.parametrize("scope", ["party", "total"])
@pytest.mark.parametrize("operation", OPERATIONS)
def test_a_request_whose_callback_cannot_be_admitted_is_refused_429_and_changes_nothing(
    operation: str, scope: str
) -> None:
    tarpit = Tarpit()
    limits: Limits = {"pending_callbacks_per_party": 1} if scope == "party" else {"pending_callbacks": 1}
    with App(tarpit, limits=limits) as app:
        connector = app.connector
        alice, as_alice = app.party()

        async def prepare() -> tuple[str, str, str]:
            """Return the request path, its body's agreement, and the process it addresses."""
            if operation == "agreement_verification":
                pid = await _negotiation(connector, alice, "n1")
                previous, connector.automatic_progression = connector.automatic_progression, False
                await connector.send_agreement(pid)
                connector.automatic_progression = previous
                return f"/dsp/2025-1/negotiations/{pid}/agreement/verification", "", pid
            if operation == "negotiation_request":
                return "/dsp/2025-1/negotiations/request", "", ""
            _pid, agreement = await _finalized(connector, alice)
            if operation == "transfer_request":
                return "/dsp/2025-1/transfers/request", agreement, ""
            transfer = await _transfer(connector, agreement, "t1", alice)
            return "/dsp/2025-1/transfers/request", agreement, transfer

        path, agreement, process = app.call(prepare)

        def body() -> dict[str, object]:
            if operation == "negotiation_request":
                return _negotiation_request("n2")
            if operation == "agreement_verification":
                return _message("ContractAgreementVerificationMessage", providerPid=process, consumerPid="n1")
            return _transfer_request(agreement, "t1")

        def snapshot() -> tuple[object, ...]:
            state = connector._state
            return (
                tuple(state._negotiations.values()),
                tuple(state._transfers.values()),
                dict(state._data_credentials),
                len(tarpit.calls),
            )

        # Another delivery, stuck at a tarpit, holds the only admission there is.
        occupant = alice if scope == "party" else BOB

        async def occupy() -> None:
            await _negotiation(connector, occupant, "occupant", automatic=True, tarpit=True)
            await _until(lambda: len(tarpit.waiting) == 1)

        app.call(occupy)
        before = snapshot()
        refused = app.client.post(path, json=body(), headers=as_alice)
        kind = "negotiation" if operation in ("negotiation_request", "agreement_verification") else "transfer"
        own = (process, "n1") if operation == "agreement_verification" else ("", "")
        _assert_429(refused, kind, "too-many-callbacks", own)
        assert snapshot() == before
        assert _scheduler(connector).total == 1

        app.call(_release_and_drain, tarpit, connector)
        assert _scheduler(connector).total == 0
        sent = len(tarpit.calls)
        accepted = app.client.post(path, json=body(), headers=as_alice)
        assert accepted.status_code in (200, 201), accepted.text
        app.call(connector.drain_automatic)
        expected = {
            "negotiation_request": "ContractAgreementMessage",
            "agreement_verification": "ContractNegotiationEventMessage",
        }.get(operation, "TransferStartMessage")
        assert tarpit.types()[sent:] == [expected]
        assert _scheduler(connector).total == 0
        _assert_indexes_resolve(connector._state)


async def _release_and_drain(tarpit: Tarpit, connector: ConnectorService) -> None:
    tarpit.release_all()
    await connector.drain_automatic()


def test_a_replayed_request_for_a_started_transfer_needs_no_admission_and_sends_nothing() -> None:
    """Only a ``REQUESTED`` transfer's start is sent again: a ``STARTED`` transfer's replay is a read."""
    tarpit = Tarpit()
    with App(tarpit, limits={"pending_callbacks_per_party": 1}) as app:
        connector = app.connector
        alice, as_alice = app.party()

        async def prepare() -> tuple[str, str]:
            _pid, agreement = await _finalized(connector, alice)
            transfer = await _transfer(connector, agreement, "t1", alice, start=True)
            await _negotiation(connector, alice, "occupant", automatic=True, tarpit=True)
            await _until(lambda: len(tarpit.waiting) == 1)
            return agreement, transfer

        agreement, transfer = app.call(prepare)
        sent = len(tarpit.calls)
        replay = app.client.post(
            "/dsp/2025-1/transfers/request", json=_transfer_request(agreement, "t1"), headers=as_alice
        )
        assert (replay.status_code, replay.json()["providerPid"], replay.json()["state"]) == (201, transfer, "STARTED")
        app.call(_release_and_drain, tarpit, connector)
        assert len(tarpit.calls) == sent
        assert tarpit.for_process(transfer) == ["TransferStartMessage"]
        _assert_scheduler_idle(_scheduler(connector))


def test_a_replay_whose_start_is_still_queued_schedules_no_second_start() -> None:
    async def exercise() -> None:
        tarpit = Tarpit()
        connector = _connector(tarpit, callback_concurrency=1, pending_callbacks_per_party=1)
        _pid, agreement = await _finalized(connector)
        await _negotiation(connector, CAROL, "hold", automatic=True, tarpit=True)
        await _until(lambda: len(tarpit.waiting) == 1)
        first = await connector.request_transfer(_transfer_request(agreement, "t1"), consumer=ALICE)
        transfer = str(first["providerPid"])
        scheduler = _scheduler(connector)
        assert (scheduler.pending(ALICE), scheduler.busy("transfer", transfer)) == (1, True)
        # ALICE holds its only admission; the replay needs none, and is answered as before.
        assert await connector.request_transfer(_transfer_request(agreement, "t1"), consumer=ALICE) == first
        assert (scheduler.pending(ALICE), scheduler.total) == (1, 2)
        tarpit.release_all()
        await connector.drain_automatic()
        assert tarpit.for_process(transfer).count("TransferStartMessage") == 1
        assert connector._state._transfers[transfer].state == "STARTED"
        _assert_scheduler_idle(scheduler)

    asyncio.run(exercise())


def test_a_start_held_for_its_response_is_busy_until_it_settles_or_is_given_back() -> None:
    async def exercise() -> None:
        tarpit = Tarpit()
        connector = _connector(tarpit)
        _pid, agreement = await _finalized(connector)
        batch = connector.automatic_batch()
        first = await connector.request_transfer(
            _transfer_request(agreement, "t1"), consumer=ALICE, _automatic_batch=batch
        )
        transfer = str(first["providerPid"])
        scheduler = _scheduler(connector)
        assert (scheduler.busy("transfer", transfer), scheduler.pending(ALICE)) == (True, 1)
        # A replay before the response's hook released the start schedules nothing more.
        assert await connector.request_transfer(_transfer_request(agreement, "t1"), consumer=ALICE) == first
        assert scheduler.pending(ALICE) == 1
        await connector.release_automatic(batch)
        await connector.drain_automatic()
        assert tarpit.for_process(transfer) == ["TransferStartMessage"]
        _assert_scheduler_idle(scheduler)
        # A held start that is given back leaves the process idle again.
        batch = connector.automatic_batch()
        second = await connector.request_transfer(
            _transfer_request(agreement, "t2"), consumer=ALICE, _automatic_batch=batch
        )
        assert scheduler.busy("transfer", str(second["providerPid"]))
        connector._discard_automatic(batch)
        _assert_scheduler_idle(scheduler)

    asyncio.run(exercise())


@pytest.mark.parametrize("kind", ["negotiation", "transfer"])
def test_a_delivery_cancelled_while_waiting_to_commit_its_acknowledgement_releases_its_reservation(
    kind: str,
) -> None:
    async def exercise() -> None:
        tarpit = Tarpit()
        connector = _connector(tarpit, automatic=False)
        lock = connector._state._lock
        if kind == "negotiation":
            pid = await _negotiation(connector)
            send = connector.send_agreement(pid)
        else:
            _negotiation_pid, agreement = await _finalized(connector, offer=OFFER4)
            pid = await _transfer(connector, agreement, "t1")
            send = connector.start_transfer(pid)

        async def acknowledge_holding_the_lock(_url: str, _document: dict[str, JsonValue]) -> int:
            await lock.acquire()
            return 204

        connector._sender = acknowledge_holding_the_lock
        task = asyncio.create_task(send)
        await _until(lambda: lock.locked())
        for _round in range(5):
            await asyncio.sleep(0)
        task.cancel()
        lock.release()
        with pytest.raises(asyncio.CancelledError):
            await task
        state = connector._state
        record: NegotiationRecord | TransferRecord = (
            state._negotiations[pid] if kind == "negotiation" else state._transfers[pid]
        )
        assert (record.state, record.pending_transition) == ("REQUESTED", None)
        assert record.delivery.out_of_sync
        assert record.delivery.last_error == "acknowledged callback was not recorded: CancelledError"
        # The start's credential stays indexed, but an out-of-sync transfer grants nothing.
        assert list(state._data_credentials.values()) == ([] if kind == "negotiation" else [pid])

    asyncio.run(exercise())


def test_a_replayed_start_finding_no_capacity_is_queued_again() -> None:
    async def exercise() -> None:
        tarpit = Tarpit()
        connector = _connector(tarpit)
        _pid, agreement = await _finalized(connector, offer=OFFER4)
        transfer = await _transfer(connector, agreement, "t1")
        tarpit.capacity_errors = 1
        await connector.request_transfer(_transfer_request(agreement, "t1"), consumer=ALICE)
        await connector.drain_automatic()
        assert tarpit.for_process(transfer) == ["TransferStartMessage"] * 2
        record = connector._state._transfers[transfer]
        assert (record.state, record.pending_transition, record.delivery) == ("STARTED", None, DeliveryStatus())
        assert list(connector._state._data_credentials.values()) == [transfer]
        _assert_scheduler_idle(_scheduler(connector))

    asyncio.run(exercise())


def test_a_party_flooding_a_tarpit_delays_another_partys_callback_by_one_round_only() -> None:
    async def exercise() -> None:
        tarpit = Tarpit()
        connector = _connector(tarpit, callback_concurrency=2)
        attacker = [
            await _negotiation(connector, ALICE, f"a{index}", automatic=True, tarpit=True) for index in range(16)
        ]
        with pytest.raises(DspProtocolError) as refused:
            await _negotiation(connector, ALICE, "a16", automatic=True, tarpit=True)
        _assert_refused(refused, "too-many-callbacks")
        await _until(lambda: len(tarpit.waiting) == 2)
        victim = await _negotiation(connector, BOB, "v1", automatic=True)
        scheduler = _scheduler(connector)
        assert (scheduler.pending(ALICE), scheduler.pending(BOB)) == (16, 1)
        released = 0
        while not tarpit.for_process(victim):
            calls = len(tarpit.calls)
            tarpit.release_one()
            released += 1
            await _until(lambda: len(tarpit.calls) > calls)  # noqa: B023  # awaited before the next iteration
        # The two running attacker deliveries, then one more attacker turn, then the victim's.
        assert released == 2
        dispatched = [str(document["providerPid"]) for _url, document in tarpit.calls]
        assert dispatched == [*attacker[:3], victim]
        await _until(lambda: connector._state._negotiations[victim].state == "AGREED")
        assert scheduler.pending(ALICE) == 14
        while tarpit.waiting or scheduler.total:
            tarpit.release_all()
            await asyncio.sleep(0)
        await connector.drain_automatic()
        assert dispatched + [pid for pid in attacker if pid not in dispatched] == [
            str(document["providerPid"]) for _url, document in tarpit.calls
        ]
        assert all(connector._state._negotiations[pid].state == "AGREED" for pid in attacker)

    asyncio.run(exercise())


def test_round_robin_keeps_each_partys_order_and_forgets_empty_queues() -> None:
    async def exercise() -> None:
        tarpit = Tarpit()
        connector = _connector(tarpit, callback_concurrency=1)
        first = await _negotiation(connector, CAROL, "hold", automatic=True, tarpit=True)
        await _until(lambda: len(tarpit.waiting) == 1)
        alice = [await _negotiation(connector, ALICE, f"a{index}", automatic=True) for index in range(3)]
        bob = [await _negotiation(connector, BOB, f"b{index}", automatic=True) for index in range(2)]
        scheduler = _scheduler(connector)
        assert list(scheduler._ring) == [ALICE, BOB]
        tarpit.release_all()
        await connector.drain_automatic()
        order = [str(document["providerPid"]) for _url, document in tarpit.calls]
        assert order == [first, alice[0], bob[0], alice[1], bob[1], alice[2]]
        assert (scheduler._queues, list(scheduler._ring), scheduler._live.by_party, scheduler.total) == ({}, [], {}, 0)

    asyncio.run(exercise())


def test_expiry_terminations_are_background_deliveries_bounded_apart_from_live_callbacks() -> None:
    async def exercise() -> None:
        tarpit, clock = Tarpit(), Clock()
        connector = _connector(
            tarpit, clock, callback_concurrency=2, pending_callbacks_per_party=2, pending_callbacks=3
        )
        alice = [await _negotiation(connector, ALICE, f"a{index}", expires=EXPIRY, tarpit=True) for index in range(3)]
        bob = [await _negotiation(connector, BOB, f"b{index}", expires=EXPIRY, tarpit=True) for index in range(2)]
        clock.now = EXPIRY
        # Two of ALICE's (its party bound), then one of BOB's (the total bound); the rest wait for a later run.
        assert await connector.terminate_expired() == 3
        scheduler = _scheduler(connector)
        assert (scheduler.background_total, scheduler.total) == (3, 0)
        assert (scheduler.pending(ALICE, background=True), scheduler.pending(BOB, background=True)) == (2, 1)
        records = connector._state._negotiations
        reserved = {pid for pid in (*alice, *bob) if records[pid].pending_transition is not None}
        assert reserved == {*alice[:2], bob[0]}
        assert scheduler.processes() == {("negotiation", pid) for pid in reserved}
        # Background deliveries hold at most half of the two slots: one waits at the tarpit, one slot stays free.
        await _until(lambda: len(tarpit.waiting) == 1)
        assert len(scheduler._running) == 1
        assert await connector.terminate_expired() == 0
        # A live party is admitted, and its callback is delivered while the terminations wait.
        live = await _negotiation(connector, CAROL, automatic=True)
        await _until(lambda: records[live].state == "AGREED" and scheduler.total == 0)
        assert (scheduler.background_total, len(tarpit.waiting)) == (3, 1)
        while scheduler.background_total:
            tarpit.release_all()
            await asyncio.sleep(0)
        assert await connector.terminate_expired() == 2
        while scheduler.background_total:
            tarpit.release_all()
            await asyncio.sleep(0)
        await connector.drain_automatic()
        assert tarpit.types().count("ContractNegotiationTerminationMessage") == 5
        for pid in (*alice, *bob):
            assert (records[pid].state, records[pid].pending_transition, records[pid].delivery.out_of_sync) == (
                "TERMINATED",
                None,
                False,
            )
            assert records[pid].terminal_at == EXPIRY
        _assert_scheduler_idle(scheduler)

    asyncio.run(exercise())


def test_a_thousand_expired_tarpit_processes_never_lock_a_live_party_out() -> None:
    """Default limits: 2 expired parties with 600 processes each, every termination to a host that never answers."""

    async def exercise() -> None:
        tarpit, clock = Tarpit(), Clock()
        connector = _connector(tarpit, clock)
        for consumer in (ALICE, BOB):
            for index in range(600):
                await _negotiation(connector, consumer, f"p{index}", expires=EXPIRY, tarpit=True)
        clock.now = EXPIRY
        per_party = connector.limits["pending_callbacks_per_party"]
        assert await connector.terminate_expired() == 2 * per_party
        scheduler = _scheduler(connector)
        await _until(lambda: len(tarpit.waiting) == connector.limits["callback_concurrency_per_host"])
        assert (scheduler.total, scheduler.background_total) == (0, 2 * per_party)
        assert await connector.terminate_expired() == 0
        # Every live request is admitted and its callback delivered while the terminations wait.
        live = await _negotiation(connector, CAROL, "live", automatic=True)
        await _until(lambda: connector._state._negotiations[live].state == "AGREED")
        verified = _message("ContractAgreementVerificationMessage", providerPid=live, consumerPid="live")
        await connector.verify_agreement(live, verified, consumer=CAROL)
        await _until(lambda: connector._state._negotiations[live].state == "FINALIZED")
        agreement = connector._state._negotiations[live].agreement
        assert agreement is not None
        created = await connector.request_transfer(_transfer_request(agreement.id, "t1"), consumer=CAROL)
        await _until(lambda: connector._state._transfers[str(created["providerPid"])].state == "STARTED")
        assert len(tarpit.waiting) == connector.limits["callback_concurrency_per_host"]
        # After the grace period every record of the expired parties goes, with its waiting terminations.
        clock.now = EXPIRY + timedelta(seconds=connector.limits["expired_party_grace_seconds"])
        assert await connector.evict_records() == 1200
        assert connector._state._records_by_party == {CAROL: 2}
        _assert_scheduler_idle(scheduler)
        tarpit.release_all()

    asyncio.run(exercise())


def test_a_party_whose_oldest_callback_waits_for_its_host_does_not_hold_up_other_parties() -> None:
    async def exercise() -> None:
        tarpit = Tarpit()
        connector = _connector(tarpit, callback_concurrency=2, callback_concurrency_per_host=1)
        await _negotiation(connector, CAROL, "hold", automatic=True, tarpit=True)
        await _until(lambda: len(tarpit.waiting) == 1)
        alice = [await _negotiation(connector, ALICE, f"a{index}", automatic=True, tarpit=True) for index in range(2)]
        bob = [await _negotiation(connector, BOB, f"b{index}", automatic=True) for index in range(2)]
        records = connector._state._negotiations
        # ALICE is first in turn, but its host is full: both of BOB's callbacks go through the free slot.
        scheduler = _scheduler(connector)
        await _until(lambda: all(records[pid].state == "AGREED" for pid in bob) and not scheduler.pending(BOB))
        assert [delivery.process[1] for delivery in scheduler._queues[ALICE]] == alice
        assert (len(tarpit.calls), scheduler.pending(ALICE), scheduler.pending(BOB)) == (3, 2, 0)
        assert scheduler._running_hosts == {"tarpit.example": 1}
        while scheduler.total:
            tarpit.release_all()
            await asyncio.sleep(0)
        await connector.drain_automatic()
        order = [str(document["providerPid"]) for _url, document in tarpit.calls]
        assert order[3:] == alice
        _assert_scheduler_idle(scheduler)

    asyncio.run(exercise())


def test_a_partys_callback_is_not_held_up_by_its_own_callback_waiting_for_a_full_host() -> None:
    async def exercise() -> None:
        tarpit = Tarpit()
        connector = _connector(tarpit, callback_concurrency=2, callback_concurrency_per_host=1)
        await _negotiation(connector, CAROL, "hold", automatic=True, tarpit=True)
        await _until(lambda: len(tarpit.waiting) == 1)
        blocked = await _negotiation(connector, ALICE, "a0", automatic=True, tarpit=True)
        free = await _negotiation(connector, ALICE, "a1", automatic=True)
        records = connector._state._negotiations
        scheduler = _scheduler(connector)
        await _until(lambda: records[free].state == "AGREED" and scheduler.pending(ALICE) == 1)
        assert [delivery.process[1] for delivery in scheduler._queues[ALICE]] == [blocked]
        tarpit.release_all()
        await _until(lambda: len(tarpit.waiting) == 1)
        tarpit.release_all()
        await connector.drain_automatic()
        assert records[blocked].state == "AGREED"
        _assert_scheduler_idle(scheduler)

    asyncio.run(exercise())


def test_a_live_callback_is_delivered_while_the_background_slots_are_full() -> None:
    """A party's own termination, waiting for a background slot, does not hold up its consumer's callback."""

    async def exercise() -> None:
        tarpit, clock = Tarpit(), Clock()
        connector = _connector(tarpit, clock, callback_concurrency=4)
        for index in range(2):
            await _negotiation(connector, BOB, f"e{index}", expires=EXPIRY, tarpit=True)
        clock.now = EXPIRY
        assert await connector.terminate_expired() == 2
        await _until(lambda: len(tarpit.waiting) == 2)
        scheduler = _scheduler(connector)
        assert scheduler._running_background == 2
        failing = _negotiation_request("f1", FAILING)
        failed = str((await connector.request_negotiation(failing, consumer=ALICE))["providerPid"])
        await _until(lambda: scheduler.pending(ALICE) == 0 and scheduler.pending(ALICE, background=True) == 1)
        # ALICE's termination waits for a background slot at the head of its queue.
        assert [(delivery.process[1], delivery.background) for delivery in scheduler._queues[ALICE]] == [(failed, True)]
        live = await _negotiation(connector, ALICE, "l1", automatic=True)
        records = connector._state._negotiations
        await _until(lambda: records[live].state == "AGREED")
        assert (len(tarpit.waiting), scheduler._running_background, records[failed].state) == (2, 2, "REQUESTED")
        tarpit.release_all()
        await connector.drain_automatic()
        assert records[failed].state == "TERMINATED"
        _assert_scheduler_idle(scheduler)

    asyncio.run(exercise())


def test_deliveries_of_one_process_keep_their_order_when_the_first_cannot_start() -> None:
    async def exercise() -> None:
        scheduler = CallbackScheduler(concurrency=2, per_host=1, per_party=4, total=8)
        started: list[str] = []
        gate = asyncio.Event()

        def delivery(name: str, party: str, process: str, host: str) -> Delivery:
            async def run() -> None:
                started.append(name)
                await gate.wait()

            async def exhausted(_deferred: DeferredDelivery) -> None:
                return None

            return Delivery(party=party, process=("transfer", process), host=host, run=run, exhausted=exhausted)

        scheduler.submit(delivery("hold", CAROL, "z", "h1"), admitted=False)
        for name, process, host in (("x1", "x", "h1"), ("x2", "x", "h2"), ("y1", "y", "h2")):
            scheduler.submit(delivery(name, ALICE, process, host), admitted=False)
        await _until(lambda: len(started) == 2)
        # x1 waits for its host, x2 waits behind x1, and y1 takes the free slot.
        assert started == ["hold", "y1"]
        assert [queued.process[1] for queued in scheduler._queues[ALICE]] == ["x", "x"]
        gate.set()
        await scheduler.drain()
        assert started == ["hold", "y1", "x1", "x2"]
        _assert_scheduler_idle(scheduler)

    asyncio.run(exercise())


def test_with_the_default_sender_a_tarpit_flood_does_not_delay_another_hosts_callback(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Default limits and the real poster: the scheduler keeps the poster's slots from blocking anyone.

    Asserted bound: the victim's callback is attempted while every tarpit attempt still waits within its
    first ``total_timeout``, that is, within one ``total_timeout`` of its request, with none of the tarpit
    deliveries having to finish first.
    """
    tarpit_attempts: list[str] = []
    victim_attempts: list[int] = []

    async def resolver(_target: object, _timeout: float) -> tuple[_ResolvedAddress, ...]:
        return (_ResolvedAddress(socket.AF_INET, ("203.0.113.1", 443)),)

    async def connector(
        target: object, _address: object, _timeout: float
    ) -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
        if getattr(target, "hostname", "") == "tarpit.example":
            tarpit_attempts.append("attempt")
            await asyncio.sleep(3600)
        victim_attempts.append(len(tarpit_attempts))
        raise WebhookTransportError("the victim's host is not listening")

    total_timeout = 3600.0
    monkeypatch.setattr(
        service_module,
        "PinnedHttpsJsonPoster",
        partial(PinnedHttpsJsonPoster, total_timeout=total_timeout, resolver=resolver, connector=connector),
    )

    async def exercise() -> None:
        service = ConnectorService(_catalog(), utc_clock=Clock())
        assert isinstance(service._sender, PinnedHttpsJsonPoster)
        per_host = service.limits["callback_concurrency_per_host"]
        attackers = (ALICE, BOB)
        for consumer in attackers:
            for index in range(service.limits["pending_callbacks_per_party"]):
                await service.request_negotiation(_negotiation_request(f"a{index}", TARPIT), consumer=consumer)
        scheduler = _scheduler(service)
        await _until(lambda: len(tarpit_attempts) == per_host)
        assert (len(scheduler._running), scheduler.total) == (per_host, 2 * 16)
        start = time.monotonic()
        victim = await service.request_negotiation(_negotiation_request("v1"), consumer=CAROL)
        async with asyncio.timeout(30):
            while not victim_attempts:
                await asyncio.sleep(0.001)
        assert time.monotonic() - start < total_timeout
        # No tarpit delivery ended or was added: the victim did not wait for any of them.
        assert victim_attempts[0] == per_host == len(tarpit_attempts)
        assert scheduler._running_hosts["tarpit.example"] == per_host
        await service.cancel_automatic()
        record = service._state._negotiations[str(victim["providerPid"])]
        assert record.delivery.out_of_sync
        _assert_scheduler_idle(scheduler)

    asyncio.run(exercise())


def test_the_termination_after_a_failed_callback_is_a_separate_background_delivery() -> None:
    async def exercise() -> None:
        tarpit = Tarpit()
        connector = _connector(tarpit, callback_concurrency=1, pending_callbacks_per_party=1)
        await _negotiation(connector, CAROL, "hold", automatic=True, tarpit=True)
        await _until(lambda: len(tarpit.waiting) == 1)
        failing = _negotiation_request("f1", FAILING)
        failed = str((await connector.request_negotiation(failing, consumer=ALICE))["providerPid"])
        await _negotiation(connector, BOB, "b1", automatic=True, tarpit=True)
        tarpit.release_one()
        # The agreement fails twice; its slot then goes to BOB, and the termination waits in ALICE's queue.
        await _until(lambda: len(tarpit.waiting) == 1)
        scheduler = _scheduler(connector)
        assert tarpit.types()[1:] == ["ContractAgreementMessage"] * 3
        record = connector._state._negotiations[failed]
        assert (record.state, record.delivery.out_of_sync) == ("REQUESTED", True)
        assert (scheduler.pending(ALICE), scheduler.pending(ALICE, background=True)) == (0, 1)
        assert scheduler.busy("negotiation", failed)
        # The termination took no live admission: ALICE may have another callback admitted.
        await _negotiation(connector, ALICE, "a2", automatic=True)
        tarpit.release_all()
        await connector.drain_automatic()
        assert tarpit.for_process(failed) == [
            "ContractAgreementMessage",
            "ContractAgreementMessage",
            "ContractNegotiationTerminationMessage",
        ]
        record = connector._state._negotiations[failed]
        assert (record.state, record.delivery.out_of_sync, record.terminal_at) == ("TERMINATED", False, NOW)
        _assert_scheduler_idle(scheduler)

    asyncio.run(exercise())


# Capacity errors of the callback sender.


def test_without_a_capacity_error_class_a_capacity_failure_is_a_consumer_failure(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """The *httk-serve* 2.1.5 branch: with no capacity error class, nothing is told apart by its name.

    The real ``deliver_with_retries`` is used. A failure named like a capacity error is the consumer's: the
    callback fails, the provider terminates the process with ``callback-failed``, and nothing is deferred.
    """
    monkeypatch.setattr(service_module, "_CAPACITY_ERROR", None)
    monkeypatch.setattr(service_module, "deliver_with_retries", webhook.deliver_with_retries)
    deferred: list[object] = []

    class SpyDeferredDelivery(DeferredDelivery):
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            deferred.append(args)
            super().__init__(*args, **kwargs)

    monkeypatch.setattr(service_module, "DeferredDelivery", SpyDeferredDelivery)
    calls: list[str] = []

    async def sender(_url: str, document: dict[str, JsonValue]) -> int:
        calls.append(str(document["@type"]))
        if "Termination" in str(document["@type"]):
            return 204
        raise CAPACITY_ERROR("no delivery slot became free in time")

    async def exercise() -> None:
        connector = _connector(sender)
        pid = await _negotiation(connector, ALICE, automatic=True)
        await connector.drain_automatic()
        # Later releases' deliver_with_retries passes their capacity error on at once; 2.1.5's retries it.
        attempts = 1 if CAPACITY_ERROR is not _StandInCapacityError else 2
        assert calls == ["ContractAgreementMessage"] * attempts + ["ContractNegotiationTerminationMessage"]
        record = connector._state._negotiations[pid]
        assert (record.state, record.pending_transition, record.delivery.out_of_sync) == ("TERMINATED", None, False)
        assert record.terminal_at == NOW
        _assert_scheduler_idle(_scheduler(connector))

    with caplog.at_level(logging.WARNING, logger=LOGGER):
        asyncio.run(exercise())
    assert deferred == []
    assert not any("no capacity" in record.getMessage() for record in caplog.records)


def test_a_capacity_error_queues_the_callback_again_behind_its_party() -> None:
    async def exercise() -> None:
        tarpit = Tarpit()
        connector = _connector(tarpit, callback_concurrency=1)
        hold = await _negotiation(connector, CAROL, "hold", automatic=True, tarpit=True)
        await _until(lambda: len(tarpit.waiting) == 1)
        first = await _negotiation(connector, ALICE, "a1", automatic=True)
        second = await _negotiation(connector, ALICE, "a2", automatic=True)
        tarpit.capacity_errors = 1
        tarpit.release_all()
        await connector.drain_automatic()
        order = [str(document["providerPid"]) for _url, document in tarpit.calls]
        assert order == [hold, first, second, first]
        for pid in (first, second):
            record = connector._state._negotiations[pid]
            assert (record.state, record.delivery) == ("AGREED", DeliveryStatus())
        assert _scheduler(connector).total == 0

    asyncio.run(exercise())


@pytest.mark.parametrize("kind", ["negotiation", "transfer"])
def test_a_callback_finding_no_capacity_is_given_up_in_sync_without_termination(
    kind: str, caplog: pytest.LogCaptureFixture
) -> None:
    async def exercise() -> str:
        tarpit = Tarpit()
        connector = _connector(tarpit)
        if kind == "negotiation":
            sent = len(tarpit.calls)
            tarpit.capacity_errors = 100
            pid = await _negotiation(connector, ALICE, automatic=True)
            expected = "ContractAgreementMessage"
        else:
            _negotiation_pid, agreement = await _finalized(connector, offer=OFFER4)
            sent = len(tarpit.calls)
            tarpit.capacity_errors = 100
            created = await connector.request_transfer(_transfer_request(agreement, "t1"), consumer=ALICE)
            pid = str(created["providerPid"])
            expected = "TransferStartMessage"
        await connector.drain_automatic()
        assert tarpit.types()[sent:] == [expected] * (1 + MAX_DEFERRALS)
        state = connector._state
        record: NegotiationRecord | TransferRecord = (
            state._negotiations[pid] if kind == "negotiation" else state._transfers[pid]
        )
        assert (record.state, record.pending_transition, record.delivery) == ("REQUESTED", None, DeliveryStatus())
        assert _scheduler(connector).total == 0
        assert state._data_credentials == {}
        if isinstance(record, TransferRecord):
            assert (record.data_credential_sha256, record.data_credential_reservation) == (None, None)
        return pid

    with caplog.at_level(logging.WARNING, logger=LOGGER):
        pid = asyncio.run(exercise())
    (warning,) = caplog.records
    assert warning.levelno == logging.WARNING
    assert warning.getMessage().startswith(
        "automatic DSP callback was not delivered: the callback sender had no capacity"
    )
    assert f"providerPid={pid!r}" in warning.getMessage()


def test_a_released_restart_restores_the_previous_data_credential() -> None:
    """A start never attempted for lack of capacity leaves the transfer's previous credential in force."""

    async def exercise() -> None:
        state = DspState()
        transfer = TransferRecord(
            provider_pid="t", consumer_pid="c", consumer=ALICE, callback_address=CALLBACK,
            agreement_id="a", format=CSV, state="STARTED",
        )  # fmt: skip
        await state.get_or_create_transfer_for_consumer(ALICE, "c", lambda: transfer)
        _record, token = await state.reserve_transfer(
            "t", expected_states=frozenset({"STARTED"}), transition="start", data_credential_sha256="1" * 64
        )
        assert await state.commit_transfer("t", token, state="STARTED")
        previous, token = await state.reserve_transfer(
            "t", expected_states=frozenset({"STARTED"}), transition="start", data_credential_sha256="2" * 64
        )
        assert state._data_credentials == {"2" * 64: "t"}
        assert await state.release_transfer("t", token, previous=previous)
        assert state._data_credentials == {"1" * 64: "t"}
        assert state._transfers["t"] == previous
        _assert_indexes_resolve(state)

    asyncio.run(exercise())


def test_an_expiry_termination_finding_no_capacity_keeps_its_process_for_a_later_run(
    caplog: pytest.LogCaptureFixture,
) -> None:
    async def exercise() -> None:
        tarpit, clock = Tarpit(), Clock()
        connector = _connector(tarpit, clock)
        pid = await _negotiation(connector, ALICE, expires=EXPIRY)
        clock.now = EXPIRY
        tarpit.capacity_errors = 100
        assert await connector.terminate_expired() == 1
        await connector.drain_automatic()
        assert tarpit.types() == ["ContractNegotiationTerminationMessage"] * (1 + MAX_DEFERRALS)
        record = connector._state._negotiations[pid]
        assert (record.state, record.pending_transition, record.delivery) == ("REQUESTED", None, DeliveryStatus())
        tarpit.capacity_errors = 0
        assert await connector.terminate_expired() == 1
        await connector.drain_automatic()
        record = connector._state._negotiations[pid]
        assert (record.state, record.delivery.out_of_sync) == ("TERMINATED", False)

    with caplog.at_level(logging.WARNING, logger=LOGGER):
        asyncio.run(exercise())
    assert [record.levelno for record in caplog.records] == [logging.WARNING]


# Shutdown and responses that are never sent.


def test_shutdown_cancels_queued_and_running_callbacks_and_settles_every_reservation() -> None:
    async def exercise() -> None:
        tarpit, clock = Tarpit(), Clock()
        connector = _connector(tarpit, clock, callback_concurrency=1)
        expired = await _negotiation(connector, BOB, "e1", expires=EXPIRY)
        running, *queued = [
            await _negotiation(connector, ALICE, f"a{index}", automatic=True, tarpit=True) for index in range(3)
        ]
        await _until(lambda: len(tarpit.waiting) == 1)
        clock.now = EXPIRY
        assert await connector.terminate_expired() == 1
        assert connector._state._negotiations[expired].pending_transition is not None
        await connector.cancel_automatic()
        records = connector._state._negotiations
        assert (records[running].state, records[running].pending_transition) == ("REQUESTED", None)
        assert records[running].delivery.out_of_sync
        assert records[running].delivery.last_error == "callback delivery was cancelled"
        for pid in queued:
            assert (records[pid].state, records[pid].pending_transition, records[pid].delivery) == (
                "REQUESTED",
                None,
                DeliveryStatus(),
            )
        assert (records[expired].state, records[expired].pending_transition) == ("TERMINATED", None)
        assert records[expired].delivery.out_of_sync
        assert records[expired].delivery.last_error == "callback delivery was cancelled"
        assert records[expired].terminal_at == EXPIRY
        scheduler = _scheduler(connector)
        assert (scheduler.total, scheduler.processes(), scheduler._queues, scheduler._running) == (
            0,
            frozenset(),
            {},
            {},
        )
        assert tarpit.types() == ["ContractAgreementMessage"]

    asyncio.run(exercise())


@pytest.mark.parametrize("failure", ["never-released", "handler-failed"])
def test_the_admission_of_a_callback_whose_response_is_not_sent_is_given_back(
    failure: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    tarpit = Tarpit()
    with App(tarpit, limits={"pending_callbacks_per_party": 1}) as app:
        if failure == "never-released":

            async def never(_batch: object) -> None:
                return None

            monkeypatch.setattr(app.connector, "release_automatic", never)
        else:

            def broken(_record: object) -> dict[str, JsonValue]:
                raise RuntimeError("serialization failed after the callback was admitted")

            monkeypatch.setattr(service_module, "serialize_negotiation", broken)
        _alice, as_alice = app.party()
        for consumer_pid in ("n1", "n2"):
            response = app.client.post(
                "/dsp/2025-1/negotiations/request", json=_negotiation_request(consumer_pid), headers=as_alice
            )
            assert response.status_code == (201 if failure == "never-released" else 500), response.text
            assert _scheduler(app.connector).total == 0
        app.call(app.connector.drain_automatic)
    assert tarpit.calls == []


# Retention and eviction.


def test_terminal_processes_are_evicted_after_the_terminal_retention() -> None:
    async def exercise() -> None:
        tarpit, clock = Tarpit(), Clock()
        connector = _connector(tarpit, clock, automatic=False, terminal_retention_seconds=100)
        terminated = await _negotiation(connector, ALICE, "n1")
        await connector.receive_negotiation_termination(
            terminated, _consumer_termination("negotiation", terminated, "n1"), consumer=ALICE
        )
        finalized, agreement = await _finalized(connector)
        completed = await _transfer(connector, agreement, "t1", start=True)
        await connector.receive_transfer_completion(completed, _completion(completed, "t1"), consumer=ALICE)
        abandoned = await _transfer(connector, agreement, "t2")
        await connector.receive_transfer_termination(
            abandoned, _consumer_termination("transfer", abandoned, "t2"), consumer=ALICE
        )
        running = await _transfer(connector, agreement, "t3", start=True)
        state = connector._state
        assert state._negotiations[terminated].terminal_at == NOW
        assert state._negotiations[finalized].terminal_at == NOW
        assert state._transfers[completed].terminal_at == NOW
        assert state._transfers[running].terminal_at is None
        clock.now = NOW + timedelta(seconds=99)
        assert await connector.evict_records() == 0
        clock.now = NOW + timedelta(seconds=100)
        assert await connector.evict_records() == 3
        assert set(state._negotiations) == {finalized}
        assert set(state._transfers) == {running}
        with pytest.raises(DspProtocolError) as missing:
            await connector.get_negotiation(terminated, consumer=ALICE)
        assert missing.value.as_document() == process_not_found("negotiation").as_document()
        with pytest.raises(DspProtocolError) as missing:
            await connector.get_transfer(completed, consumer=ALICE)
        assert missing.value.as_document() == process_not_found("transfer").as_document()
        _assert_indexes_resolve(state)

    asyncio.run(exercise())


def test_a_finalized_agreement_of_a_party_that_never_expires_is_evicted_after_its_retention() -> None:
    async def exercise() -> None:
        clock = Clock()
        connector = _connector(
            Tarpit(), clock, automatic=False, agreement_retention_seconds=1000, processes_per_party=2
        )
        finalized, agreement = await _finalized(connector)
        transfer = await _transfer(connector, agreement, "t1", start=True)
        clock.now = NOW + timedelta(seconds=1000)
        # The agreement is still used by a transfer that is not terminal.
        assert await connector.evict_records() == 0
        with pytest.raises(DspProtocolError) as refused:
            await _negotiation(connector, ALICE, "n2")
        _assert_refused(refused, "too-many-processes")
        await connector.receive_transfer_completion(transfer, _completion(transfer, "t1"), consumer=ALICE)
        assert await connector.evict_records() == 1
        assert finalized not in connector._state._negotiations
        assert await connector._state.agreement(ALICE, agreement) is None
        # The completed transfer stays for its own retention; its agreement is unknown now.
        assert connector._state._transfers[transfer].state == "COMPLETED"
        with pytest.raises(DspProtocolError) as unknown:
            await connector.request_transfer(_transfer_request(agreement, "t2"), consumer=ALICE)
        assert unknown.value.as_document() == process_not_found("transfer").as_document()
        # Eviction made room for a new process.
        await _negotiation(connector, ALICE, "n2")
        _assert_indexes_resolve(connector._state)

    asyncio.run(exercise())


def test_finalized_agreements_follow_the_party_expiry() -> None:
    async def exercise() -> None:
        clock = Clock()
        connector = _connector(Tarpit(), clock, automatic=False, agreement_retention_seconds=10)
        kept, _kept_agreement = await _finalized(connector, BOB, expires=EXPIRY + timedelta(days=30))
        finalized, agreement = await _finalized(connector, ALICE, expires=EXPIRY)
        used, used_agreement = await _finalized(connector, ALICE, "f2", expires=EXPIRY)
        transfer = await _transfer(connector, used_agreement, "t1", expires=EXPIRY, start=True)
        open_negotiation = await _negotiation(connector, ALICE, "n1", expires=EXPIRY)
        clock.now = EXPIRY - timedelta(seconds=1)
        # A finalized negotiation of an unexpired, expiring party is kept whatever its age.
        assert await connector.evict_records() == 0
        clock.now = EXPIRY
        # Once the party expired, its unused agreements go at once; open processes and used agreements stay.
        assert await connector.evict_records() == 1
        assert finalized not in connector._state._negotiations
        assert {used, open_negotiation, kept} <= set(connector._state._negotiations)
        assert transfer in connector._state._transfers
        assert await connector.terminate_expired() == 2
        await connector.drain_automatic()
        assert await connector.evict_records() == 1  # the used agreement, once its transfer is terminated
        assert used not in connector._state._negotiations
        assert {open_negotiation, kept} <= set(connector._state._negotiations)
        assert transfer in connector._state._transfers
        with pytest.raises(DspProtocolError) as unknown:
            await connector.request_transfer(_transfer_request(agreement, "t2"), consumer=ALICE)
        assert unknown.value.status_code == 404
        _assert_indexes_resolve(connector._state)

    asyncio.run(exercise())


def test_every_record_of_a_party_expired_beyond_its_grace_is_evicted_and_its_callbacks_abandoned() -> None:
    async def exercise() -> None:
        tarpit, clock = Tarpit(), Clock()
        connector = _connector(tarpit, clock, callback_concurrency=1, expired_party_grace_seconds=3600)
        finalized, agreement = await _finalized(connector, ALICE, expires=EXPIRY)
        transfer = await _transfer(connector, agreement, "t1", expires=EXPIRY, start=True)
        running = await _negotiation(connector, ALICE, "n1", expires=EXPIRY, tarpit=True)
        queued = await _negotiation(connector, ALICE, "n2", expires=EXPIRY, tarpit=True)
        bob = await _negotiation(connector, BOB, "b1")
        clock.now = EXPIRY
        assert await connector.terminate_expired() == 3
        # The transfer's termination is delivered at once, then one negotiation's waits at the tarpit.
        await _until(lambda: len(tarpit.waiting) == 1)
        scheduler = _scheduler(connector)
        assert scheduler.processes() == {("negotiation", running), ("negotiation", queued)}
        state = connector._state
        clock.now = EXPIRY + timedelta(seconds=3599)
        # Within the grace period only the unused agreement of the expired party goes; the
        # terminated transfer stays for its terminal retention, the open processes for their terminations.
        assert await connector.evict_records() == 1
        assert finalized not in state._negotiations
        assert {running, queued, bob} == set(state._negotiations)
        assert state._transfers[transfer].state == "TERMINATED"
        clock.now = EXPIRY + timedelta(seconds=3600)
        assert await connector.evict_records() == 3
        assert set(state._negotiations) == {bob}
        assert state._transfers == {}
        assert (state._agreements, state._transfers_by_consumer, state._data_credentials) == ({}, {}, {})
        assert state._records_by_party == {BOB: 1}
        assert (scheduler.total, scheduler.processes(), scheduler._queues, list(scheduler._ring)) == (
            0,
            frozenset(),
            {},
            [],
        )
        assert tarpit.types().count("ContractNegotiationTerminationMessage") == 1  # the queued one was abandoned
        _assert_indexes_resolve(state)
        await connector.drain_automatic()

    asyncio.run(exercise())


def _run_bounded(main: Callable[[], Coroutine[Any, Any, None]], seconds: float = 20) -> None:
    """Run ``main`` on a fresh event loop in a thread, failing if it does not finish in time (or raises)."""
    failures: list[BaseException] = []

    def target() -> None:
        try:
            asyncio.run(main())
        except BaseException as error:
            failures.append(error)

    thread = threading.Thread(target=target, daemon=True)
    thread.start()
    thread.join(seconds)
    assert not thread.is_alive(), "the event loop never finished: something spins without yielding"
    if failures:
        raise failures[0]


@pytest.mark.parametrize("settle", ["released", "discarded"])
def test_an_expired_partys_process_held_for_its_response_is_left_for_a_later_sweep(settle: str) -> None:
    """Eviction does not wait for a callback that is only held for an unsent response; a later run evicts it."""

    async def exercise() -> None:
        tarpit, clock = Tarpit(), Clock()
        connector = _connector(tarpit, clock, expired_party_grace_seconds=1)
        batch = connector.automatic_batch()
        created = await connector.request_negotiation(
            _negotiation_request("n1"), consumer=ALICE, consumer_expires_at=EXPIRY, _automatic_batch=batch
        )
        pid = str(created["providerPid"])
        scheduler = _scheduler(connector)
        clock.now = EXPIRY + timedelta(seconds=1)
        assert await connector.evict_records() == 0
        assert pid in connector._state._negotiations
        assert scheduler.busy("negotiation", pid)
        if settle == "released":
            await connector.release_automatic(batch)
            await connector.drain_automatic()
            assert tarpit.for_process(pid) == ["ContractAgreementMessage"]
        else:
            connector._discard_automatic(batch)
            assert tarpit.calls == []
        assert await connector.evict_records() == 1
        assert connector._state._records_by_party == {}
        _assert_indexes_resolve(connector._state)
        _assert_scheduler_idle(scheduler)

    _run_bounded(exercise)


def test_a_terminal_process_with_a_queued_callback_is_kept_until_the_callback_settles() -> None:
    async def exercise() -> None:
        tarpit, clock = Tarpit(), Clock()
        connector = _connector(tarpit, clock, callback_concurrency=1, terminal_retention_seconds=1)
        await _negotiation(connector, CAROL, "hold", automatic=True, tarpit=True)
        await _until(lambda: len(tarpit.waiting) == 1)
        pid = await _negotiation(connector, ALICE, "n1", automatic=True)
        await connector.receive_negotiation_termination(
            pid, _consumer_termination("negotiation", pid, "n1"), consumer=ALICE
        )
        clock.now = NOW + timedelta(seconds=10)
        assert await connector.evict_records() == 0
        assert pid in connector._state._negotiations
        tarpit.release_all()
        await connector.drain_automatic()
        assert await connector.evict_records() == 1
        assert pid not in connector._state._negotiations

    asyncio.run(exercise())


class FailingClock(Clock):
    """Connector clock that returns no datetime while ``failing``."""

    def __init__(self) -> None:
        super().__init__()
        self.failing = False

    def __call__(self) -> datetime:
        return "not a datetime" if self.failing else self.now  # type: ignore[return-value]


def test_a_clock_failing_while_a_process_settles_never_leaves_its_reservation_pending(
    caplog: pytest.LogCaptureFixture,
) -> None:
    async def exercise() -> None:
        tarpit, clock = Tarpit(), FailingClock()
        connector = _connector(tarpit, clock, automatic=False, terminal_retention_seconds=1)
        by_provider = await _negotiation(connector, ALICE, "n1")
        by_consumer = await _negotiation(connector, ALICE, "n2")
        clock.failing = True
        await connector.terminate_negotiation(by_provider)
        await connector.receive_negotiation_termination(
            by_consumer, _consumer_termination("negotiation", by_consumer, "n2"), consumer=ALICE
        )
        records = connector._state._negotiations
        for pid in (by_provider, by_consumer):
            assert (records[pid].state, records[pid].pending_transition, records[pid].terminal_at) == (
                "TERMINATED",
                None,
                None,
            )
        clock.failing = False
        # The first eviction run gives the processes its time as their terminal time; they are retained from then.
        clock.now = NOW + timedelta(days=400)
        assert await connector.evict_records() == 0
        assert all(records[pid].terminal_at == clock.now for pid in (by_provider, by_consumer))
        clock.now += timedelta(seconds=1)
        assert await connector.evict_records() == 2
        assert connector._state._records_by_party == {}

    with caplog.at_level(logging.ERROR, logger=LOGGER):
        asyncio.run(exercise())
    assert [record.getMessage() for record in caplog.records] == [
        "utc_clock failed while a DSP negotiation process became terminal; its terminal time is left unset"
    ] * 2


def test_a_repeated_request_for_an_evicted_transfer_is_a_new_transfer() -> None:
    async def exercise() -> None:
        tarpit, clock = Tarpit(), Clock()
        connector = _connector(tarpit, clock, terminal_retention_seconds=10)
        _pid, agreement = await _finalized(connector)
        evicted = await _transfer(connector, agreement, "t1", start=True)
        await connector.receive_transfer_completion(evicted, _completion(evicted, "t1"), consumer=ALICE)
        clock.now = NOW + timedelta(seconds=10)
        assert await connector.evict_records() == 1
        created = await connector.request_transfer(_transfer_request(agreement, "t1"), consumer=ALICE)
        await connector.drain_automatic()
        transfer = str(created["providerPid"])
        assert transfer != evicted
        assert (connector._state._transfers[transfer].state, tarpit.for_process(transfer)) == (
            "STARTED",
            ["TransferStartMessage"],
        )

    asyncio.run(exercise())


def test_an_evicted_process_answers_the_uniform_404_over_http() -> None:
    clock = Clock()
    with App(Tarpit(), clock, limits={"terminal_retention_seconds": 1}) as app:
        app.connector.automatic_progression = False
        _alice, as_alice = app.party()
        client = app.client
        created = client.post("/dsp/2025-1/negotiations/request", json=_negotiation_request("n1"), headers=as_alice)
        assert created.status_code == 201, created.text
        pid = created.json()["providerPid"]
        terminated = client.post(
            f"/dsp/2025-1/negotiations/{pid}/termination",
            json=_consumer_termination("negotiation", pid, "n1"),
            headers=as_alice,
        )
        assert terminated.status_code == 200, terminated.text
        assert client.get(f"/dsp/2025-1/negotiations/{pid}", headers=as_alice).json()["state"] == "TERMINATED"
        clock.now = NOW + timedelta(seconds=1)
        assert app.call(app.connector.evict_records) == 1
        response = client.get(f"/dsp/2025-1/negotiations/{pid}", headers=as_alice)
        assert (response.status_code, response.json()) == (404, process_not_found("negotiation").as_document())


@pytest.mark.parametrize("transition", ["suspension", "completion", "termination"])
def test_a_data_credential_is_refused_while_a_provider_transition_is_being_delivered(transition: str) -> None:
    async def exercise() -> None:
        tarpit = Tarpit()
        connector = _connector(tarpit, automatic=False)
        negotiation, agreement = await _finalized(connector, offer=OFFER4)
        transfer = await _transfer(connector, agreement, "t1", start=True)
        (start,) = [document for _url, document in tarpit.calls if document["@type"] == "TransferStartMessage"]
        address = start["dataAddress"]
        assert isinstance(address, dict)
        properties = address["endpointProperties"]
        assert isinstance(properties, list)
        credential = next(
            str(item["value"]) for item in properties if isinstance(item, dict) and item["name"] == "authorization"
        )
        target = connector._state._negotiations[negotiation].agreement
        assert target is not None
        assert await connector.authorize_data_access(credential, target.target) is not None
        gate = asyncio.Event()

        async def held(_url: str, _document: dict[str, JsonValue]) -> int:
            await gate.wait()
            return 204

        connector._sender = held
        send = {
            "suspension": connector.suspend_transfer,
            "completion": connector.complete_transfer,
            "termination": connector.terminate_transfer,
        }[transition]
        task = asyncio.create_task(send(transfer))
        await _until(lambda: connector._state._transfers[transfer].pending_transition is not None)
        assert connector._state._transfers[transfer].state == "STARTED"
        assert await connector.authorize_data_access(credential, target.target) is None
        gate.set()
        await task
        assert await connector.authorize_data_access(credential, target.target) is None

    asyncio.run(exercise())


def test_the_last_application_to_stop_closes_and_replaces_the_default_poster(monkeypatch: pytest.MonkeyPatch) -> None:
    """Several applications may serve one provider; only the last to stop closes the connector's own poster."""
    closed: list[object] = []
    monkeypatch.setattr(PinnedHttpsJsonPoster, "close", lambda self: closed.append(self), raising=False)
    provider = create_app(BASE).state.prototype_provider
    connector = provider.connector
    first = connector._sender
    assert isinstance(first, PinnedHttpsJsonPoster) and connector._default_sender is first
    with TestClient(create_dsp_app(provider)):
        with TestClient(create_dsp_app(provider)):
            pass
        assert (closed, connector._sender) == ([], first)
    assert closed == [first]
    replacement = connector._sender
    assert isinstance(replacement, PinnedHttpsJsonPoster) and replacement is not first
    assert connector._default_sender is replacement
    # A restarted application keeps the replacement until it stops in turn.
    with TestClient(create_dsp_app(provider)):
        assert connector._sender is replacement
    assert closed == [first, replacement]


def test_a_caller_supplied_sender_is_never_closed_or_replaced() -> None:
    tarpit = Tarpit()
    with App(tarpit) as app:
        connector = app.connector
    assert (connector._sender, connector._default_sender) == (tarpit, None)


def test_a_data_credential_of_an_evicted_transfer_answers_the_uniform_401() -> None:
    with Harness() as harness:
        token = harness.token()
        transfer = _negotiated_transfer(harness, token)
        credential = _credential(harness, "p1")
        assert _pull(harness, credential).status_code == 200
        portal = harness.client.portal
        assert portal is not None
        state = harness.provider.connector._state
        record = portal.call(state.transfer, transfer)
        assert portal.call(state.evict, record)
        assert state._data_credentials == {}
        assert _denied(_pull(harness, credential))


def test_every_index_resolves_after_any_sequence_of_evictions() -> None:
    async def exercise(seed: int) -> None:
        state = DspState()
        policy = freeze_json({"@id": "offer", "@type": "Offer", "target": "dataset"})
        assert isinstance(policy, Mapping)
        records: list[NegotiationRecord | TransferRecord] = []
        for index in range(12):
            consumer = (ALICE, BOB, CAROL)[index % 3]
            negotiation = NegotiationRecord(
                provider_pid=f"n{index}",
                consumer_pid=f"c{index}",
                consumer=consumer,
                callback_address=CALLBACK,
                state="REQUESTED",
                policy=policy,
            )
            await state.create_negotiation(negotiation)
            if index % 2:
                _record, token = await state.reserve_negotiation(
                    negotiation.provider_pid, expected_states=frozenset({"REQUESTED"}), transition="agreement"
                )
                agreement = AgreementRecord(
                    f"a{index}", policy, "dataset", "provider", consumer, "2026-12-10T00:00:00Z"
                )
                assert await state.commit_negotiation(
                    negotiation.provider_pid, token, state="AGREED", agreement=agreement
                )
            records.append(negotiation)
            transfer = TransferRecord(
                provider_pid=f"t{index}",
                consumer_pid=f"c{index}",
                consumer=consumer,
                callback_address=CALLBACK,
                agreement_id=f"a{index}",
                format="f",
                state="STARTED",
            )
            stored, created = await state.get_or_create_transfer_for_consumer(
                consumer, transfer.consumer_pid, lambda t=transfer: t
            )
            assert created
            if index % 3 != 2:
                _record, token = await state.reserve_transfer(
                    stored.provider_pid,
                    expected_states=frozenset({"STARTED"}),
                    transition="start",
                    data_credential_sha256=f"{index:064x}",
                )
                if index % 3 == 0:
                    assert await state.commit_transfer(stored.provider_pid, token, state="STARTED")
                    _record, _token = await state.reserve_transfer(
                        stored.provider_pid,
                        expected_states=frozenset({"STARTED"}),
                        transition="start",
                        data_credential_sha256=f"{index + 100:064x}",
                    )
            records.append(transfer)
        _assert_indexes_resolve(state)
        # One credential per started transfer: a new start replaces the previous one.
        assert len(state._data_credentials) == 8
        random.Random(seed).shuffle(records)
        for record in records:
            assert await state.evict(record)
            assert not await state.evict(replace(record))
            _assert_indexes_resolve(state)
        assert (state._negotiations, state._transfers) == ({}, {})
        assert (state._agreements, state._transfers_by_consumer, state._data_credentials) == ({}, {}, {})
        assert state._records_by_party == {}

    for seed in range(5):
        asyncio.run(exercise(seed))


class RandomSender:
    """Callback sender with random outcomes: capacity errors, transport failures, refusals, waits and acknowledgements."""

    def __init__(self, rng: random.Random) -> None:
        self.rng = rng
        self.waiting: list[asyncio.Event] = []
        self.settling = False

    async def __call__(self, _url: str, _document: dict[str, JsonValue]) -> int:
        draw = self.rng.random()
        if draw < 0.15:
            raise CAPACITY_ERROR("no delivery slot became free in time")
        if draw < 0.30:
            raise WebhookTransportError("the consumer could not be reached")
        if draw < 0.45:
            return 500
        if draw < 0.80 and not self.settling:
            event = asyncio.Event()
            self.waiting.append(event)
            await event.wait()
        return 204

    def release_some(self) -> None:
        self.rng.shuffle(self.waiting)
        count = self.rng.randint(0, len(self.waiting))
        for event in self.waiting[:count]:
            event.set()
        del self.waiting[:count]

    def release_all(self) -> None:
        for event in self.waiting:
            event.set()
        self.waiting.clear()


def test_scheduler_and_state_accounting_returns_to_zero_after_any_sequence_of_operations() -> None:
    """Random requests, replays, terminations, deliveries, expiries and evictions leave nothing behind once settled."""
    dave = "party-dave"

    async def exercise(seed: int) -> None:
        rng = random.Random(seed)
        sender, clock = RandomSender(rng), Clock()
        connector = _connector(
            sender,
            clock,
            callback_concurrency=rng.randint(1, 4),
            callback_concurrency_per_host=rng.randint(1, 2),
            pending_callbacks_per_party=rng.randint(1, 5),
            pending_callbacks=rng.randint(2, 8),
            processes_per_party=50,
            processes=120,
            terminal_retention_seconds=1,
            expired_party_grace_seconds=2,
        )
        parties = [ALICE, BOB, CAROL, dave]
        expiries = {consumer: None if index % 2 == 0 else EXPIRY for index, consumer in enumerate(parties)}
        processes: dict[str, list[tuple[str, str, str]]] = {consumer: [] for consumer in parties}
        agreements: dict[tuple[str, str], str] = {}
        state = connector._state
        for step in range(rng.randint(30, 120)):
            operation = rng.choice(
                ["negotiation", "tarpit", "verify", "transfer", "replay", "terminate", "release", "release_all"]
                + ["evict", "expire", "terminate_expired", "tick"]
            )
            consumer = rng.choice(parties)
            try:
                if operation in ("negotiation", "tarpit"):
                    message = _negotiation_request(f"n{step}", TARPIT if operation == "tarpit" else CALLBACK)
                    created = await connector.request_negotiation(
                        message, consumer=consumer, consumer_expires_at=expiries[consumer]
                    )
                    processes[consumer].append(("negotiation", str(created["providerPid"]), f"n{step}"))
                elif operation == "verify":
                    for kind, pid, consumer_pid in processes[consumer]:
                        record = state._negotiations.get(pid)
                        if kind == "negotiation" and record is not None and record.state == "AGREED":
                            verification = _message(
                                "ContractAgreementVerificationMessage", providerPid=pid, consumerPid=consumer_pid
                            )
                            await connector.verify_agreement(pid, verification, consumer=consumer)
                            break
                elif operation == "transfer":
                    for record in list(state._negotiations.values()):
                        if record.consumer == consumer and record.state == "FINALIZED" and record.agreement is not None:
                            created = await connector.request_transfer(
                                _transfer_request(record.agreement.id, f"t{step}"),
                                consumer=consumer,
                                consumer_expires_at=expiries[consumer],
                            )
                            processes[consumer].append(("transfer", str(created["providerPid"]), f"t{step}"))
                            agreements[(consumer, f"t{step}")] = record.agreement.id
                            break
                elif operation == "replay":
                    for kind, _pid, consumer_pid in processes[consumer]:
                        if kind == "transfer":
                            replay = _transfer_request(agreements[(consumer, consumer_pid)], consumer_pid)
                            await connector.request_transfer(replay, consumer=consumer)
                            break
                elif operation == "terminate" and processes[consumer]:
                    kind, pid, consumer_pid = rng.choice(processes[consumer])
                    if kind == "negotiation":
                        await connector.receive_negotiation_termination(
                            pid, _consumer_termination(kind, pid, consumer_pid), consumer=consumer
                        )
                    else:
                        await connector.receive_transfer_termination(
                            pid, _consumer_termination(kind, pid, consumer_pid), consumer=consumer
                        )
                elif operation == "release":
                    sender.release_some()
                elif operation == "release_all":
                    sender.release_all()
                elif operation == "evict":
                    await connector.evict_records()
                elif operation == "expire":
                    clock.now = EXPIRY + timedelta(seconds=rng.choice([0, 1, 2, 3]))
                elif operation == "terminate_expired":
                    await connector.terminate_expired()
                else:
                    for _round in range(rng.randint(1, 5)):
                        await asyncio.sleep(0)
            except DspProtocolError as error:
                assert error.status_code in (400, 404, 429), (seed, step, error)
            await asyncio.sleep(0)
        sender.settling = True
        sender.release_all()
        await connector.drain_automatic()
        scheduler = _scheduler(connector)
        _assert_scheduler_idle(scheduler)
        pending = [
            pid
            for pid, record in (*state._negotiations.items(), *state._transfers.items())
            if record.pending_transition is not None
        ]
        assert pending == [], seed
        _assert_indexes_resolve(state)

    for seed in range(50):
        asyncio.run(exercise(seed))
