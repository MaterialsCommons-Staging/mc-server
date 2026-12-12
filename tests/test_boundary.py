"""The untrusted-input boundary: limits, body size, JSON shape, identifiers, party, callbacks and routing guards.

The boundary is mc-server's own request guard together with *httk-serve*'s
(2.1.6 or later) OpenAPI adapter limits, composition and callback policy.
"""

import asyncio
import json
import logging
from collections.abc import Sequence
from dataclasses import replace
from types import MappingProxyType
from typing import Any

import pytest
from httk.serve.http.webhook import (
    WebhookTransportError,
    callback_host,
    check_callback_url,
    is_public_unicast_address,
)
from httk.serve.jsondata import JsonValue
from httk.store import Backend, SqlStore
from prototype_app import TIER1, catalogue_records, create_prototype_app
from starlette.responses import PlainTextResponse, Response
from starlette.testclient import TestClient
from starlette.types import Message, Scope
from test_tier2_sessions import (
    CALLBACK,
    CSV,
    OFFER,
    Harness,
    _bearer,
    _message,
    _Misbehaving,
    _validated_error,
)

from mc_server.anonymous_session import (
    AnonymousSessions,
    SessionIdentity,
    create_anonymous_session_app,
    create_anonymous_session_discovery_app,
)
from mc_server.boundary import RequestBoundary
from mc_server.dsp.errors import DspProtocolError
from mc_server.limits import DEFAULT_LIMITS, resolve_limits
from mc_server.publications import MCDSP_PUBLICATION_DECLARATION
from mc_server.tier0 import create_tier0_app, create_tier0_discovery_app
from mc_server.tier1 import boundary_error_response as tier1_boundary_error_response
from mc_server.tier1 import create_tier1_app, create_tier1_discovery_app
from mc_server.tier2 import create_tier2_app, create_tier2_discovery_app
from mc_server.tier2.api import _dsp_app
from mc_server.tier2.connector import service as service_module
from mc_server.tier2.connector.service import ConnectorService
from mc_server.well_known import create_well_known_app

BASE = "https://provider.example"
CATALOGUE = "/dsp/2025-1/catalog/request"
TIER1_CATALOGUE = "/mc-tier1/2025-1/catalog/request"
NEGOTIATIONS = "/dsp/2025-1/negotiations/request"
TRANSFERS = "/dsp/2025-1/transfers/request"


# --- limits -----------------------------------------------------------------------------------------


def test_limits_resolve_onto_read_only_defaults() -> None:
    assert dict(DEFAULT_LIMITS) == {
        "request_body_bytes": 1024 * 1024,
        "json_depth": 64,
        "identifier_length": 1024,
        "url_length": 2048,
        "processes_per_party": 1000,
        "processes": 100_000,
        "pending_callbacks_per_party": 16,
        "pending_callbacks": 1024,
        "callback_concurrency": 32,
        "callback_concurrency_per_host": 4,
        "terminal_retention_seconds": 604_800,
        "agreement_retention_seconds": 2_592_000,
        "expired_party_grace_seconds": 3600,
    }
    resolved = resolve_limits(None)
    assert isinstance(resolved, MappingProxyType) and dict(resolved) == dict(DEFAULT_LIMITS)
    partial = resolve_limits({"json_depth": 8, "url_length": 100})
    assert isinstance(partial, MappingProxyType)
    assert dict(partial) == {**DEFAULT_LIMITS, "json_depth": 8, "url_length": 100}
    assert resolve_limits(partial) == partial
    with pytest.raises(TypeError):
        partial["json_depth"] = 9  # type: ignore[index]
    with pytest.raises(TypeError):
        DEFAULT_LIMITS["json_depth"] = 9  # type: ignore[index]


@pytest.mark.parametrize(
    ("limits", "error"),
    [
        ({"request_body_byte": 10}, ValueError),
        ({"": 10}, ValueError),
        ({"json_depth": True}, TypeError),
        ({"json_depth": 8.0}, TypeError),
        ({"json_depth": "8"}, TypeError),
        ({"json_depth": None}, TypeError),
        ({"json_depth": 0}, ValueError),
        ({"identifier_length": -1}, ValueError),
        ([("json_depth", 8)], TypeError),
        ("json_depth", TypeError),
    ],
)
def test_limits_reject_unknown_keys_and_non_positive_or_non_int_values(limits: object, error: type) -> None:
    with pytest.raises(error):
        resolve_limits(limits)  # type: ignore[arg-type]
    with pytest.raises(error):
        create_prototype_app(BASE, limits=limits)  # type: ignore[arg-type]


def test_limits_reach_the_provider_and_every_body_reading_application(monkeypatch: pytest.MonkeyPatch) -> None:
    posters: list[dict[str, object]] = []

    class Poster:
        def __init__(self, **options: object) -> None:
            posters.append(options)

    monkeypatch.setattr(service_module, "PinnedHttpsJsonPoster", Poster)
    app = create_prototype_app(BASE, limits={"callback_concurrency": 7, "identifier_length": 9})
    provider = app.state.provider
    assert dict(provider.limits) == {**DEFAULT_LIMITS, "callback_concurrency": 7, "identifier_length": 9}
    assert provider.connector.limits == provider.limits
    assert posters == [{"max_concurrency": 7, "max_concurrency_per_host": 4, "allow_private_addresses": False}]
    # Each application that reads request bodies bounds them itself, in its own error format.
    small = {"request_body_bytes": 77}
    bounded = {
        "tier1": (create_tier1_app(app.state.store, limits=small), 77, tier1_boundary_error_response),
        # The DSP endpoints of create_tier2_app; its data plane reads no body.
        "dsp": (_dsp_app(provider, debug=False), DEFAULT_LIMITS["request_body_bytes"], tier1_boundary_error_response),
        "session": (create_anonymous_session_app(AnonymousSessions(), limits=small), 77, None),
    }
    for name, (application, limit, error_response) in bounded.items():
        [boundary] = [middleware for middleware in application.user_middleware if middleware.cls is RequestBoundary]
        assert boundary.kwargs["request_body_bytes"] == limit, name
        if error_response is not None:
            assert boundary.kwargs["error_response"] is error_response, name
    # The composition itself installs none: no application reads a body it does not route.
    assert not [middleware for middleware in app.user_middleware if middleware.cls is RequestBoundary]
    create_prototype_app(BASE, allow_private_callback_addresses=True)
    assert posters[-1] == {"max_concurrency": 32, "max_concurrency_per_host": 4, "allow_private_addresses": True}
    # A caller-supplied sender is used as given.
    posters.clear()

    async def sender(_url: str, _document: dict[str, JsonValue]) -> int:
        return 204

    create_prototype_app(BASE, callback_sender=sender)
    assert posters == []


