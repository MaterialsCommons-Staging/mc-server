"""Checks for the anonymous-session token package and its endpoint."""

import base64
import os
import subprocess
import sys
from datetime import UTC, datetime, timedelta
from uuid import UUID

import pytest
from prototype_app import create_prototype_app
from starlette.testclient import TestClient

from mc_server.anonymous_session import (
    ANONYMOUS_SESSION_PROTOCOL,
    ANONYMOUS_SESSION_VERSION,
    SESSION_DISCOVERY_PATH,
    AnonymousSessions,
    SessionChallenge,
    SessionIdentity,
    create_anonymous_session_app,
    create_anonymous_session_discovery_app,
    session_contract,
)

ENDPOINT = "/mc-anonymous-session/"
"""Where the prototype serves the token endpoint."""

KEY = bytes(range(32))
START = datetime(2026, 12, 1, 12, 0, 0, 300000, tzinfo=UTC)


class Clock:
    """A settable aware clock."""

    def __init__(self, now: datetime = START) -> None:
        self.now = now

    def __call__(self) -> datetime:
        return self.now


def _sessions(clock: Clock | None = None, **options: object) -> AnonymousSessions:
    return AnonymousSessions(key=KEY, clock=clock or Clock(), **options)  # type: ignore[arg-type]


def _decode(token: str) -> bytes:
    return base64.urlsafe_b64decode(token + "=")


