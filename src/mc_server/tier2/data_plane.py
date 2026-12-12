"""The provider's own HTTPS-pull data plane, for datasets obtainable only through DSP.

A transfer of a dataset whose distribution has no download URL starts with a
data address carrying a per-transfer credential (``authorization`` endpoint
property, ``authType`` ``bearer``). This application serves such a dataset's
file to a request presenting that credential as ``Authorization: Bearer
<credential>``, while the connector accepts it (see
[``authorize_data_access``][mc_server.tier2.connector.service.ConnectorService.authorize_data_access]).
It is neither a DSP endpoint nor a Tier 1 distribution: failures answer as an
RFC 6750 protected resource.

[``create_tier2_app``][mc_server.tier2.api.create_tier2_app] serves the data
plane at [``DATA_PLANE_PATH``][mc_server.tier2.data_plane.DATA_PLANE_PATH],
``/data`` below the provider's mount, beside the DSP endpoints. Requests are
answered by exact path, relative to ``/data``; there is no directory listing
and no path resolution. ``GET`` and ``HEAD`` need exactly one
``Authorization: Bearer <credential>`` that the connector accepts for the
requested dataset; a WebSocket connection is closed at once. Every response
carries ``Cache-Control: no-store`` and ``X-Content-Type-Options: nosniff``,
and failures answer as an RFC 6750 protected resource with a ``Bearer``
challenge whose realm is
[``DATA_PLANE_REALM``][mc_server.tier2.data_plane.DATA_PLANE_REALM]:

- other methods: ``405`` with ``Allow: GET, HEAD``, on every path below
  ``/data``;
- no ``Authorization``, or another scheme: ``401``, no error code;
- more than one ``Authorization``, or ``Bearer`` without a credential:
  ``400`` ``invalid_request``;
- a credential the connector does not accept for the path, for any reason,
  including an unknown path: ``401`` ``invalid_token``, always the same
  answer, so it reveals neither why nor which files exist;
- an accepted request whose file cannot be read: ``500`` ``server_error``,
  logged server-side.

No response carries a value taken from the request: every error text and
challenge is fixed server text.
"""

import asyncio
import logging
import re
from collections.abc import Mapping
from pathlib import Path

from httk.serve.http import ServeApp
from starlette.applications import Starlette
from starlette.responses import JSONResponse, Response
from starlette.routing import Mount
from starlette.types import Receive, Scope, Send

from mc_server.publications import IANA_MEDIA_TYPE_CSV, IANA_MEDIA_TYPE_JSON

from .provider import Tier2Provider

_LOGGER = logging.getLogger(__name__)

DATA_PLANE_PATH = "/data"
"""Where the data plane is served, relative to the provider's mount."""

DATA_PLANE_REALM = "tag:materialscommons.eu,2026:dsp/prototype-data-plane"
"""The ``realm`` of every data-plane challenge, distinct from the session realm."""

_CHALLENGE = f'Bearer realm="{DATA_PLANE_REALM}"'
_BEARER = re.compile(r"Bearer(?:[ \t]+(.*))?", re.IGNORECASE | re.ASCII | re.DOTALL)
_MEDIA_TYPES = {IANA_MEDIA_TYPE_CSV: "text/csv", IANA_MEDIA_TYPE_JSON: "application/json"}
_NO_STORE = {"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"}
_INVALID_TOKEN = "the data credential does not grant this resource"


def _route_path(scope: Scope) -> str:
    """Return the request path relative to this application's mount point."""
    path: str = scope["path"]
    root_path: str = scope.get("root_path", "")
    if root_path and (path == root_path or path.startswith(root_path + "/")):
        return path[len(root_path) :]
    return path


def _error(status_code: int, error: str, description: str, challenge: str | None = None) -> Response:
    headers = dict(_NO_STORE)
    if challenge is not None:
        headers["WWW-Authenticate"] = challenge
    return JSONResponse({"error": error, "error_description": description}, status_code=status_code, headers=headers)


def _rfc6750(status_code: int, error: str, description: str) -> Response:
    challenge = f'{_CHALLENGE}, error="{error}", error_description="{description}"'
    return _error(status_code, error, description, challenge)


