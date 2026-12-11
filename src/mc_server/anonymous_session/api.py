"""Serve the anonymous-session token endpoint from its packaged OpenAPI contract."""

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

from .tokens import AnonymousSessions

_PACKAGE = "mc_server.anonymous_session"
_NO_STORE = {"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"}


def session_contract() -> OpenAPIContract:
    """Return the cached contract of the session endpoint, with its schemas.

    The contract (``openapi.yaml``) and its two JSON Schemas (``schemas/``)
    ship as package data: ``POST /session``, relative to the DSP
    version-discovery root, returns the token response.

    :return: Contract parsed exclusively from package data, cached after the first call.
    """
    return OpenAPIContract.from_package(_PACKAGE, contract=("openapi.yaml",), schemas=("schemas",))


def _error_response(status: int, code: str, headers: dict[str, str] | None = None) -> Response:
    """Return the fixed ``{"error"}`` object of a failure, never cached."""
    return JSONResponse({"error": code}, status_code=status, headers={**(headers or {}), **_NO_STORE})


def create_anonymous_session_app(sessions: AnonymousSessions) -> ServeApp:
    """Create the application that issues anonymous-session tokens.

    Routes, methods, statuses and the response schemas come from the packaged
    contract (see [``session_contract``][mc_server.anonymous_session.api.session_contract]),
    and every token response is checked against its schema before it is sent.
    ``POST /session`` returns ``200`` with ``{"access_token", "token_type":
    "Bearer", "expires_in"}`` as ``application/json``; the request body is never
    read. The field names are those of an OAuth 2.0 token response, but this is
    not an OAuth 2.0 token endpoint. Any other method answers ``405`` with
    ``Allow: POST``, any other path ``404``, and an unexpected failure ``500``
    with no detail. Every response carries ``Cache-Control: no-store``, and
    every error a JSON ``{"error"}`` object with a fixed code, except that a
    decoded path holding a control character gets *httk-serve*'s plain ``404``
    before routing (the composed server's request boundary answers that path
    with the error object first).

    The path is relative to the application's ``root_path``: placed with the
    DSP version-discovery root ``<root>`` as its ``root_path``, it answers at
    ``<root>/session``.

    :param sessions: Token issuer whose tokens are handed out.
    :return: Application serving the token endpoint.
    :raises TypeError: If ``sessions`` is not [``AnonymousSessions``][mc_server.anonymous_session.tokens.AnonymousSessions].
    """
    if not isinstance(sessions, AnonymousSessions):
        raise TypeError("sessions must be AnonymousSessions")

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
        return _error_response(500, "internal_error")

    async def not_found(_request: Request, _error: Exception) -> Response:
        return _error_response(404, "not_found")

    async def method_not_allowed(_request: Request, error: Exception) -> Response:
        headers = dict(error.headers or {}) if isinstance(error, HTTPException) else {}
        return _error_response(405, "method_not_allowed", {**headers, "Allow": "POST"})

    app = create_openapi_app(
        session_contract(),
        {"issue_session": issue_session},
        request_error_handler=request_error,
    )
    app.add_exception_handler(404, not_found)
    app.add_exception_handler(405, method_not_allowed)
    app.add_exception_handler(Exception, internal_error)
    return app


__all__ = ["create_anonymous_session_app", "session_contract"]