def test_operator_settings_that_reach_headers_are_visible_ascii() -> None:
    config = create_prototype_app(BASE).state.provider.config
    for mount in ("/dsp\u00e9", "/dsp x", "/d\tsp", "/dsp\x7f"):
        with pytest.raises(ValueError, match="dsp_mount"):
            replace(config, dsp_mount=mount)
    for origin in ("https://provid\u00e9r.example", "https://provider.example\u2028"):
        with pytest.raises(ValueError, match="public_base_url"):
            replace(config, public_base_url=origin)
    with pytest.raises(ValueError):
        create_prototype_app("https://provid\u00e9r.example")
    assert replace(config, public_base_url="https://xn--provider-9za.example")
    # The settings come from the store: an access service whose endpoint gives such a mount is refused.
    store = SqlStore(Backend.sqlite(), entry_families=(MCDSP_PUBLICATION_DECLARATION,))
    for record in catalogue_records(BASE, "c", "/dsp\u00e9", TIER1):
        store.save(record)
    with pytest.raises(ValueError, match="dsp_mount"):
        create_tier1_app(store)


# --- raw ASGI driver ----------------------------------------------------------------------------------


def _scope(method: str, path: str, headers: Sequence[tuple[str, str]] = (), root_path: str = "") -> Scope:
    return {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": method,
        "scheme": "https",
        "path": path,
        "raw_path": path.encode("utf-8", "surrogateescape"),
        "root_path": root_path,
        "query_string": b"",
        "headers": [(name.lower().encode("latin-1"), value.encode("latin-1")) for name, value in headers],
        "client": ("127.0.0.1", 50000),
        "server": ("provider.example", 443),
        "state": {},
    }


def _drive(app: Any, scope: Scope, chunks: Sequence[bytes] = (b"",), *, readable: bool = True) -> list[Message]:
    """Call an ASGI application once with a body sent in ``chunks``, returning every message it sent.

    With ``readable`` false, any attempt to read the body fails the test.
    """
    pending: list[Message] = [
        {"type": "http.request", "body": chunk, "more_body": index < len(chunks) - 1}
        for index, chunk in enumerate(chunks)
    ]
    sent: list[Message] = []

    async def receive() -> Message:
        assert readable, "the body must not be read"
        return pending.pop(0) if pending else {"type": "http.disconnect"}

    async def send(message: Message) -> None:
        sent.append(message)

    asyncio.run(app(scope, receive, send))
    return sent


def _response(sent: list[Message]) -> tuple[int, dict[str, str], bytes]:
    """Return the one response the messages hold: status, headers and body."""
    starts = [message for message in sent if message["type"] == "http.response.start"]
    assert len(starts) == 1, sent
    headers = {name.decode("latin-1"): value.decode("latin-1") for name, value in starts[0].get("headers", [])}
    body = b"".join(message.get("body", b"") for message in sent if message["type"] == "http.response.body")
    return starts[0]["status"], headers, body


def _dsp_error(status: int, headers: dict[str, str], body: bytes) -> dict[str, Any]:
    assert headers["content-type"] == "application/json"
    document = json.loads(body)
    _validated_error(_Wrapped(status, headers, body))
    return document


class _Wrapped:
    """Present a raw response to ``_validated_error``."""

    def __init__(self, status: int, headers: dict[str, str], body: bytes) -> None:
        self.status_code, self.headers, self.content = status, headers, body

    def json(self) -> Any:
        return json.loads(self.content)


def _token(app: Any) -> str:
    return app.state.sessions.issue()


# --- request body size --------------------------------------------------------------------------------


_JSON = ("Content-Type", "application/json")


def test_a_declared_length_over_the_limit_answers_413_before_anything_is_read() -> None:
    app = create_prototype_app(BASE, limits={"request_body_bytes": 100})
    token = _token(app)
    over = [_JSON, ("Content-Length", "101")]
    cases: list[tuple[str, list[tuple[str, str]], str | None]] = [
        (CATALOGUE, over, "CatalogError"),
        (TIER1_CATALOGUE, over, "CatalogError"),
        (NEGOTIATIONS, [*over, ("Authorization", f"Bearer {token}")], "ContractNegotiationError"),
        (TRANSFERS, over, "TransferError"),  # before authentication: nothing about processes is revealed
    ]
    for path, headers, type_name in cases:
        status, response_headers, body = _response(_drive(app, _scope("POST", path, headers), readable=False))
        assert status == 413, path
        document = _dsp_error(status, response_headers, body)
        assert document["@type"] == type_name
        assert document["code"] == "invalid-message"
        assert document["reason"] == ["request body exceeds the size limit"]
        if type_name != "CatalogError":
            assert (document["providerPid"], document["consumerPid"]) == ("", "")
            assert response_headers["cache-control"] == "no-store"
    # Where no application reads a body, the request is refused without reading it.
    for path in (
        "/dsp/data/dataset4.csv",
        "/files/dataset1.csv",
        "/.well-known/mc-dcat-ap-version",
        "/.well-known/mc-tier1-version",
        "/x",
    ):
        status, _headers, _body = _response(_drive(app, _scope("POST", path, over), readable=False))
        assert status in (404, 405), path
    # The session endpoint answers in its own error style.
    for headers, status, error in (
        (over, 413, "content_too_large"),
        ([_JSON, ("Content-Length", "1x")], 400, "invalid_request"),
    ):
        answer = _response(_drive(app, _scope("POST", "/mc-anonymous-session/", headers), readable=False))
        assert answer[0] == status
        assert answer[1]["content-type"] == "application/json"
        assert answer[1]["cache-control"] == "no-store"
        assert json.loads(answer[2]) == {"error": error}
    # A streamed body is counted only as it is read; the session endpoint ignores its body.
    streamed = _drive(
        app, _scope("POST", "/mc-anonymous-session/", [("Transfer-Encoding", "chunked")]), [b"x" * 60, b"x" * 60]
    )
    assert _response(streamed)[0] == 200
    # At the limit the request goes through.
    body = json.dumps(_message("CatalogRequestMessage")).encode()
    assert len(body) <= 100
    status, _headers, _body = _response(
        _drive(app, _scope("POST", CATALOGUE, [_JSON, ("Content-Length", str(len(body)))]), [body])
    )
    assert status == 200