class _DataPlane:
    """Answer every request below ``/data``; see [``mc_server.tier2.data_plane``][mc_server.tier2.data_plane]."""

    def __init__(self, provider: Tier2Provider, files: Mapping[str, tuple[str, Path]]) -> None:
        self.provider = provider
        self.files = dict(files)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await send({"type": "websocket.close", "code": 1008})
            return
        response = await self._respond(scope)
        await response(scope, receive, send)

    async def _respond(self, scope: Scope) -> Response:
        if scope["method"] not in ("GET", "HEAD"):
            response = _error(405, "method_not_allowed", "only GET and HEAD are supported")
            response.headers["Allow"] = "GET, HEAD"
            return response
        authorizations = [
            value.decode("latin-1") for name, value in scope["headers"] if name.lower() == b"authorization"
        ]
        if len(authorizations) > 1:
            return _rfc6750(400, "invalid_request", "send exactly one Authorization field")
        bearer = _BEARER.fullmatch(authorizations[0]) if authorizations else None
        if bearer is None:
            return _error(
                401,
                "authentication_required",
                "present the transfer's data credential as Authorization: Bearer <credential>",
                _CHALLENGE,
            )
        credential = (bearer.group(1) or "").strip(" \t")
        if not credential:
            return _rfc6750(400, "invalid_request", "the Bearer credential holds no token")
        entry = self.files.get(_route_path(scope))
        try:
            profile = await self.provider.connector.authorize_data_access(
                credential, None if entry is None else entry[0]
            )
        except Exception:
            _LOGGER.exception("authorizing a data-plane request failed")
            return _error(500, "server_error", "internal error")
        if profile is None or entry is None:
            return _rfc6750(401, "invalid_token", _INVALID_TOKEN)
        media_type = _MEDIA_TYPES.get(profile.distribution.media_type)
        if media_type is None:
            _LOGGER.error("a protected distribution has an unsupported media type")
            return _error(500, "server_error", "internal error")
        try:
            content = await asyncio.to_thread(entry[1].read_bytes)
        except OSError:
            # A missing or unreadable published file is a server fault, answered with fixed text.
            _LOGGER.exception("reading a protected distribution failed")
            return _error(500, "server_error", "internal error")
        # ponytail: whole-file response without Range or ETag; fine for the small example files.
        response = Response(content, media_type=media_type, headers=_NO_STORE)
        if scope["method"] == "HEAD":
            return Response(b"", headers={**response.headers})
        return response


def data_plane_app(provider: Tier2Provider, files: Mapping[str, tuple[str, Path]]) -> ServeApp:
    """Create the data plane that [``create_tier2_app``][mc_server.tier2.api.create_tier2_app] serves at ``/data``.

    :param provider: Provider whose connector issues and checks the credentials.
    :param files: Request paths relative to ``/data`` (such as ``/dataset4.csv``),
        each mapped to the dataset identifier it belongs to and the file served.
    :return: The data-plane application.
    :raises TypeError: If ``provider`` is not a [``Tier2Provider``][mc_server.tier2.provider.Tier2Provider] or an
        entry of ``files`` is malformed.
    :raises ValueError: If a path is not a single absolute path.
    """
    if not isinstance(provider, Tier2Provider):
        raise TypeError("provider must be a Tier2Provider")
    for path, entry in files.items():
        if not isinstance(path, str) or not isinstance(entry, tuple) or len(entry) != 2:
            raise TypeError("files must map paths to (dataset identifier, file path) pairs")
        if not isinstance(entry[0], str) or not isinstance(entry[1], Path):
            raise TypeError("files must map paths to (dataset identifier, file path) pairs")
        if not path.startswith("/") or path == "/":
            raise ValueError("data-plane paths must be absolute file paths below the mount point")
    app = Starlette(routes=[Mount("", app=_DataPlane(provider, files))])
    # Starlette would build a trailing-slash redirect's Location from the request's Host.
    app.router.redirect_slashes = False
    return app


__all__ = ["DATA_PLANE_PATH", "DATA_PLANE_REALM", "data_plane_app"]
