"""No response carries a value taken from the request.

Every case sends distinct alphanumeric markers in the path, query, headers and
body, requires the expected status (so a transport failure cannot pass), and
searches every header and the body, case-insensitively, for each marker, its
random suffix, and their percent-encoded and ``\\uXXXX``-escaped forms. A
positive control proves the search detects an echo. The client reports only
the status code and derives the reason phrase from it, so the status line as
sent is not inspected.

The single, protocol-required exception is asserted explicitly: the
``consumerPid`` a party chose for its own process appears in that party's own
process documents, success and error, and nowhere else. It never appears in a
response to another party, nor in one to a request that failed before the
party's own process was resolved.

The design mirrors *httk-serve*'s ``test_http_echo`` and ``test_dsp_echo``;
mc-server runs its own copy because the boundary is its own code.
"""

import secrets
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any

import httpx2 as httpx
import pytest
from httk.serve.jsondata import JsonValue
from starlette.testclient import TestClient
from test_tier2_sessions import (
    CALLBACK,
    CSV,
    DATA_PATH,
    DATASET,
    OFFER,
    OFFER4,
    Harness,
    _bearer,
    _credential,
    _message,
)


@dataclass(frozen=True)
class _Seen:
    """Everything a client receives that the search covers: every header and the body."""

    headers: tuple[tuple[str, str], ...]
    body: bytes

    @classmethod
    def of(cls, response: httpx.Response) -> "_Seen":
        """Capture a client response."""
        return cls(tuple(response.headers.multi_items()), response.content)


class _Markers:
    """Hand out one alphanumeric marker per input slot, each with a distinct random suffix."""

    def __init__(self) -> None:
        self.issued: list[str] = []

    def __call__(self, slot: str) -> str:
        assert slot.isalnum()
        marker = f"Mk{slot}{secrets.token_hex(8)}"
        self.issued.append(marker)
        return marker


def _forms(marker: str) -> Iterator[str]:
    """Yield the marker and its random suffix, each plain, percent-encoded and ``\\u``-escaped."""
    for text in (marker, marker[-16:]):
        yield text
        yield "".join(f"%{byte:02x}" for byte in text.encode("ascii"))
        yield "".join(f"\\u{ord(character):04x}" for character in text)


def _echoed(seen: _Seen, marker: str) -> bool:
    """Report whether any form of ``marker`` appears anywhere in a response, ignoring case."""
    haystack = "\n".join((*(f"{name}: {value}" for name, value in seen.headers), seen.body.decode("latin-1"))).lower()
    return any(form.lower() in haystack for form in _forms(marker))


def _encoded(text: str) -> str:
    """Percent-encode every character of a path segment."""
    return "".join(f"%{byte:02X}" for byte in text.encode("utf-8"))


def _expect(
    client: TestClient,
    markers: _Markers,
    status: int,
    method: str,
    url: str,
    *,
    own: str | None = None,
    own_shown: bool = False,
    **kwargs: Any,
) -> _Seen:
    """Send one request, require its status, and require that no issued marker comes back.

    ``own`` is a party's own ``consumerPid`` marker, which must appear exactly when ``own_shown``.
    """
    response = client.request(method, url, **kwargs)
    assert response.status_code == status, (method, url, response.status_code, response.text)
    seen = _Seen.of(response)
    for marker in markers.issued:
        assert not _echoed(seen, marker), (method, url, marker, seen)
    markers.issued.clear()
    if own is not None:
        assert _echoed(seen, own) is own_shown, (method, url, own, own_shown, seen)
    return seen


@pytest.fixture
def harness() -> Iterator[Harness]:
    with Harness() as value:
        yield value