@pytest.mark.parametrize(
    "value", ["", " 10", "10 ", "+10", "-1", "1e3", "0x10", "1,0", "\u0661\u0660", "1" * 21, "10\t"]
)
def test_a_malformed_content_length_answers_400(value: str) -> None:
    app = create_prototype_app(BASE)
    for path, type_name in ((CATALOGUE, "CatalogError"), (NEGOTIATIONS, "ContractNegotiationError"), ("/x", None)):
        headers = [_JSON, ("Content-Length", value)] if value.isascii() else [_JSON]
        scope = _scope("POST", path, headers)
        if not value.isascii():
            scope["headers"].append((b"content-length", value.encode("utf-8")))
        status, response_headers, body = _response(_drive(app, scope))
        if type_name is None:
            # No application serves the path, so none looks at the request.
            assert (status, body) == (404, b"Not Found"), (value, path)
        else:
            assert status == 400, (value, path)
            document = _dsp_error(status, response_headers, body)
            assert document["@type"] == type_name
            assert document["reason"] == ["Content-Length must be a decimal byte count"]


def test_two_content_length_fields_answer_400() -> None:
    app = create_prototype_app(BASE)
    status, _headers, _body = _response(
        _drive(app, _scope("POST", CATALOGUE, [_JSON, ("Content-Length", "2"), ("Content-Length", "2")]), [b"{}"])
    )
    assert status == 400


@pytest.mark.parametrize(
    ("path", "type_name", "authorized"),
    [
        (CATALOGUE, "CatalogError", False),
        (TIER1_CATALOGUE, "CatalogError", False),
        (NEGOTIATIONS, "ContractNegotiationError", True),
        (TRANSFERS, "TransferError", True),
    ],
)
def test_a_streamed_body_over_the_limit_answers_the_boundarys_413_not_the_inner_500(
    path: str, type_name: str, authorized: bool
) -> None:
    """The Tier 1 and Tier 2 applications install an ``Exception`` handler; its 500 never reaches the client."""
    app = create_prototype_app(BASE, limits={"request_body_bytes": 1000})
    headers = [_JSON, ("Transfer-Encoding", "chunked")]
    if authorized:
        headers.append(("Authorization", f"Bearer {_token(app)}"))
    sent = _drive(app, _scope("POST", path, headers), [b'{"a": "' + b"x" * 400, b"x" * 400, b"x" * 400, b'"}'])
    status, response_headers, body = _response(sent)
    assert status == 413
    document = _dsp_error(status, response_headers, body)
    assert (document["@type"], document["code"]) == (type_name, "invalid-message")
    assert document["reason"] == ["request body exceeds the size limit"]
    # Within the limit, the same chunked transport is served normally.
    small = json.dumps(_message("CatalogRequestMessage")).encode()
    status, _headers, _body = _response(_drive(app, _scope("POST", CATALOGUE, headers[:2]), [small[:10], small[10:]]))
    assert status == 200


def test_the_boundary_drops_what_the_application_sends_after_the_limit() -> None:
    async def swallowing(scope: Scope, receive: Any, send: Any) -> None:
        try:
            while (await receive()).get("more_body"):
                pass
        except Exception:
            await send({"type": "http.response.start", "status": 500, "headers": []})
            await send({"type": "http.response.body", "body": b"inner failure"})
            return
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b"ok"})

    boundary = RequestBoundary(swallowing, request_body_bytes=10)
    assert _response(_drive(boundary, _scope("POST", "/x"), [b"12345", b"67890"]))[0] == 200
    assert _response(_drive(boundary, _scope("POST", "/x"), [b"12345", b"678901"])) == (
        413,
        {"content-type": "text/plain; charset=utf-8", "content-length": "17"},
        b"Content Too Large",
    )

    async def started(scope: Scope, receive: Any, send: Any) -> None:
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await receive()
        await receive()

    # A response that had already started is not replaced.
    assert [
        message["type"]
        for message in _drive(RequestBoundary(started, request_body_bytes=3), _scope("POST", "/x"), [b"12", b"34"])
    ] == ["http.response.start"]

    async def failing(scope: Scope, receive: Any, send: Any) -> None:
        raise RuntimeError("unrelated")

    with pytest.raises(RuntimeError):
        _drive(RequestBoundary(failing, request_body_bytes=3), _scope("POST", "/x"))
    with pytest.raises(TypeError):
        RequestBoundary(failing, request_body_bytes=True)
    with pytest.raises(ValueError):
        RequestBoundary(failing, request_body_bytes=0)
    with pytest.raises(TypeError):
        RequestBoundary(failing, request_body_bytes=1, error_response="not callable")  # type: ignore[arg-type]

    # An error format gets the path relative to the application's mount point, never echoed.
    seen: list[tuple[str, int, str]] = []

    def recorded(path: str, status: int, reason: str) -> Response:
        seen.append((path, status, reason))
        return PlainTextResponse("own", status_code=status)

    mounted = {**_scope("POST", "/dsp/a%0Ab"), "path": "/dsp/a\nb", "root_path": "/dsp"}
    assert _response(_drive(RequestBoundary(failing, request_body_bytes=3, error_response=recorded), mounted)) == (
        404,
        {"content-type": "text/plain; charset=utf-8", "content-length": "3"},
        b"own",
    )
    assert seen == [("/a\nb", 404, "not found")]