def _encode(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def test_issued_token_authenticates_to_its_session_identifier() -> None:
    sessions = _sessions()
    token = sessions.issue()
    assert len(token) == 75
    assert set(token) <= set("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_")
    raw = _decode(token)
    assert len(raw) == 56
    identity = sessions.authenticate(f"Bearer {token}")
    assert identity is not None
    assert identity == SessionIdentity(
        f"urn:uuid:{UUID(bytes=raw[:16])}",
        datetime.fromtimestamp(int.from_bytes(raw[16:24], "big"), UTC),
    )
    assert identity.expires_at == datetime.fromtimestamp(int(START.timestamp()) + 1 + 86400, UTC)
    assert sessions.authenticate(f"bearer {token}") == identity
    assert sessions.authenticate(f"BEARER   {token}") == identity
    other = sessions.issue()
    assert sessions.authenticate(f"Bearer {other}") not in {None, identity}
    assert sessions.auth == {"protocol": ANONYMOUS_SESSION_PROTOCOL, "version": ANONYMOUS_SESSION_VERSION}
    assert ANONYMOUS_SESSION_PROTOCOL == "tag:materialscommons.eu,2026:dsp/prototype-anonymous-session"
    assert sessions.lifetime_seconds == 86400


def _flip(token: str, byte: int) -> str:
    raw = bytearray(_decode(token))
    raw[byte] ^= 0x01
    return _encode(bytes(raw))


def _rejected_values(token: str) -> list[object]:
    last = token[-1]
    # The final character carries two unused low bits; setting one is a non-canonical encoding.
    non_canonical = (
        token[:-1]
        + "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_"[
            "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_".index(last) | 1
        ]
    )
    assert non_canonical != token and _decode(non_canonical) == _decode(token)
    return [
        None,
        "",
        b"Bearer " + token.encode(),
        token,
        f"Basic {token}",
        "Bearer",
        "Bearer ",
        f"Bearer{token}",
        f" Bearer {token}",
        f"Bearer {token} ",
        f"Bearer {token}\n",
        f"Bearer\t{token}",
        f"Bearer {token} {token}",
        f"Bearer {token}, Bearer {token}",
        f"Bearer {token}=",
        f"Bearer {non_canonical}",
        f"Bearer {token[:-1]}",
        f"Bearer {token}A",
        f"Bearer {token * 2}",
        f"Bearer {token[:-1]}é",
        f"Bearer {token[:-1]}+",
        f"Bearer {token[:-1]}/",
        f"Bearer {_flip(token, 0)}",
        f"Bearer {_flip(token, 20)}",
        f"Bearer {_flip(token, 55)}",
        f"Bearer {AnonymousSessions(key=bytes(32), clock=Clock()).issue()}",
    ]


def test_authenticate_rejects_everything_but_one_canonical_valid_token() -> None:
    sessions = _sessions()
    token = sessions.issue()
    for value in _rejected_values(token):
        assert sessions.authenticate(value) is None, value  # type: ignore[arg-type]


def _challenge(status: int, code: str, reason: str) -> SessionChallenge:
    return SessionChallenge(
        status,
        f'Bearer realm="tag:materialscommons.eu,2026:dsp/prototype-anonymous-session", error="{code}", error_description="{reason}"',
        code,
        reason,
    )


def test_challenge_follows_rfc6750_and_names_expiry_only_for_a_genuine_token() -> None:
    clock = Clock()
    sessions = _sessions(clock)
    token = sessions.issue()
    other = AnonymousSessions(key=bytes(range(1, 33)), clock=clock).issue()
    required = SessionChallenge(
        401,
        'Bearer realm="tag:materialscommons.eu,2026:dsp/prototype-anonymous-session"',
        "authentication-required",
        "authenticate with Authorization: Bearer <anonymous-session token>",
    )
    invalid = _challenge(401, "invalid_token", "the access token is not a valid anonymous-session token")
    empty = _challenge(400, "invalid_request", "the Bearer credential holds no token")
    duplicated = _challenge(400, "invalid_request", "send exactly one Authorization field")
    for authorizations, expected in (
        ((), required),
        (("",), required),
        ((token,), required),
        ((f"Basic {token}",), required),
        ((f"Bearerx {token}",), required),
        (("Bearer",), empty),
        (("Bearer ",), empty),
        (("bearer \t ",), empty),
        ((f"BEARER {token}x",), invalid),
        ((f"Bearer\t{token}",), invalid),
        ((f"Bearer {other}",), invalid),
        ((f"Bearer {token}é",), invalid),
        ((f"Bearer {token}", f"Bearer {token}"), duplicated),
        (("", ""), duplicated),
    ):
        assert sessions.challenge(authorizations) == expected, authorizations
    clock.now = sessions.authenticate(f"Bearer {token}").expires_at  # type: ignore[union-attr]
    assert sessions.challenge((f"Bearer {token}",)) == _challenge(
        401, "invalid_token", "the access token expired; obtain a new session"
    )
    assert sessions.challenge((f"Bearer {other}",)) == invalid


def test_expiry_is_at_least_the_advertised_lifetime_and_exclusive() -> None:
    clock = Clock()
    sessions = _sessions(clock, lifetime=timedelta(seconds=10))
    assert sessions.lifetime_seconds == 10
    token = sessions.issue()
    expiry = int.from_bytes(_decode(token)[16:24], "big")
    assert expiry == int(START.timestamp()) + 1 + 10
    clock.now = START + timedelta(seconds=10)
    assert sessions.authenticate(f"Bearer {token}") is not None
    clock.now = datetime.fromtimestamp(expiry, UTC) - timedelta(microseconds=1)
    assert sessions.authenticate(f"Bearer {token}") is not None
    clock.now = datetime.fromtimestamp(expiry, UTC)
    assert sessions.authenticate(f"Bearer {token}") is None
    clock.now = datetime.fromtimestamp(expiry + 1, UTC)
    assert sessions.authenticate(f"Bearer {token}") is None


@pytest.mark.parametrize(
    ("options", "error"),
    [
        ({"key": KEY[:31]}, ValueError),
        ({"key": b""}, ValueError),
        ({"key": "k" * 32}, TypeError),
        ({"lifetime": timedelta(0)}, ValueError),
        ({"lifetime": timedelta(seconds=-1)}, ValueError),
        ({"lifetime": timedelta(seconds=1, microseconds=500)}, ValueError),
        ({"lifetime": timedelta(milliseconds=500)}, ValueError),
        ({"lifetime": timedelta(days=366, seconds=1)}, ValueError),
        ({"lifetime": 3600}, TypeError),
        ({"clock": "now"}, TypeError),
    ],
)
def test_constructor_validates_key_lifetime_and_clock(options: dict[str, object], error: type[Exception]) -> None:
    with pytest.raises(error):
        AnonymousSessions(**options)  # type: ignore[arg-type]


def test_accepted_bounds_and_aware_clock() -> None:
    assert AnonymousSessions(lifetime=timedelta(seconds=1)).lifetime_seconds == 1
    assert AnonymousSessions(lifetime=timedelta(days=366)).lifetime_seconds == 366 * 86400
    assert AnonymousSessions(key=bytes(64)).authenticate(f"Bearer {AnonymousSessions(key=bytes(64)).issue()}")
    with pytest.raises(ValueError, match="aware"):
        AnonymousSessions(clock=lambda: START.replace(tzinfo=None))
    clock = Clock()
    turns_naive = AnonymousSessions(clock=clock)
    token = turns_naive.issue()
    clock.now = START.replace(tzinfo=None)
    with pytest.raises(ValueError, match="aware"):
        turns_naive.issue()
    with pytest.raises(ValueError, match="aware"):
        turns_naive.authenticate(f"Bearer {token}")
    # The default key is random per issuer, so tokens never cross issuers.
    assert AnonymousSessions().authenticate(f"Bearer {AnonymousSessions().issue()}") is None


def test_session_endpoint_issues_tokens_through_the_composed_app() -> None:
    sessions = _sessions()
    app = create_prototype_app("https://provider.example", sessions=sessions)
    assert app.state.sessions is sessions
    with TestClient(app, follow_redirects=False) as client:
        response = client.post(ENDPOINT, content=b"ignored, not parsed")
        assert response.status_code == 200
        assert response.headers["content-type"] == "application/json"
        assert response.headers["cache-control"] == "no-store"
        assert "pragma" not in response.headers
        document = response.json()
        assert set(document) == {"access_token", "token_type", "expires_in"}
        assert document["token_type"] == "Bearer"
        assert document["expires_in"] == 86400
        assert sessions.authenticate(f"Bearer {document['access_token']}") is not None
        for method in ("GET", "PUT", "DELETE"):
            refused = client.request(method, ENDPOINT)
            assert refused.status_code == 405
            assert refused.headers["content-type"] == "application/json"
            assert refused.headers["allow"] == "POST"
            assert refused.headers["cache-control"] == "no-store"
            assert refused.json() == {"error": "method_not_allowed"}
        # The bare mount path redirects, keeping the method, to the endpoint; nothing else issues a token.
        bare = client.post("/mc-anonymous-session")
        assert (bare.status_code, bare.headers["location"]) == (307, ENDPOINT)
        for path in ("/mc-anonymous-session//", "/mc-anonymous-session/x"):
            other = client.post(path)
            assert other.status_code == 404, path
            assert "access_token" not in other.text
        # A route pattern's "$" also matches before a final newline; the boundary refuses it before routing.
        for path in ("/mc-anonymous-session%0A", "/mc-anonymous-session/%0A"):
            newline = client.post(path)
            assert newline.status_code == 404, path
            assert "access_token" not in newline.text
        discovery = client.get(SESSION_DISCOVERY_PATH)
        assert discovery.json() == {"protocolVersions": [{"version": "1", "path": ENDPOINT}]}
        assert discovery.headers["cache-control"] == "public, max-age=60"
        not_get = client.post(SESSION_DISCOVERY_PATH)
        assert not_get.status_code == 405
        assert set(not_get.headers["allow"].split(", ")) == {"GET", "HEAD"}
        assert not_get.json() == {"error": "method_not_allowed"}
        # The DSP provider's entry names the protocol and version the well-known document serves.
        [provider] = client.get("/.well-known/dspace-version").json()["protocolVersions"]
        assert provider["auth"] == {"protocol": ANONYMOUS_SESSION_PROTOCOL, "version": "1"}


def test_session_app_answers_unexpected_failures_with_a_json_internal_error() -> None:
    clock = Clock()
    app = create_anonymous_session_app(_sessions(clock))
    clock.now = START.replace(tzinfo=None)
    with TestClient(app, raise_server_exceptions=False) as client:
        response = client.post("/")
        assert response.status_code == 500
        assert response.headers["content-type"] == "application/json"
        assert response.headers["cache-control"] == "no-store"
        assert response.json() == {"error": "internal_error"}


def test_standalone_session_apps_serve_their_mount_relative_paths_and_nothing_else() -> None:
    """The token endpoint answers the root of its mount, and its discovery ``/mc-anonymous-session-version``."""
    with TestClient(create_anonymous_session_app(_sessions())) as client:
        assert client.post("/").status_code == 200
        wrong_method = client.get("/")
        assert wrong_method.status_code == 405
        assert wrong_method.headers["allow"] == "POST"
        assert wrong_method.json() == {"error": "method_not_allowed"}
        for path in ("/mc-anonymous-session", "/mc-anonymous-session-version", "/session", "/dsp/session"):
            unrouted = client.post(path)
            assert unrouted.status_code == 404, path
            assert unrouted.headers["cache-control"] == "no-store"
            assert unrouted.json() == {"error": "not_found"}
        # httk-serve's guard answers a control character before routing; composed, the boundary answers first.
        assert client.post("/a%0Ab").status_code == 404
    with TestClient(create_anonymous_session_discovery_app("/tokens/")) as client:
        assert client.get("/mc-anonymous-session-version").json() == {
            "protocolVersions": [{"version": "1", "path": "/tokens/"}]
        }
        assert client.head("/mc-anonymous-session-version").content == b""
        for path in ("/", SESSION_DISCOVERY_PATH):
            unrouted = client.get(path)
            assert (unrouted.status_code, unrouted.json()) == (404, {"error": "not_found"}), path
    with pytest.raises(TypeError):
        create_anonymous_session_app(object())  # type: ignore[arg-type]
    with pytest.raises(TypeError):
        create_anonymous_session_discovery_app(None)  # type: ignore[arg-type]
    for path in ("", "tokens/", "/a?b", "/a#b", "/a b", "/a\n", "/\u00e9"):
        with pytest.raises(ValueError, match="endpoint_path"):
            create_anonymous_session_discovery_app(path.encode().decode("unicode_escape"))


def test_the_contract_declares_the_endpoint_and_its_schemas() -> None:
    contract = session_contract()
    document = contract.document()
    # Each path is relative to its application's mount: /.well-known, and the token endpoint's own.
    assert list(document["paths"]) == ["/mc-anonymous-session-version", "/"]
    assert "/.well-known" + next(iter(document["paths"])) == SESSION_DISCOVERY_PATH
    assert list(document["paths"]["/mc-anonymous-session-version"]) == ["get"]
    assert list(document["paths"]["/"]) == ["post"]
    operation = document["paths"]["/"]["post"]
    assert "requestBody" not in operation
    assert set(operation["responses"]) == {"200", "400", "413", "500"}
    with TestClient(create_prototype_app("https://provider.example")) as client:
        issued = client.post(ENDPOINT).json()
        refused = client.get(ENDPOINT).json()
        versions = client.get(SESSION_DISCOVERY_PATH).json()
    contract.validate("tag:materialscommons.eu,2026:dsp/prototype-anonymous-session/schema/version", versions)
    # The well-known document points at the token endpoint.
    assert [entry["path"] for entry in versions["protocolVersions"]] == [ENDPOINT]
    token_schema = "tag:materialscommons.eu,2026:dsp/prototype-anonymous-session/schema/token-response"
    error_schema = "tag:materialscommons.eu,2026:dsp/prototype-anonymous-session/schema/error"
    contract.validate(token_schema, issued)
    contract.validate(error_schema, refused)
    # Every error code the boundary or the application can answer is in the schema.
    for code in ("invalid_request", "not_found", "method_not_allowed", "content_too_large", "internal_error"):
        contract.validate(error_schema, {"error": code})


def test_a_token_response_breaking_its_schema_is_never_sent() -> None:
    """The adapter checks each response against the contract: a malformed token becomes a bare internal error."""

    class Broken(AnonymousSessions):
        def issue(self) -> str:
            return "not base64url!"

    with TestClient(create_anonymous_session_app(Broken(key=KEY)), raise_server_exceptions=False) as client:
        response = client.post("/")
    assert response.status_code == 500
    assert response.json() == {"error": "internal_error"}
    assert "not base64url" not in response.text


def _loaded_after_import(package: str) -> set[str]:
    """Return the ``mc_server`` modules a fresh interpreter has loaded after importing ``package``."""
    script = f"import sys, {package}; print('\\n'.join(name for name in sys.modules if name.startswith('mc_server')))"
    result = subprocess.run(
        [sys.executable, "-c", script],
        capture_output=True,
        check=True,
        env={**os.environ, "PYTHONPATH": os.pathsep.join(sys.path)},
        text=True,
    )
    return set(result.stdout.split())


def test_session_package_and_tier2_never_import_each_other() -> None:
    """Tier 2 knows only the structural authenticator interface; sessions know nothing of DSP."""
    sessions = _loaded_after_import("mc_server.anonymous_session")
    assert "mc_server.anonymous_session" in sessions
    assert not {name for name in sessions if name.startswith(("mc_server.tier1", "mc_server.tier2"))}
    tier2 = _loaded_after_import("mc_server.tier2")
    assert "mc_server.tier2.provider" in tier2
    assert not {name for name in tier2 if name.startswith("mc_server.anonymous_session")}


@pytest.mark.parametrize("package", ["mc_server", "mc_server.well_known", "mc_server.tier0", "mc_server.tier1"])
def test_no_other_package_imports_the_session_package(package: str) -> None:
    """Tier 2 takes whatever authenticator it is given; only a startup file connects the two."""
    loaded = _loaded_after_import(package)
    assert package in loaded
    assert not {name for name in loaded if name.startswith("mc_server.anonymous_session")}
