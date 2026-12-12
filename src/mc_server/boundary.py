"""The request boundary at the composition root: control characters and request body size.

[``RequestBoundary``][mc_server.boundary.RequestBoundary] is a pure ASGI
middleware that wraps the whole composed application, so it holds whatever the
*httk-serve* release underneath does. Every answer it gives itself is fixed
server text: a DSP error document of the path's area under the DSP roots, the
answer of an endpoint's own error format at its exact path, and a plain-text
response elsewhere.
"""

import logging
import re
from collections.abc import Callable, Mapping, Sequence

from starlette.responses import JSONResponse, PlainTextResponse, Response
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from mc_server.tier1 import route_error_document
from mc_server.tier1.errors import BODY_TOO_LARGE, classify_route

_CONTROL_CHARACTER = re.compile(r"[\x00-\x1f\x7f]")
"""A C0 control character (U+0000 to U+001F) or DEL (U+007F)."""

_CONTENT_LENGTH = re.compile(rb"[0-9]{1,20}")
"""A ``Content-Length`` value: decimal digits only, without sign, space or separator."""

_MALFORMED_LENGTH = "Content-Length must be a decimal byte count"

_PLAIN = {
    400: "Bad Request",
    404: "Not Found",
    413: "Content Too Large",
}
"""The fixed plain-text bodies of the boundary's answers outside the DSP roots."""

_LOGGER = logging.getLogger(__name__)


class _BodyTooLarge(Exception):
    """Abort the downstream application once the request body has exceeded the limit."""


def _route_path(path: str, root_path: str) -> str:
    """Return the request path relative to the application's mount point, as routing sees it."""
    if root_path and (path == root_path or path.startswith(root_path + "/")):
        return path[len(root_path) :]
    return path