def _disconnecting(app: Any, scope: Scope) -> list[Message]:
    """Send part of a body, then disconnect; return what the application sent, failing on any exception."""
    pending: list[Message] = [
        {"type": "http.request", "body": b'{"a":', "more_body": True},
        {"type": "http.disconnect"},
    ]
    sent: list[Message] = []

    async def receive() -> Message:
        return pending.pop(0) if pending else {"type": "http.disconnect"}

    async def send(message: Message) -> None:
        sent.append(message)

    asyncio.run(app(scope, receive, send))
    return sent


@pytest.mark.parametrize(
    ("path", "authorized"),
    [
        (CATALOGUE, False),
        (TIER1_CATALOGUE, False),
        (NEGOTIATIONS, True),
    ],
)
def test_a_client_that_disconnects_mid_body_gets_nothing_and_raises_nothing(
    path: str, authorized: bool, caplog: pytest.LogCaptureFixture
) -> None:
    """A client that disconnects mid-body gets no response; nothing escapes or is logged above DEBUG."""
    app = create_prototype_app(BASE)
    headers = [_JSON, ("Transfer-Encoding", "chunked")]
    if authorized:
        headers.append(("Authorization", f"Bearer {_token(app)}"))
    with caplog.at_level(logging.DEBUG):
        sent = _disconnecting(app, _scope("POST", path, headers))
    assert sent == []
    assert [record for record in caplog.records if record.levelno > logging.DEBUG] == []
    assert app.state.provider.connector._state._negotiations == {}


def test_a_disconnect_reported_after_the_complete_response_silences_nothing() -> None:
    """Once the response is complete, a server's ``http.disconnect`` (as uvicorn sends) is no client disconnect."""

    async def failing_after_response(scope: Scope, receive: Any, send: Any) -> None:
        await PlainTextResponse("done")(scope, receive, send)
        await receive()
        await receive()
        raise RuntimeError("after the response")

    with pytest.raises(RuntimeError, match="after the response"):
        _drive(RequestBoundary(failing_after_response, request_body_bytes=10), _scope("GET", "/x"))


def test_a_trailing_slash_of_the_root_path_is_ignored() -> None:
    seen: list[str] = []

    def recorded(path: str, status: int, reason: str) -> Response:
        seen.append(path)
        return PlainTextResponse("own", status_code=status)

    async def unreachable(scope: Scope, receive: Any, send: Any) -> None:
        raise AssertionError("the application must not be reached")

    boundary = RequestBoundary(unreachable, request_body_bytes=10, error_response=recorded)
    scope = {**_scope("GET", "/dsp/x%0A"), "path": "/dsp/x\n", "root_path": "/dsp/"}
    assert _response(_drive(boundary, scope, readable=False))[0] == 404
    assert seen == ["/x\n"]


def test_an_unrelated_failure_still_propagates_before_any_disconnect() -> None:
    async def failing(scope: Scope, receive: Any, send: Any) -> None:
        await receive()
        raise RuntimeError("unrelated")

    with pytest.raises(RuntimeError):
        _drive(RequestBoundary(failing, request_body_bytes=10), _scope("POST", "/x"), [b"1", b"2"])


# --- JSON shape -----------------------------------------------------------------------------------------


def _nested(depth: int) -> JsonValue:
    value: JsonValue = []
    for _ in range(depth - 1):
        value = [value]
    return value


def _post_raw(client: TestClient, path: str, content: bytes, headers: dict[str, str] | None = None) -> Any:
    return client.post(path, content=content, headers={"Content-Type": "application/json", **(headers or {})})


@pytest.mark.parametrize("path", [CATALOGUE, TIER1_CATALOGUE])
def test_catalogue_bodies_are_bounded_in_depth_and_strict_in_numbers_and_text(path: str) -> None:
    with TestClient(create_prototype_app(BASE, limits={"json_depth": 8})) as client:
        base = _message("CatalogRequestMessage")
        assert client.post(path, json={**base, "x": _nested(7)}).status_code == 200
        for body in (
            json.dumps({**base, "x": _nested(8)}).encode(),
            json.dumps({**base, "x": [_nested(7)] * 20}).encode(),  # a large container takes the classified path
            b"[" * 100_000 + b"]" * 100_000,  # far deeper than the interpreter stack
            json.dumps(base).encode()[:-1] + b', "x": 1e400}',
            json.dumps(base).encode()[:-1] + b', "x": [' + b"1.5, " * 20 + b"-1e999]}",
            json.dumps(base).encode()[:-1] + b', "x": "\\ud800"}',
            json.dumps(base).encode()[:-1] + b', "\\udfff": 1}',
            json.dumps(base).encode()[:-1] + b', "x": ["a", "b", "c", "d", "e", "f", "g", "h", "i", "\\udbff"]}',
        ):
            response = _post_raw(client, path, body)
            assert response.status_code == 400, (body[:80], response.text)
            document = _validated_error(response)
            assert (document["@type"], document["code"]) == ("CatalogError", "invalid-message")


def test_process_bodies_are_bounded_in_depth_and_strict() -> None:
    with Harness() as harness:
        token = harness.token()
        harness.provider.connector.automatic_progression = False
        request = _message("ContractRequestMessage", consumerPid="c1", callbackAddress=CALLBACK, offer=OFFER)
        deep = {**request, "x": _nested(64)}
        reasons: set[str] = set()
        for body in (
            json.dumps(deep).encode(),
            b"[" * 100_000 + b"]" * 100_000,
            json.dumps(request).encode()[:-1] + b', "x": 1e400}',
            json.dumps(request).encode()[:-1] + b', "x": "\\ud800\\u0041"}',
        ):
            response = _post_raw(harness.client, NEGOTIATIONS, body, _bearer(token))
            assert response.status_code == 400, response.text
            document = _validated_error(response)
            assert document["code"] == "invalid-message"
            assert (document["providerPid"], document["consumerPid"]) == ("", "")
            reason = document["reason"]
            assert isinstance(reason, list)
            reasons.update(str(item) for item in reason)
        assert "request body nests deeper than the limit" in reasons
        assert harness.provider.connector._state._negotiations == {}
        # Depth 63 below the top-level object is within the default limit of 64.
        response = harness.client.post(NEGOTIATIONS, json={**request, "x": _nested(63)}, headers=_bearer(token))
        assert response.status_code == 201, response.text