def test_the_search_detects_an_echo_in_every_form_and_place() -> None:
    """Positive control: the same search flags plain, suffix, percent-encoded and escaped echoes."""
    marker = _Markers()("control")
    suffix = marker[-16:]
    escaped = "".join(f"\\u{ord(character):04X}" for character in marker)
    assert not _echoed(_Seen((("x", "y"),), b"{}"), marker)
    assert _echoed(_Seen((("location", f"/{_encoded(marker).lower()}"),), b""), marker)
    assert _echoed(_Seen((("x-anything", marker.upper()),), b""), marker)
    assert _echoed(_Seen((), f'{{"a":"{escaped}"}}'.encode()), marker)
    assert _echoed(_Seen((), f"...{suffix.upper()}...".encode()), marker)


def test_the_owners_own_consumer_pid_is_found_in_its_own_documents(harness: Harness) -> None:
    """Positive control through the real DSP path: the search finds the one value DSP requires to be returned."""
    m = _Markers()
    token = harness.token()
    own = m("ownpid")
    m.issued.clear()
    pid = harness.negotiate(token, own)
    response = harness.client.get(f"/dsp/2025-1/negotiations/{pid}", headers=_bearer(token))
    assert response.status_code == 200
    assert _echoed(_Seen.of(response), own)
    assert not _echoed(_Seen.of(response), m("absent"))


def test_tier0_and_file_responses_never_echo_the_request(harness: Harness) -> None:
    m = _Markers()
    c = harness.client
    evil = {"Host": f"{m('host')}.example"}
    for root in ("/.well-known/mc-dcat-ap-version", "/mc-dcat-ap/prototype/", "/files/dataset1.csv"):
        _expect(c, m, 200, "GET", f"{root}?{m('qname')}={m('qvalue')}", headers=evil)
        _expect(c, m, 405, "POST", f"{root}?{m('qname')}={m('qvalue')}", content=m("body").encode())
        _expect(c, m, 404, "GET", f"{root}{m('suffix')}")
        _expect(c, m, 404, "GET", f"{root}/{m('child')}/", headers=evil)
        _expect(c, m, 404, "GET", f"{root}%0A{m('newline')}")
    _expect(
        c,
        m,
        200,
        "GET",
        "/mc-dcat-ap/prototype/",
        headers={
            "Accept": f"application/{m('accept')}, application/ld+json;q=0.5",
            "If-None-Match": f'"{m("etag")}"',
            "Accept-Language": m("language"),
        },
    )
    _expect(c, m, 404, "GET", f"/{m('root')}")
    _expect(c, m, 404, "GET", f"/{_encoded(m('rootenc'))}")
    _expect(c, m, 404, "GET", f"/files/{m('file')}")
    _expect(c, m, 404, "GET", f"/files/{_encoded(m('fileenc'))}")
    _expect(c, m, 404, "GET", f"/mc-dcat-ap/prototype/{m('nested')}/", headers=evil)
    # The file application reads no body: an oversized one is refused by method, unread.
    _expect(c, m, 405, "POST", "/files/dataset1.csv", content=b"x" * (1024 * 1024 + 1) + m("big").encode())
    # Range and If-Range forms on a static file: satisfiable, malformed, unsatisfiable and validator mismatch.
    files = "/files/dataset1.csv"
    _expect(c, m, 206, "GET", files, headers={"Range": "bytes=0-3"} | evil)
    _expect(c, m, 200, "GET", files, headers={"Range": "bytes=0-3", "If-Range": m("ifrangebare")})
    _expect(c, m, 206, "GET", files, headers={"Range": "bytes=0-1,2-3", "X-Note": m("multirange")})
    _expect(c, m, 400, "GET", files, headers={"Range": f"bytes={m('range')}"})
    _expect(c, m, 400, "GET", files, headers={"Range": f"{m('rangeunit')}=0-3"})
    # Starlette serves the valid leading range of a list and ignores a malformed tail.
    _expect(c, m, 206, "GET", files, headers={"Range": f"bytes=0-3,{m('rangetail')}"})
    _expect(c, m, 416, "GET", files, headers={"Range": "bytes=999999-", "X-Note": m("unsatisfiable")})
    _expect(c, m, 200, "GET", files, headers={"Range": "bytes=0-3", "If-Range": f'"{m("ifrange")}"'})
    _expect(c, m, 200, "GET", files, headers={"Range": "bytes=0-3", "If-Range": f'W/"{m("ifrangeweak")}"'})
    # A path no application serves is refused unread; a body-reading application's boundary refuses the length.
    _expect(c, m, 404, "POST", f"/{m('length')}", content=b"", headers={"Content-Length": f"1{m('clen')}"})
    _expect(c, m, 400, "POST", "/mc-anonymous-session/", content=b"", headers={"Content-Length": f"1{m('clen2')}"})


