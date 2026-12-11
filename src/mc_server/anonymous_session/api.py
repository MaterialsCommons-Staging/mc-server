"""Serve the anonymous-session token endpoint."""

from httk.serve.http import ServeApp
from starlette.applications import Starlette
from starlette.exceptions import HTTPException
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Route

from .tokens import AnonymousSessions

_NO_STORE = {"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"}


def create_anonymous_session_app(sessions: AnonymousSessions) -> ServeApp:
    """Create the application that issues anonymous-session tokens.

    ``POST`` returns ``200`` with ``{"access_token", "token_type": "Bearer",
    "expires_in"}`` as ``application/json``; the request body is ignored. The
    field names are those of an OAuth 2.0 token response, but this is not an
    OAuth 2.0 token endpoint. Any other method answers ``405`` with ``Allow:
    POST``, an unexpected failure ``500`` with no detail. Every response carries
    ``Cache-Control: no-store``, and every error a JSON ``{"error"}`` object.

    The application answers at whatever path it receives, so the caller places it
    at exactly one path, for example as the endpoint of an exact-path Starlette
    ``Route``.

    :param sessions: Token issuer whose tokens are handed out.
    :return: Application serving the token endpoint.
    :raises TypeError: If ``sessions`` is not [``AnonymousSessions``][mc_server.anonymous_session.tokens.AnonymousSessions].
    """
    if not isinstance(sessions, AnonymousSessions):
        raise TypeError("sessions must be AnonymousSessions")

    async def issue(_request: Request) -> Response:
        document = {
            "access_token": sessions.issue(),
            "token_type": "Bearer",
            "expires_in": sessions.lifetime_seconds,
        }
        return JSONResponse(document, headers=_NO_STORE)

    async def internal_error(_request: Request, _error: Exception) -> Response:
        return JSONResponse({"error": "internal_error"}, status_code=500, headers=_NO_STORE)

    async def not_found(_request: Request, _error: Exception) -> Response:
        # Reachable on its own: the route's ".*" does not match a decoded newline.
        return JSONResponse({"error": "not_found"}, status_code=404, headers=_NO_STORE)

    async def method_not_allowed(_request: Request, error: Exception) -> Response:
        headers = dict(error.headers or {}) if isinstance(error, HTTPException) else {}
        return JSONResponse(
            {"error": "method_not_allowed"},
            status_code=405,
            headers={**headers, "Allow": "POST", **_NO_STORE},
        )

    app = Starlette(
        routes=[Route("/{path:path}", issue, methods=["POST"])],
        exception_handlers={404: not_found, 405: method_not_allowed, Exception: internal_error},
    )
    app.router.redirect_slashes = False
    return app


__all__ = ["create_anonymous_session_app"]