# --- identifiers and the party -----------------------------------------------------------------------------


_BAD_IDENTIFIERS = ["", " ", "a b", "a\tb", "a\nb", "a\x00b", "a\x7fb", "caf\u00e9", "\u202eab", "a\u00a0b", "x" * 65]


@pytest.mark.parametrize("value", [*_BAD_IDENTIFIERS, 7, None, ["a"]])
def test_consumer_identifiers_are_bounded_visible_ascii(value: JsonValue) -> None:
    with Harness() as harness:
        # Agreement identifiers are 45-character URNs, within the limit.
        harness.provider.connector._limits = resolve_limits({"identifier_length": 64})
        token = harness.token()
        _pid, agreement = harness.finalize(token)
        callbacks = len(harness.callbacks)
        negotiation = harness.client.post(
            NEGOTIATIONS,
            json=_message("ContractRequestMessage", consumerPid=value, callbackAddress=CALLBACK, offer=OFFER),
            headers=_bearer(token),
        )
        transfers = [
            harness.client.post(
                TRANSFERS,
                json=_message(
                    "TransferRequestMessage",
                    consumerPid=value,
                    callbackAddress=CALLBACK,
                    agreementId=agreement,
                    format=CSV,
                ),
                headers=_bearer(token),
            ),
            harness.client.post(
                TRANSFERS,
                json=_message(
                    "TransferRequestMessage",
                    consumerPid="t1",
                    callbackAddress=CALLBACK,
                    agreementId=value,
                    format=CSV,
                ),
                headers=_bearer(token),
            ),
        ]
        for response, field in (
            (negotiation, "consumerPid"),
            (transfers[0], "consumerPid"),
            (transfers[1], "agreementId"),
        ):
            assert response.status_code == 400, (value, response.text)
            document = _validated_error(response)
            assert document["code"] == "invalid-message"
            # Schema failures (a non-string) get the generic reason; the identifier rule names the field only.
            assert document["reason"] in (
                [f"{field} must be a non-empty visible-ASCII identifier of bounded length"],
                ["the request is malformed or does not conform to the operation's contract"],
            )
        assert len(harness.provider.connector._state._negotiations) == 1
        assert harness.provider.connector._state._transfers == {}
        harness.drain()
        assert len(harness.callbacks) == callbacks


def test_an_identifier_of_exactly_the_limit_is_accepted() -> None:
    with Harness() as harness:
        harness.provider.connector._limits = resolve_limits({"identifier_length": 16})
        token = harness.token()
        pid = harness.negotiate(token, "!" + "~" * 14 + "z")
        assert harness.client.get(f"/dsp/2025-1/negotiations/{pid}", headers=_bearer(token)).json()["consumerPid"] == (
            "!" + "~" * 14 + "z"
        )


@pytest.mark.parametrize(
    "party",
    ["urn:uuid:a b", "urn:uuid:a\nb", "urn:uuid:a\x1b[31m", "urn:uuid:\u00e9", "urn:uuid:\x7f", "x" * 4097],
)
def test_a_party_that_is_not_bounded_visible_ascii_is_an_internal_error_logged_with_repr(
    party: str, caplog: pytest.LogCaptureFixture
) -> None:
    harness = Harness()
    with harness:
        token = harness.token()
        pid = harness.negotiate(token)
    authenticator = _Misbehaving(identity=SessionIdentity(party, harness.now.replace(year=2027)))
    harness.provider.authenticator = authenticator  # type: ignore[assignment]  # deliberately malformed
    with (
        caplog.at_level(logging.ERROR, logger="mc_server.tier2.api"),
        TestClient(harness.app, raise_server_exceptions=False) as client,
    ):
        responses = [
            client.get(f"/dsp/2025-1/negotiations/{pid}", headers=_bearer(token)),
            client.post(
                NEGOTIATIONS,
                json=_message("ContractRequestMessage", consumerPid="c9", callbackAddress=CALLBACK, offer=OFFER),
                headers=_bearer(token),
            ),
        ]
    for response in responses:
        assert response.status_code == 500
        assert response.headers["cache-control"] == "no-store"
        document = _validated_error(response)
        assert (document["code"], document["providerPid"], document["consumerPid"]) == ("internal-error", "", "")
    assert list(harness.provider.connector._state._negotiations) == [pid]
    records = [record for record in caplog.records if record.name == "mc_server.tier2.api"]
    assert len(records) == 2
    for record in records:
        message = record.getMessage()
        # ``%r`` escapes every control and non-printable character; printable letters stay readable.
        assert message.isprintable(), message
        assert len(message) < 200


def test_a_party_of_4096_visible_ascii_characters_is_accepted() -> None:
    harness = Harness()
    party = "urn:" + "p" * 4092
    harness.provider.authenticator = _Misbehaving(identity=SessionIdentity(party, harness.now.replace(year=2027)))  # type: ignore[assignment]
    with TestClient(harness.app) as client:
        response = client.post(
            NEGOTIATIONS,
            json=_message("ContractRequestMessage", consumerPid="c1", callbackAddress=CALLBACK, offer=OFFER),
            headers=_bearer("anything"),
        )
    assert response.status_code == 201, response.text


def test_automatic_callback_failures_are_logged_with_repr(caplog: pytest.LogCaptureFixture) -> None:
    with Harness() as harness, caplog.at_level(logging.WARNING, logger="mc_server.tier2.connector.service"):
        harness.fail_callbacks = True
        token = harness.token()
        harness.provider.connector.automatic_progression = True
        response = harness.client.post(
            NEGOTIATIONS,
            json=_message("ContractRequestMessage", consumerPid="p\u2028q", callbackAddress=CALLBACK, offer=OFFER),
            headers=_bearer(token),
        )
        assert response.status_code == 400
        response = harness.client.post(
            NEGOTIATIONS,
            json=_message("ContractRequestMessage", consumerPid="c'1", callbackAddress=CALLBACK, offer=OFFER),
            headers=_bearer(token),
        )
        assert response.status_code == 201
        harness.drain()
    [record] = [record for record in caplog.records if "automatic DSP callback failed" in record.getMessage()]
    assert "consumerPid=\"c'1\"" in record.getMessage()
    assert "code='callback-failed'" in record.getMessage()