@pytest.mark.parametrize("root", ["/dsp", "/mc-tier1"])
def test_catalogue_and_session_responses_never_echo_the_request(harness: Harness, root: str) -> None:
    m = _Markers()
    c = harness.client
    catalogue = f"{root}/2025-1/catalog/request"
    _expect(c, m, 404, "GET", f"{root}/{m('path')}")
    _expect(c, m, 404, "GET", f"{root}/2025-1/{_encoded(m('pathenc'))}")
    _expect(c, m, 404, "GET", f"{root}/2025-1/catalog/{m('nested')}%0A")
    _expect(c, m, 404, "POST", f"{catalogue}/", headers={"Host": f"{m('host')}.example"})
    _expect(c, m, 405, "GET", f"{catalogue}?{m('qname')}={m('qvalue')}")
    discovery = "/dsp/.well-known/dspace-version" if root == "/dsp" else "/.well-known/mc-tier1-version"
    _expect(c, m, 200, "GET", f"{discovery}?{m('qname')}={m('qvalue')}")
    _expect(c, m, 400, "POST", catalogue, json=_message("CatalogRequestMessage", filter=[m("filter")]))
    _expect(c, m, 400, "POST", catalogue, json=_message("CatalogRequestMessage", filter=m("filterstring")))
    # Members the protocol ignores are accepted, and never returned.
    _expect(c, m, 200, "POST", catalogue, json={**_message("CatalogRequestMessage"), m("unknownkey"): m("unknown")})
    _expect(c, m, 400, "POST", catalogue, json=_message(m("type")))
    _expect(c, m, 400, "POST", catalogue, json=[m("array")])
    _expect(c, m, 400, "POST", catalogue, content=f'{{"{m("truncated")}":'.encode())
    _expect(c, m, 400, "POST", catalogue, content=b'{"' + m("nan").encode() + b'": NaN}')
    _expect(c, m, 400, "POST", catalogue, content=b'{"' + m("huge").encode() + b'": 1e400}')
    _expect(c, m, 400, "POST", catalogue, content=b'{"' + m("surrogate").encode() + b'": "\\udc00"}')
    _expect(
        c,
        m,
        400,
        "POST",
        catalogue,
        content=b'{"' + m("deep").encode() + b'": ' + b"[" * 100 + b"]" * 100 + b"}",
        headers={"Content-Type": "application/json"},
    )
    _expect(
        c,
        m,
        400,
        "POST",
        catalogue,
        content=b"{}",
        headers={"Content-Type": f"text/{m('ctype')}"},
    )
    _expect(
        c,
        m,
        404,
        "POST",
        f"{catalogue}?page={m('page')}&snapshot={m('snapshot')}",
        json=_message("CatalogRequestMessage"),
    )
    _expect(c, m, 404, "POST", f"{catalogue}?page=0&snapshot={m('snapshot')}", json=_message("CatalogRequestMessage"))
    _expect(
        c, m, 406, "POST", catalogue, json=_message("CatalogRequestMessage"), headers={"Accept": f"text/{m('accept')}"}
    )
    for accept, status in (
        (f'application/ld+json;profile="{m("profile")}"', 406),
        (f'application/json;profile="{m("jsonprofile")}"', 406),
        (f'application/ld+json;profile="{m("profileq")}", application/json;q=0.5', 200),
        (f'application/ld+json;profile="{m("profilea")} {m("profileb")}";q=0.9, application/json;q=0.1', 200),
    ):
        _expect(c, m, status, "POST", catalogue, json=_message("CatalogRequestMessage"), headers={"Accept": accept})
    _expect(
        c,
        m,
        200,
        "POST",
        f"{catalogue}?{m('qname')}={m('qvalue')}",
        json=_message("CatalogRequestMessage"),
        headers={
            "Host": f"{m('host')}.example",
            "Authorization": f"Bearer {m('authorization')}",
            "If-None-Match": f'"{m("etag")}"',
            "Accept": f"application/json, application/{m('acceptother')};q=0.5",
        },
    )
    _expect(
        c,
        m,
        413,
        "POST",
        catalogue,
        content=b'{"' + m("big").encode() + b'": "' + b"a" * (1024 * 1024) + b'"}',
        headers={"Content-Type": "application/json"},
    )
    datasets = f"{root}/2025-1/catalog/datasets"
    _expect(c, m, 404, "GET", f"{datasets}/{m('dataset')}")
    _expect(c, m, 404, "GET", f"{datasets}/https%3A%2F%2Fprovider.example%2Fdatasets%2F{m('datasetenc')}")
    _expect(c, m, 404, "GET", f"{datasets}/{_encoded(m('datasetall'))}")
    _expect(c, m, 405, "POST", f"{datasets}/{m('dataset')}", json={m("body"): 1})
    _expect(c, m, 200, "GET", f"{datasets}/{DATASET}?{m('qname')}={m('qvalue')}")
    # The session endpoint, outside the Tier 1 mount.
    _expect(
        c,
        m,
        200,
        "POST",
        f"/mc-anonymous-session/?{m('qname')}={m('qvalue')}",
        json={m("sessionkey"): m("sessionvalue")},
        headers={"Authorization": f"Bearer {m('authorization')}", "Host": f"{m('host')}.example"},
    )
    _expect(c, m, 405, "GET", f"/mc-anonymous-session/?{m('qname')}={m('qvalue')}")
    _expect(c, m, 404, "POST", f"/mc-anonymous-session/{m('sessionpath')}")
    _expect(c, m, 404, "POST", f"/mc-anonymous-session%0A{m('sessionnl')}")