class RequestBoundary:
    """Bound every HTTP request at the composition root before any application sees it.

    - A decoded ``path`` or ``root_path`` holding a C0 control character
      (U+0000 to U+001F) or DEL answers ``404`` before routing. Starlette
      route patterns end in ``$``, which also matches before a final newline,
      so such paths could otherwise reach a route under a name that is not the
      route's.
    - A ``Content-Length`` must be one field of decimal digits only; anything
      else answers ``400``. A declared length over ``request_body_bytes``
      answers ``413`` before anything is read.
    - The body is counted chunk by chunk as the application receives it, so a
      chunked body is bounded too: once the count exceeds
      ``request_body_bytes``, the application's next receive fails, everything
      it sends from then on is dropped (an inner ``500`` included), and the
      boundary answers ``413`` itself, unless a response had already started,
      in which case that response ends truncated.
    - Once the client has disconnected, nothing reaches it: everything the
      application sends from then on is dropped, and whatever it raises is
      dropped too, logged at ``DEBUG`` only.

    At an endpoint path with an error format of its own (``error_responses``,
    exact paths) the answer is that endpoint's response for the status. Under
    a DSP root (``dsp_roots``, the mount paths of DSP applications) the
    answer is the DSP error document of the path's area: the uniform not-found
    document for a ``404``, and otherwise an ``invalid-message`` error, with
    empty process identifiers and ``Cache-Control: no-store`` in the
    negotiation and transfer areas, and a ``CatalogError`` elsewhere. Any other
    path gets a fixed plain-text answer. Nothing taken from the request is
    carried. WebSocket and lifespan scopes pass through unchanged.

    :param app: The composed ASGI application.
    :param request_body_bytes: Largest accepted request body, in bytes (the
        ``request_body_bytes`` limit).
    :param dsp_roots: Mount paths of the DSP applications, such as ``/dsp`` and
        ``/mc-tier1``; a path belongs to the longest root it lies under.
    :param error_responses: Exact paths of endpoints with an error format of
        their own, each with a function building its fixed answer to a status
        (``400``, ``404`` or ``413``); they take precedence over the DSP roots.
    :raises TypeError: If ``request_body_bytes`` is not an ``int``, or an
        ``error_responses`` value is not callable.
    :raises ValueError: If ``request_body_bytes`` is not positive, or a root or
        path is not a canonical absolute path.
    """

    def __init__(
        self,
        app: ASGIApp,
        *,
        request_body_bytes: int,
        dsp_roots: Sequence[str] = (),
        error_responses: Mapping[str, Callable[[int], Response]] | None = None,
    ) -> None:
        if type(request_body_bytes) is not int:
            raise TypeError("request_body_bytes must be an int")
        if request_body_bytes <= 0:
            raise ValueError("request_body_bytes must be positive")
        roots = tuple(dsp_roots)
        if any(
            not isinstance(root, str) or not root.startswith("/") or root == "/" or root.endswith("/") for root in roots
        ):
            raise ValueError("dsp_roots must be canonical absolute mount paths")
        endpoints = dict(error_responses or {})
        if any(
            not isinstance(path, str) or not path.startswith("/") or path == "/" or path.endswith("/")
            for path in endpoints
        ):
            raise ValueError("error_responses must be keyed by canonical absolute paths")
        if not all(callable(response) for response in endpoints.values()):
            raise TypeError("error_responses must map paths to callables")
        self.app = app
        self.error_responses = endpoints
        self.request_body_bytes = request_body_bytes
        self.dsp_roots = tuple(sorted(roots, key=len, reverse=True))

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        path = scope.get("path")
        root_path = scope.get("root_path", "")
        if not isinstance(path, str) or not isinstance(root_path, str):
            await self._answer("", 404, "not-found", "not found")(scope, receive, send)
            return
        # Captured now: routing below rewrites ``root_path`` in the shared scope.
        route_path = _route_path(path, root_path)
        if _CONTROL_CHARACTER.search(path) or _CONTROL_CHARACTER.search(root_path):
            await self._answer(route_path, 404, "not-found", "not found")(scope, receive, send)
            return
        declared = [value for name, value in scope.get("headers", ()) if name.lower() == b"content-length"]
        if len(declared) > 1 or (declared and _CONTENT_LENGTH.fullmatch(declared[0]) is None):
            await self._answer(route_path, 400, "invalid-message", _MALFORMED_LENGTH)(scope, receive, send)
            return
        limit = self.request_body_bytes
        if declared and int(declared[0]) > limit:
            await self._answer(route_path, 413, "invalid-message", BODY_TOO_LARGE)(scope, receive, send)
            return

        received = 0
        exceeded = False
        started = False
        disconnected = False

        async def counted_receive() -> Message:
            nonlocal received, exceeded, disconnected
            if exceeded:
                raise _BodyTooLarge
            message = await receive()
            if message["type"] == "http.disconnect":
                disconnected = True
            elif message["type"] == "http.request":
                received += len(message.get("body", b""))
                if received > limit:
                    exceeded = True
                    raise _BodyTooLarge
            return message

        async def guarded_send(message: Message) -> None:
            nonlocal started
            if exceeded or disconnected:
                return
            if message["type"] == "http.response.start":
                started = True
            await send(message)

        try:
            await self.app(scope, counted_receive, guarded_send)
        except Exception:
            # Once the body is over the limit, whatever the application raised follows from it;
            # once the client is gone, nothing can reach it.
            if exceeded:
                pass
            elif disconnected:
                _LOGGER.debug("the client disconnected before the response", exc_info=True)
                return
            else:
                raise
        if exceeded and not started and not disconnected:
            await self._answer(route_path, 413, "invalid-message", BODY_TOO_LARGE)(scope, receive, send)

    def _answer(self, path: str, status: int, code: str, reason: str) -> Response:
        """Build the boundary's own fixed answer in the error style of the area of ``path``.

        ``path`` is the request path relative to the boundary's mount point; it
        selects the answer's style only and is never carried in it.
        """
        endpoint_error = self.error_responses.get(path)
        if endpoint_error is not None:
            return endpoint_error(status)
        for root in self.dsp_roots:
            if path == root or path.startswith(root + "/"):
                document, headers = route_error_document(classify_route(path, root), status, code, reason)
                return JSONResponse(document, status_code=status, headers=headers)
        return PlainTextResponse(_PLAIN[status], status_code=status)


__all__ = ["RequestBoundary"]