# --- callback admission -------------------------------------------------------------------------------------


_REFUSED_CALLBACKS = [
    "http://consumer.example/callback",
    "ftp://consumer.example/callback",
    "//consumer.example/callback",
    "consumer.example/callback",
    "https:///callback",
    "https://user@consumer.example/callback",
    "https://user:pass@consumer.example/callback",
    "https://:pass@consumer.example/callback",
    "https://consumer.example/callback?",
    "https://consumer.example/callback?x=1",
    "https://consumer.example/callback#",
    "https://consumer.example/callback#x",
    "https://consumer.example:/callback",
    "https://consumer.example:0/callback",
    "https://consumer.example:65536/callback",
    "https://consumer.example:-1/callback",
    "https://consumer.example:x/callback",
    "https://consumer.example/call back",
    "https://consumer.example/call\tback",
    "https://consumer.example/call\x7fback",
    "https://consumer.example/call\u0085back",
    "https://consumer.example/caf\u00e9",
    "https://consumer.example/a\\b",
    "https://consumer.example/<x>",
    "https://consum_er.example/callback",
    "https://localhost/callback",
    "https://LOCALHOST/callback",
    "https://localhost./callback",
    "https://api.localhost/callback",
    "https://2130706433/callback",
    "https://0x7f000001/callback",
    "https://127.1/callback",
    "https://0/callback",
    "https://017700000001/callback",
    "https://127.0.0.1/callback",
    "https://10.1.2.3/callback",
    "https://100.64.0.1/callback",
    "https://169.254.169.254/latest/meta-data",
    "https://172.16.0.1/callback",
    "https://192.168.1.1/callback",
    "https://192.0.0.1/callback",
    "https://192.0.2.1/callback",
    "https://192.88.99.1/callback",
    "https://198.18.0.1/callback",
    "https://198.51.100.1/callback",
    "https://203.0.113.1/callback",
    "https://224.0.0.1/callback",
    "https://240.0.0.1/callback",
    "https://255.255.255.255/callback",
    "https://0.0.0.0/callback",
    "https://[::]/callback",
    "https://[::1]/callback",
    "https://[::127.0.0.1]/callback",
    "https://[::ffff:127.0.0.1]/callback",
    "https://[::ffff:8.8.8.8]/callback",
    "https://[::ffff:0:a00:1]/callback",
    "https://[64:ff9b::7f00:1]/callback",
    "https://[64:ff9b::808:808]/callback",
    "https://[64:ff9b:1:7f00:0:100::]/callback",
    "https://[2002:7f00:1::]/callback",
    "https://[2002:808:808::]/callback",
    "https://[2001:0:4136:e378:8000:63bf:80ff:fffe]/callback",
    "https://[2001:db8::1]/callback",
    "https://[100::1]/callback",
    "https://[3fff::1]/callback",
    "https://[5f00::1]/callback",
    "https://[fc00::1]/callback",
    "https://[fd12:3456::1]/callback",
    "https://[fe80::1]/callback",
    "https://[fe80::1%25eth0]/callback",
    "https://[fec0::1]/callback",
    "https://[ff02::1]/callback",
    "https://[2001:10::1]/callback",
    "https://[2001:20::1]/callback",
    "https://[2001:2::1]/callback",
]


@pytest.mark.parametrize("url", _REFUSED_CALLBACKS)
def test_refused_callback_addresses_create_nothing(url: str) -> None:
    with Harness() as harness:
        token = harness.token()
        _pid, agreement = harness.finalize(token)
        negotiations, callbacks = dict(harness.provider.connector._state._negotiations), len(harness.callbacks)
        responses = [
            harness.client.post(
                NEGOTIATIONS,
                json=_message("ContractRequestMessage", consumerPid="c2", callbackAddress=url, offer=OFFER),
                headers=_bearer(token),
            ),
            harness.client.post(
                TRANSFERS,
                json=_message(
                    "TransferRequestMessage", consumerPid="t1", callbackAddress=url, agreementId=agreement, format=CSV
                ),
                headers=_bearer(token),
            ),
        ]
        for response in responses:
            assert response.status_code == 400, (url, response.text)
            document = _validated_error(response)
            assert document["code"] in ("invalid-callback", "invalid-message"), document
            if document["code"] == "invalid-callback":
                assert document["reason"] == ["callbackAddress must be an admissible HTTPS URL of bounded length"]
        assert harness.provider.connector._state._negotiations == negotiations
        assert harness.provider.connector._state._transfers == {}
        harness.drain()
        assert len(harness.callbacks) == callbacks


def test_callback_admission_refuses_every_listed_form_directly() -> None:
    assert len(_REFUSED_CALLBACKS) >= 40
    for url in _REFUSED_CALLBACKS:
        with pytest.raises(WebhookTransportError) as refusal:
            check_callback_url(url)
        assert url not in str(refusal.value)
    for url in (
        "https://consumer.example/callback",
        "https://consumer.example:8443/a/b",
        "https://8.8.8.8/callback",
        "https://[2606:4700:4700::1111]/callback",
        "https://b\u00fccher.example/callback",
        "https://consumer.example",
    ):
        check_callback_url(url)
    for url in ("https://localhost:8443/", "https://127.0.0.1/x", "https://[::1]/x", "https://10.0.0.1/x"):
        check_callback_url(url, allow_private_addresses=True)
    for url in ("http://localhost/", "https://localhost/?x", "https://u@localhost/"):
        with pytest.raises(WebhookTransportError):
            check_callback_url(url, allow_private_addresses=True)