def test_process_responses_never_echo_the_request_but_the_owners_own_consumer_pid(harness: Harness) -> None:
    m = _Markers()
    c = harness.client
    owner, other = harness.token(), harness.token()
    own_header, other_header = _bearer(owner), _bearer(other)
    negotiations = "/dsp/2025-1/negotiations"
    transfers = "/dsp/2025-1/transfers"
    harness.provider.connector.automatic_progression = True

    def request(**members: JsonValue) -> dict[str, JsonValue]:
        return _message(
            "ContractRequestMessage", **{"consumerPid": "c1", "callbackAddress": CALLBACK, "offer": OFFER, **members}
        )

    # Authentication failures, before anything is looked up.
    _expect(c, m, 401, "GET", f"{negotiations}/{m('unknown')}")
    _expect(c, m, 401, "GET", f"{negotiations}/{m('unknown')}", headers={"Authorization": f"Bearer {m('forged')}"})
    _expect(c, m, 401, "GET", f"{transfers}/{m('unknown')}", headers={"Authorization": f"{m('scheme')} {m('cred')}"})
    _expect(c, m, 400, "GET", f"{transfers}/{m('unknown')}", headers={"Authorization": "Bearer "})
    _expect(
        c,
        m,
        400,
        "GET",
        f"{negotiations}/{m('unknown')}",
        headers=[("Authorization", f"Bearer {m('one')}"), ("Authorization", f"Bearer {m('two')}")],
    )
    _expect(c, m, 401, "POST", f"{negotiations}/request", json=request(consumerPid=m("unauthpid")))
    # Creation requests that fail before any process of the party exists.
    own = m("ownpid")
    m.issued.clear()
    for body in (
        request(consumerPid=own, offer={**OFFER, "@id": m("offerid")}),
        request(consumerPid=own, offer={**OFFER, m("offerkey"): m("offervalue")}),
        request(consumerPid=own, offer={**OFFER, "target": m("target")}),
        request(consumerPid=own, offer={**OFFER, "permission": [{"action": "use", "target": m("innertarget")}]}),
        request(consumerPid=own, offer=m("offerstring")),
        request(consumerPid=own, callbackAddress=f"http://{m('callback')}.example/"),
        request(consumerPid=own, callbackAddress=f"https://{m('callbackq')}.example/?{m('q')}"),
        request(consumerPid=own, callbackAddress=f"https://{m('userinfo')}@consumer.example/"),
        request(consumerPid=own, callbackAddress=f"https://localhost/{m('localhost')}"),
        request(consumerPid=own, callbackAddress=f"https://[::1]/{m('loopback6')}"),
        request(consumerPid=own, callbackAddress=f"https://consumer.example/{m('long')}" + "a" * 2048),
        request(consumerPid=own, providerPid=m("initialpid")),
        {**request(consumerPid=own), "@type": m("type")},
    ):
        _expect(c, m, 400, "POST", f"{negotiations}/request", json=body, headers=own_header, own=own)
    for consumer_pid in (f"{m('spaced')} x", f"{m('control')}\n", f"{m('long')}" + "x" * 1024, f"\u00e9{m('latin')}"):
        _expect(
            c, m, 400, "POST", f"{negotiations}/request", json=request(consumerPid=consumer_pid), headers=own_header
        )
    _expect(
        c,
        m,
        400,
        "POST",
        f"{negotiations}/request",
        content=b'{"' + m("deep").encode() + b'": ' + b"[" * 100_000 + b"]" * 100_000 + b"}",
        headers={**own_header, "Content-Type": "application/json"},
    )
    _expect(
        c,
        m,
        413,
        "POST",
        f"{negotiations}/request",
        content=b'{"' + m("big").encode() + b'": "' + b"a" * (1024 * 1024) + b'"}',
        headers={**own_header, "Content-Type": "application/json"},
    )
    # The owner's negotiation: its own consumerPid is returned; its callback address and
    # members the protocol ignores never are.
    callback_host = m("callbackhost")
    callback_path = m("callbackpath")
    seen = _expect(
        c,
        m,
        201,
        "POST",
        f"{negotiations}/request?{m('qname')}={m('qvalue')}",
        json={
            **request(consumerPid=own, callbackAddress=f"https://{callback_host}.example/{callback_path}"),
            m("unknownkey"): m("unknown"),
        },
        headers={**own_header, "Host": f"{m('host')}.example"},
        own=own,
        own_shown=True,
    )
    assert not _echoed(seen, callback_host) and not _echoed(seen, callback_path)
    (pid,) = harness.provider.connector._state._negotiations
    harness.drain()
    _expect(
        c,
        m,
        200,
        "GET",
        f"{negotiations}/{pid}?{m('qname')}={m('qvalue')}",
        headers=own_header,
        own=own,
        own_shown=True,
    )
    for body in (
        _message(
            "ContractNegotiationEventMessage", providerPid=m("bodyprovider"), consumerPid=own, eventType="ACCEPTED"
        ),
        _message(
            "ContractNegotiationEventMessage", providerPid=pid, consumerPid=m("bodyconsumer"), eventType="ACCEPTED"
        ),
        _message("ContractNegotiationEventMessage", providerPid=pid, consumerPid=own, eventType=m("event")),
        {
            **_message("ContractNegotiationEventMessage", providerPid=pid, consumerPid=own, eventType="ACCEPTED"),
            m("unknownkey"): m("unknown"),
        },
        _message("ContractNegotiationEventMessage", providerPid=pid, consumerPid=own, eventType="ACCEPTED"),
    ):
        # Errors about the owner's own resolved process carry its stored identifiers, never the body's.
        _expect(
            c, m, 400, "POST", f"{negotiations}/{pid}/events", json=body, headers=own_header, own=own, own_shown=True
        )
    _expect(c, m, 405, "PUT", f"{negotiations}/{pid}", json={m("body"): 1}, headers=own_header, own=own, own_shown=True)
    _expect(c, m, 404, "GET", f"{negotiations}/{pid}/{m('sub')}", headers=own_header, own=own)
    # Another party, addressing the owner's process with the owner's own consumerPid, learns nothing.
    _expect(c, m, 404, "GET", f"{negotiations}/{pid}", headers=other_header, own=own)
    _expect(
        c,
        m,
        404,
        "POST",
        f"{negotiations}/{pid}/events",
        json=_message("ContractNegotiationEventMessage", providerPid=pid, consumerPid=own, eventType="ACCEPTED"),
        headers=other_header,
        own=own,
    )
    _expect(c, m, 404, "PUT", f"{negotiations}/{pid}", headers=other_header, own=own)
    _expect(c, m, 404, "GET", f"{negotiations}/{m('unknownpid')}", headers=own_header, own=own)
    _expect(c, m, 404, "GET", f"{negotiations}/{_encoded(m('encodedpid'))}", headers=own_header, own=own)
    _expect(c, m, 404, "GET", f"{negotiations}/{m('newline')}%0A", headers=own_header, own=own)
    _expect(c, m, 404, "GET", f"{negotiations}/{pid}%0A{m('tail')}", headers=own_header, own=own)
    # Verification and the transfer, which reuses the same own consumerPid in its own area.
    agreement = harness.callbacks[-1][1]["agreement"]
    assert isinstance(agreement, dict)
    _expect(
        c,
        m,
        200,
        "POST",
        f"{negotiations}/{pid}/agreement/verification",
        json=_message("ContractAgreementVerificationMessage", providerPid=pid, consumerPid=own),
        headers=own_header,
        own=own,
    )
    harness.drain()

    def transfer(**members: JsonValue) -> dict[str, JsonValue]:
        defaults: dict[str, JsonValue] = {
            "consumerPid": own,
            "callbackAddress": CALLBACK,
            "agreementId": str(agreement["@id"]),
            "format": CSV,
        }
        return _message("TransferRequestMessage", **{**defaults, **members})

    _expect(
        c,
        m,
        404,
        "POST",
        f"{transfers}/request",
        json=transfer(agreementId=m("agreement")),
        headers=own_header,
        own=own,
    )
    _expect(c, m, 404, "POST", f"{transfers}/request", json=transfer(), headers=other_header, own=own)
    _expect(c, m, 400, "POST", f"{transfers}/request", json=transfer(format=m("format")), headers=own_header, own=own)
    _expect(
        c,
        m,
        400,
        "POST",
        f"{transfers}/request",
        json=transfer(callbackAddress=f"https://127.0.0.1/{m('loopback')}"),
        headers=own_header,
        own=own,
    )
    _expect(
        c,
        m,
        400,
        "POST",
        f"{transfers}/request",
        json=transfer(dataAddress={"endpoint": m("address")}),
        headers=own_header,
        own=own,
    )
    seen = _expect(
        c,
        m,
        201,
        "POST",
        f"{transfers}/request",
        json=transfer(callbackAddress=f"https://{callback_host}.example/t"),
        headers=own_header,
        own=own,
        own_shown=True,
    )
    harness.drain()
    (transfer_pid,) = harness.provider.connector._state._transfers
    assert not _echoed(seen, callback_host)
    _expect(
        c,
        m,
        200,
        "GET",
        f"{transfers}/{transfer_pid}?{m('qname')}={m('qvalue')}",
        headers=own_header,
        own=own,
        own_shown=True,
    )
    _expect(
        c,
        m,
        400,
        "POST",
        f"{transfers}/{transfer_pid}/start",
        json=_message("TransferStartMessage", providerPid=transfer_pid, consumerPid=m("startpid")),
        headers=own_header,
        own=own,
        own_shown=True,
    )
    _expect(c, m, 404, "GET", f"{transfers}/{transfer_pid}", headers=other_header, own=own)
    _expect(c, m, 404, "GET", f"{transfers}/{m('unknownpid')}", headers=own_header, own=own)
    _expect(c, m, 405, "DELETE", f"{transfers}/{transfer_pid}", headers=own_header, own=own, own_shown=True)
    _expect(c, m, 405, "DELETE", f"{transfers}/request?{m('qname')}={m('qvalue')}", headers=own_header, own=own)
    _expect(
        c,
        m,
        413,
        "POST",
        f"{transfers}/{transfer_pid}/completion",
        content=b'{"' + m("big").encode() + b'": "' + b"a" * (1024 * 1024) + b'"}',
        headers={**own_header, "Content-Type": "application/json"},
        own=own,
    )
    # A consumer termination's code and reason are accepted and never returned.
    second_own = m("secondpid")
    m.issued.clear()
    second = harness.negotiate(owner, second_own, automatic=False)
    _expect(
        c,
        m,
        200,
        "POST",
        f"{negotiations}/{second}/termination",
        json=_message(
            "ContractNegotiationTerminationMessage",
            providerPid=second,
            consumerPid=second_own,
            code=m("code"),
            reason=[m("reason")],
        ),
        headers=own_header,
        own=own,
    )


