"""Serve the anonymous-session token endpoint from its packaged OpenAPI contract."""

from collections.abc import Mapping

from httk.serve.http import ServeApp
from httk.serve.http.openapi import (
    OpenAPIContract,
    OpenAPIRequestError,
    OpenAPIResponse,
    create_openapi_app,
)
from starlette.exceptions import HTTPException
from starlette.requests import Request
from starlette.responses import JSONResponse, Response

from mc_server.boundary import RequestBoundary
from mc_server.limits import Limits, resolve_limits

from .tokens import ANONYMOUS_SESSION_VERSION, AnonymousSessions

_PACKAGE = "mc_server.anonymous_session"
_NO_STORE = {"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"}
_DISCOVERY_HEADERS = {"Cache-Control": "public, max-age=60", "X-Content-Type-Options": "nosniff"}

SESSION_ENDPOINT_PATH = "/mc-anonymous-session"
"""The origin-relative path of this implementation's token endpoint."""

SESSION_DISCOVERY_PATH = "/.well-known/mc-anonymous-session-version"
"""The well-known path of the document listing the served versions and their token endpoints."""

_ERROR_CODES = {
    400: "invalid_request",
    404: "not_found",
    405: "method_not_allowed",
    413: "content_too_large",
    500: "internal_error",
}


def session_contract() -> OpenAPIContract:
    """Return the cached contract of the session endpoint, with its schemas.

    The contract (``openapi.yaml``) and its JSON Schemas (``schemas/``) ship
    as package data: ``GET /.well-known/mc-anonymous-session-version`` lists
    the served versions with their token endpoints, and
    ``POST /mc-anonymous-session`` returns the token response.

    :return: Contract parsed exclusively from package data, cached after the first call.
    """
    return OpenAPIContract.from_package(_PACKAGE, contract=("openapi.yaml",), schemas=("schemas",))


def session_error_response(status: int, headers: dict[str, str] | None = None) -> Response:
    """Return the fixed ``{"error"}`` object of a failure, never cached.

    The session application's request boundary answers in it too.

    :param status: ``400``, ``404``, ``405``, ``413`` or ``500``.
    :param headers: Further response headers, such as ``Allow``.
    :return: The error response.
    """
    return JSONResponse({"error": _ERROR_CODES[status]}, status_code=status, headers={**(headers or {}), **_NO_STORE})


def create_anonymous_session_app(
    sessions: AnonymousSessions, *, limits: Limits | Mapping[str, int] | None = None
) -> ServeApp:
    """Create the application serving the anonymous-session protocol.

    Routes, methods, statuses and the response schemas come from the packaged
    contract (see [``session_contract``][mc_server.anonymous_session.api.session_contract]),
    and every response is checked against its schema before it is sent:

    - ``GET /.well-known/mc-anonymous-session-version`` lists version ``1``
      with its token endpoint's path, ``/mc-anonymous-session``.
    - ``POST /mc-anonymous-session`` returns ``200`` with ``{"access_token",
      "token_type": "Bearer", "expires_in"}`` as ``application/json`` and
      ``Cache-Control: no-store``; the request body is never read. The field
      names are those of an OAuth 2.0 token response, but this is not an OAuth
      2.0 token endpoint.

    A method a path does not offer answers ``405`` with its ``Allow``, any
    other path ``404``, and an unexpected failure ``500`` with no detail, each
    a never-cached JSON ``{"error"}`` object with a fixed code (see
    [``session_error_response``][mc_server.anonymous_session.api.session_error_response]),
    except that a decoded path holding a control character gets
    *httk-serve*'s plain ``404`` before routing. The application's request
    boundary (see [``RequestBoundary``][mc_server.boundary.RequestBoundary])
    answers a malformed ``Content-Length`` ``400`` and a body over
    ``request_body_bytes`` ``413`` with the error object, although the body is
    never read. Paths are relative to the origin: serve the application at the
    origin root, for example with [``create_origin_app``][mc_server.origin.create_origin_app].

    :param sessions: Token issuer whose tokens are handed out.
    :param limits: Partial [``Limits``][mc_server.limits.Limits]; only
        ``request_body_bytes`` applies.
    :return: Application serving the token endpoint.
    :raises TypeError: If ``sessions`` is not [``AnonymousSessions``][mc_server.anonymous_session.tokens.AnonymousSessions],
        or a limit is not an ``int``.
    :raises ValueError: If ``limits`` names an unknown limit or a non-positive value.
    """
    if not isinstance(sessions, AnonymousSessions):
        raise TypeError("sessions must be AnonymousSessions")
    request_body_bytes = resolve_limits(limits)["request_body_bytes"]

    def version_discovery() -> OpenAPIResponse:
        entry = {"version": ANONYMOUS_SESSION_VERSION, "path": SESSION_ENDPOINT_PATH}
        return OpenAPIResponse(body={"protocolVersions": [entry]}, headers=_DISCOVERY_HEADERS)

    def issue_session() -> OpenAPIResponse:
        document = {
            "access_token": sessions.issue(),
            "token_type": "Bearer",
            "expires_in": sessions.lifetime_seconds,
        }
        return OpenAPIResponse(body=document, headers=_NO_STORE)

    def request_error(_error: OpenAPIRequestError) -> OpenAPIResponse:
        # The operation declares no parameters and no body, so the adapter has nothing to refuse.
        return OpenAPIResponse(status=400, body={"error": "invalid_request"}, headers=_NO_STORE)

    async def internal_error(_request: Request, _error: Exception) -> Response:
        return session_error_response(500)

    async def not_found(_request: Request, _error: Exception) -> Response:
        return session_error_response(404)

    async def method_not_allowed(_request: Request, error: Exception) -> Response:
        # The router names the methods the path offers in Allow.
        return session_error_response(405, dict(error.headers or {}) if isinstance(error, HTTPException) else {})

    app = create_openapi_app(
        session_contract(),
        {"version_discovery": version_discovery, "issue_session": issue_session},
        request_error_handler=request_error,
    )
    app.add_exception_handler(404, not_found)
    app.add_exception_handler(405, method_not_allowed)
    app.add_exception_handler(Exception, internal_error)
    app.add_middleware(
        RequestBoundary,
        request_body_bytes=request_body_bytes,
        error_response=lambda _path, status, _reason: session_error_response(status),
    )
    return app


__all__ = [
    "SESSION_DISCOVERY_PATH",
    "SESSION_ENDPOINT_PATH",
    "create_anonymous_session_app",
    "session_contract",
    "session_error_response",
]