def test_callback_host_keys_are_canonical() -> None:
    # One host spelled differently shares one key, as in httk-serve's poster.
    assert (
        callback_host("https://Consumer.Example./cb")
        == callback_host("https://consumer.example/x")
        == "consumer.example"
    )
    assert callback_host("https://[2606:4700:0:0:0:0:0:1111]/cb") == "2606:4700::1111"
    assert callback_host("https://[2606:4700::1111]:8443/cb") == "2606:4700::1111"
    assert callback_host("https://b\u00fccher.example/cb") == "xn--bcher-kva.example"
    for url in ("https://[fe80::1%25eth0]/cb", "https://consumer_example/cb", "http://consumer.example/"):
        with pytest.raises(WebhookTransportError):
            callback_host(url)
        with pytest.raises(WebhookTransportError):
            check_callback_url(url, allow_private_addresses=True)


def test_callback_addresses_are_bounded_in_length() -> None:
    connector = create_prototype_app(BASE, limits={"url_length": 40}).state.provider.connector
    assert connector._callback_address("https://consumer.example/" + "a" * 15, "negotiation")
    with pytest.raises(DspProtocolError) as refusal:
        connector._callback_address("https://consumer.example/" + "a" * 16, "negotiation")
    assert refusal.value.code == "invalid-callback"
    for value in ("", None, 7):
        with pytest.raises(DspProtocolError):
            connector._callback_address(value, "transfer")


def test_private_callback_addresses_are_admitted_only_when_allowed() -> None:
    for allowed in (False, True):
        harness = Harness()
        harness.provider.connector._allow_private_callback_addresses = allowed
        with harness:
            response = harness.client.post(
                NEGOTIATIONS,
                json=_message(
                    "ContractRequestMessage", consumerPid="c1", callbackAddress="https://localhost:8443/", offer=OFFER
                ),
                headers=_bearer(harness.token()),
            )
        assert response.status_code == (201 if allowed else 400), response.text
    with pytest.raises(TypeError):
        ConnectorService(create_prototype_app(BASE).state.provider.catalog, allow_private_callback_addresses=1)  # type: ignore[arg-type]


def test_callback_address_policy_is_httk_serves() -> None:
    """mc-server admits callbacks with *httk-serve*'s public policy; its table is pinned in *httk-serve*'s tests."""
    for address in ("8.8.8.8", "1.1.1.1", "2606:4700:4700::1111", "2a00:1450:4001::1"):
        assert is_public_unicast_address(address), address
    for address in ("127.0.0.1", "::ffff:7f00:1", "64:ff9b::a00:1", "fe80::1%eth0", "not an address", "", None):
        assert not is_public_unicast_address(address), address  # type: ignore[arg-type]


def test_the_stored_and_resent_offer_is_the_servers_own_serialization() -> None:
    with Harness() as harness:
        token = harness.token()
        reordered = dict(reversed(list(OFFER.items())))
        assert list(reordered) != list(OFFER)
        pid = harness.negotiate(token, offer=reordered, automatic=False)
        record = harness.provider.connector._state._negotiations[pid]
        expected = harness.provider.connector._offer_with_target(
            harness.provider.catalog.datasets_by_id()[OFFER["target"]]  # type: ignore[index]
        )
        assert list(record.policy) == list(expected)
        harness.call(lambda: harness.provider.connector.send_offer(pid))
        sent = harness.callbacks[-1][1]["offer"]
        assert isinstance(sent, dict)
        assert list(sent) == list(expected) and sent == expected


def _deep_offer(depth: int) -> dict[str, Any]:
    nested: Any = {"action": "use"}
    for _ in range(depth):
        nested = {"constraint": [nested]}
    return {**OFFER, "permission": [nested]}


@pytest.mark.parametrize("depth", [10, 5_000, 200_000])
def test_deep_python_api_offers_are_refused_without_recursion_errors(depth: int) -> None:
    with Harness() as harness:
        connector = harness.provider.connector
        message: dict[str, object] = {
            **_message("ContractRequestMessage", consumerPid="c1", callbackAddress=CALLBACK, offer=_deep_offer(depth))
        }
        consumer = harness.identity(harness.token())

        async def request() -> None:
            await connector.request_negotiation(message, consumer=consumer)

        with pytest.raises(DspProtocolError) as refusal:
            harness.call(request)
        assert refusal.value.status_code == 400
        assert refusal.value.code in ("invalid-offer", "invalid-target")
        assert connector._state._negotiations == {}


def test_the_contained_target_walk_is_iterative() -> None:
    nested: Any = {"target": "x"}
    for _ in range(100_000):
        nested = [nested]
    with pytest.raises(DspProtocolError) as refusal:
        ConnectorService._reject_contained_targets({"permission": nested})
    assert refusal.value.code == "invalid-target"
    ConnectorService._reject_contained_targets({"target": "top", "permission": [[[[{"action": "use"}]]]]})


# --- routing guards ---------------------------------------------------------------------------------------


_EVERY_APP_SLASH_PATHS = [
    "/.well-known/mc-dcat-ap-version/",
    "/files/dataset1.csv/",
    "/dsp/data/dataset4.csv/",
    "/dsp/.well-known/dspace-version/",
    "/dsp/2025-1/catalog/request/",
    "/dsp/2025-1/negotiations/request/",
    "/.well-known/mc-tier1-version/",
    "/mc-tier1/2025-1/catalog/request/",
    "/mc-anonymous-session//",
    "/.well-known/mc-anonymous-session-version/",
    "/dsp/",
    "/mc-tier1/",
    "/files/",
]

_BARE_MOUNT_PATHS = ["/files", "/dsp", "/mc-tier1", "/mc-dcat-ap/prototype"]


@pytest.mark.parametrize("root_path", ["", "/deploy"])
def test_a_bare_mount_path_redirects_to_a_location_built_from_configuration_only(root_path: str) -> None:
    """``307`` to the slash form under ``root_path``; never from ``Host`` or the query."""
    with TestClient(create_prototype_app(BASE), follow_redirects=False, root_path=root_path) as client:
        for method in ("GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"):
            for path in _BARE_MOUNT_PATHS:
                response = client.request(method, f"{root_path}{path}?evilquery=1", headers={"Host": "evil.example"})
                assert (response.status_code, response.headers.get("location")) == (307, f"{root_path}{path}/"), (
                    method,
                    path,
                )
                assert "evil" not in response.text
        assert client.get(f"{root_path}/dsp%0A").status_code == 404