def _ambient(m: _Markers) -> dict[str, str]:
    """Return request headers no response should reflect, each carrying its own marker."""
    return {
        "Origin": f"https://{m('origin')}.example",
        "Referer": f"https://{m('referer')}.example/{m('refererpath')}",
        "User-Agent": f"{m('useragent')}/1.0",
        "Cookie": f"{m('cookiename')}={m('cookievalue')}",
        "X-Forwarded-Host": f"{m('fwdhost')}.example",
        "X-Forwarded-Proto": m("fwdproto"),
        "X-Forwarded-Prefix": f"/{m('fwdprefix')}",
        "Forwarded": f'for="{m("fwdfor")}";host={m("fwdhostb")}.example;proto=https',
        "Expect": m("expect"),
    }


def test_ambient_request_headers_are_never_echoed_by_any_application(harness: Harness) -> None:
    m = _Markers()
    c = harness.client
    token, other = harness.token(), harness.token()
    message = _message("CatalogRequestMessage")
    cases: list[tuple[int, str, str, dict[str, Any]]] = [
        (200, "GET", "/.well-known/mc-dcat-ap-version", {}),
        (200, "GET", "/mc-dcat-ap/prototype/", {}),
        (404, "GET", "/mc-dcat-ap/prototype/x", {}),
        (200, "GET", "/files/dataset1.csv", {}),
        (206, "GET", "/files/dataset1.csv", {"headers": {"Range": "bytes=0-3"}}),
        (404, "GET", "/files/nothing.csv", {}),
        (405, "POST", "/files/dataset1.csv", {}),
        (200, "GET", "/.well-known/dspace-version", {}),
        (405, "POST", "/.well-known/dspace-version", {}),
        (200, "GET", "/dsp/.well-known/dspace-version", {}),
        (200, "POST", "/dsp/2025-1/catalog/request", {"json": message}),
        (200, "POST", "/mc-tier1/2025-1/catalog/request", {"json": message}),
        (405, "GET", "/mc-tier1/2025-1/catalog/request", {}),
        (200, "GET", f"/dsp/2025-1/catalog/datasets/{DATASET}", {}),
        (404, "GET", "/dsp/2025-1/nothing", {}),
        (200, "POST", "/mc-anonymous-session/", {}),
        (405, "GET", "/mc-anonymous-session/", {}),
        (401, "GET", "/dsp/2025-1/negotiations/x", {}),
        (404, "GET", "/dsp/2025-1/negotiations/x", {"headers": _bearer(token)}),
        (401, "GET", DATA_PATH, {}),
        (413, "POST", "/dsp/2025-1/catalog/request", {"content": b"x" * (1024 * 1024 + 1)}),
    ]
    for status, method, url, kwargs in cases:
        extra = dict(kwargs)
        headers = {**_ambient(m), **extra.pop("headers", {})}
        _expect(c, m, status, method, url, headers=headers, **extra)
    own = m("ownpid")
    m.issued.clear()
    seen = _expect(
        c,
        m,
        201,
        "POST",
        "/dsp/2025-1/negotiations/request",
        json=_message("ContractRequestMessage", consumerPid=own, callbackAddress=CALLBACK, offer=OFFER),
        headers={**_ambient(m), **_bearer(token)},
        own=own,
        own_shown=True,
    )
    assert seen.body
    (pid,) = harness.provider.connector._state._negotiations
    harness.drain()
    path = f"/dsp/2025-1/negotiations/{pid}"
    _expect(c, m, 200, "GET", path, headers={**_ambient(m), **_bearer(token)}, own=own, own_shown=True)
    _expect(c, m, 404, "GET", path, headers={**_ambient(m), **_bearer(other)}, own=own)
    _expect(c, m, 405, "PUT", path, headers={**_ambient(m), **_bearer(token)}, own=own, own_shown=True)