def _standalone_apps() -> dict[str, tuple[Any, list[str]]]:
    app = create_prototype_app(BASE)
    provider = app.state.provider
    store = app.state.store
    discovery = create_tier0_discovery_app(store)
    tier1_discovery = create_tier1_discovery_app(store)
    dsp_discovery = create_tier2_discovery_app(provider)
    return {
        "dsp": (
            create_tier2_app(provider),
            ["/.well-known/dspace-version/", "/2025-1/catalog/request/", "/data/x/"],
        ),
        "tier1": (create_tier1_app(store), ["/2025-1/catalog/request/"]),
        "dcat": (create_tier0_app(store), ["/x/"]),
        "discovery": (discovery, ["/.well-known/mc-dcat-ap-version/"]),
        "tier1-discovery": (tier1_discovery, ["/.well-known/mc-tier1-version/"]),
        "dsp-discovery": (dsp_discovery, ["/.well-known/dspace-version/"]),
        "session": (create_anonymous_session_app(AnonymousSessions()), ["/x/", "//"]),
        "session-discovery": (
            create_anonymous_session_discovery_app("/mc-anonymous-session/"),
            ["/mc-anonymous-session-version/", "/x/"],
        ),
        "well-known": (create_well_known_app([discovery, tier1_discovery]), ["/mc-tier1-version/", "/x/"]),
    }


@pytest.mark.parametrize(("root_path", "prefix"), [("/", ""), ("/deploy/", "/deploy")])
def test_a_root_path_with_a_trailing_slash_never_yields_a_network_path_location(root_path: str, prefix: str) -> None:
    with TestClient(create_prototype_app(BASE), follow_redirects=False, root_path=root_path) as client:
        for path in _BARE_MOUNT_PATHS:
            response = client.get(path)
            assert (response.status_code, response.headers.get("location")) == (307, f"{prefix}{path}/")


@pytest.mark.parametrize(("root_path", "prefix"), [("", ""), ("/deploy", "/deploy")])
def test_the_data_plane_below_the_provider_redirects_its_bare_path(root_path: str, prefix: str) -> None:
    """``/dsp/data`` is nested inside the provider's mount; the scope carries ``root_path`` in ``path``, per ASGI."""
    app = create_prototype_app(BASE)
    for method in ("GET", "POST"):
        [start, *_] = _drive(app, _scope(method, f"{prefix}/dsp/data", [("Host", "evil.example")], root_path=root_path))
        assert start["status"] == 307
        assert dict(start["headers"])[b"location"] == f"{prefix}/dsp/data/".encode()


def test_no_application_redirects_a_trailing_slash_or_builds_a_location_from_host() -> None:
    evil = {"Host": "evil.example"}
    with TestClient(create_prototype_app(BASE), follow_redirects=False) as client:
        for method in ("GET", "POST"):
            for path in _EVERY_APP_SLASH_PATHS:
                response = client.request(method, path, headers=evil)
                assert response.status_code not in (301, 302, 307, 308), (method, path)
                assert "location" not in response.headers, (method, path)
                assert "evil" not in response.text
    for name, (app, paths) in _standalone_apps().items():
        assert app.router.redirect_slashes is False, name
        with TestClient(app, follow_redirects=False) as client:
            for path in paths:
                response = client.get(path, headers=evil)
                assert "location" not in response.headers, (name, path)
                assert response.status_code not in (301, 302, 307, 308), (name, path)


_CONTROL_PATHS = [
    "/%0A",
    "/x%00",
    "/.well-known/mc-dcat-ap-version%0A",
    "/mc-dcat-ap/prototype/%0A",
    "/mc-dcat-ap/prototype/%7F",
    "/files/dataset1.csv%0A",
    "/files/data%1Fset1.csv",
    "/dsp/data/dataset4.csv%0A",
    "/dsp/data%0A/dataset4.csv",
    "/mc-anonymous-session%0A",
    "/dsp/.well-known/dspace-version%0A",
    "/dsp/2025-1/catalog/request%0A",
    "/dsp/2025-1/negotiations/request%0A",
    "/dsp/2025-1/negotiations/x%0D/events",
    "/dsp/2025-1/transfers/request%09",
    "/.well-known/mc-tier1-version%0A",
    "/mc-tier1/2025-1/catalog/request%00",
]


def test_control_characters_on_every_mount_answer_404_before_routing() -> None:
    sessions = AnonymousSessions()
    with TestClient(create_prototype_app(BASE, sessions=sessions)) as client:
        token = sessions.issue()
        for path in _CONTROL_PATHS:
            for method in ("GET", "POST"):
                response = client.request(method, path, headers=_bearer(token))
                assert response.status_code == 404, (method, path, response.text)
                assert "www-authenticate" not in response.headers
                # The data plane is no DSP endpoint: the composition answers for it.
                if path.startswith(("/dsp", "/mc-tier1")) and not path.startswith("/dsp/data/"):
                    document = _validated_error(response)
                    assert document["code"] == "not-found"
                    expected = (
                        "ContractNegotiationError"
                        if "/negotiations/" in path
                        else "TransferError"
                        if "/transfers/" in path
                        else "CatalogError"
                    )
                    assert document["@type"] == expected
                    if expected != "CatalogError":
                        assert (document["providerPid"], document["consumerPid"]) == ("", "")
                else:
                    assert (response.text, response.headers["content-type"].split(";")[0]) == (
                        "Not Found",
                        "text/plain",
                    )
    app = create_prototype_app(BASE)
    for root_path in ("/base\n", "/b\x00"):
        status, _headers, body = _response(
            _drive(app, _scope("GET", root_path + "/files/dataset1.csv", root_path=root_path))
        )
        assert (status, body) == (404, b"Not Found")