def test_data_plane_responses_never_echo_the_request(harness: Harness) -> None:
    m = _Markers()
    c = harness.client
    token = harness.token()
    _pid, agreement = harness.finalize(token, "n-p1", offer=OFFER4)
    response = harness.transfer(token, agreement, "p1")
    assert response.status_code == 201, response.text
    credential = _credential(harness, "p1")
    _expect(c, m, 401, "GET", f"/dsp/data/{m('file')}")
    _expect(c, m, 401, "GET", f"/dsp/data/{m('file')}", headers={"Authorization": f"Bearer {m('credential')}"})
    _expect(c, m, 401, "GET", f"/dsp/data/{m('file')}", headers={"Authorization": f"Bearer {credential}"})
    _expect(c, m, 401, "GET", f"/dsp/data/{_encoded(m('fileenc'))}", headers={"Authorization": f"Bearer {credential}"})
    _expect(c, m, 401, "GET", DATA_PATH, headers={"Authorization": f"Bearer {m('credential')}"})
    _expect(c, m, 401, "GET", DATA_PATH, headers={"Authorization": f"{m('scheme')} {m('credential')}"})
    _expect(c, m, 400, "GET", DATA_PATH, headers={"Authorization": "Bearer "})
    _expect(
        c,
        m,
        400,
        "GET",
        DATA_PATH,
        headers=[("Authorization", f"Bearer {m('one')}"), ("Authorization", f"Bearer {m('two')}")],
    )
    _expect(c, m, 405, "POST", f"{DATA_PATH}?{m('qname')}={m('qvalue')}", content=m("body").encode())
    _expect(c, m, 404, "GET", f"/dsp/data%0A{m('newline')}")
    _expect(c, m, 401, "GET", f"{DATA_PATH}/", headers={"Host": f"{m('host')}.example"})
    _expect(
        c,
        m,
        200,
        "GET",
        f"{DATA_PATH}?{m('qname')}={m('qvalue')}",
        headers={
            "Authorization": f"Bearer {credential}",
            "Host": f"{m('host')}.example",
            "Accept": f"application/{m('accept')}",
            "Range": f"bytes={m('range')}",
            "If-None-Match": f'"{m("etag")}"',
            **_ambient(m),
        },
    )
