"""Adapt the Tier 1 catalogue to the bundled OpenAPI contract."""

from collections.abc import Callable, Mapping
from functools import partial

from httk.serve.http import HttpLimits, ServeApp, json_get_app
from httk.serve.http.openapi import (
    OpenAPIRequest,
    OpenAPIRequestError,
    OpenAPIResponse,
    OperationBinding,
    create_openapi_app,
    operation,
)
from httk.serve.jsondata import JsonValue
from httk.store import EntryStore
from starlette.exceptions import HTTPException
from starlette.requests import Request
from starlette.responses import JSONResponse, Response

from mc_server.boundary import RequestBoundary
from mc_server.catalogue.service import CatalogService
from mc_server.dsp.errors import (
    DspProtocolError,
    DspRoute,
    classify_route,
    error_document,
    process_error_document,
    process_not_found,
    protocol_error_document,
    schema_error,
)
from mc_server.limits import Limits, resolve_limits
from mc_server.well_known import well_known_route

from .validation import tier1_contract

TIER1_DISCOVERY_PATH = "/.well-known/mc-tier1-version"
"""The origin path of Tier 1 version discovery."""

type OwnProcess = Callable[[], tuple[str, str]]
"""Return the stored ``providerPid`` and ``consumerPid`` of the authenticated party's own addressed process.

Two empty strings when the request addresses no process the party owns.
"""

_NO_PROCESS = ("", "")


def catalogue_operations(catalogue: CatalogService) -> dict[str, OperationBinding]:
    """Bind the two DSP catalogue operations to a catalogue service.

    A full DSP provider merges these bindings with its connector bindings and
    its own version discovery, so its catalogue endpoints are served by exactly
    this code.

    :param catalogue: Catalogue service implementing the operations.
    :return: Bindings for ``catalog_request`` and ``dataset_request``.
    """

    def catalog_request(body: dict[str, object], request: OpenAPIRequest) -> OpenAPIResponse:
        representation = catalogue.select_catalogue_representation(request.header("accept"))
        document, headers = catalogue.catalogue(
            body,
            representation,
            page=request.query.get("page"),
            snapshot=request.query.get("snapshot"),
        )
        return OpenAPIResponse(body=document, media_type=representation.media_type, headers=headers)

    return {
        "catalog_request": operation(catalog_request),
        "dataset_request": operation(catalogue.dsp_dataset, aliases={"id": "dataset_id"}),
    }


def _protocol_error_response(error: DspProtocolError, own_process: tuple[str, str] = _NO_PROCESS) -> OpenAPIResponse:
    """Convert a DSP protocol exception to its official JSON error response.

    :param error: Raised protocol error.
    :param own_process: Stored identifiers of the party's own addressed process, or empty ones.
    :return: Error response with the exception's status.
    """
    return OpenAPIResponse(
        error.status_code,
        protocol_error_document(error, own_process),
        media_type="application/json",
    )


def _is_json_media_type(content_type: str | None) -> bool:
    """Report whether a ``Content-Type`` value names ``application/json``."""
    return content_type is not None and content_type.split(";", 1)[0].strip().lower() == "application/json"


def request_error(error: OpenAPIRequestError, own_process: tuple[str, str] = _NO_PROCESS) -> OpenAPIResponse:
    """Convert a neutral request-validation failure to a DSP error response.

    The reason comes from the closed table of
    [``schema_error``][mc_server.dsp.errors.schema_error], which passes on
    only the adapter's fixed body-boundary reasons. The status is ``413`` for an
    oversized body and ``400`` otherwise.

    :param error: Request failure reported by the OpenAPI adapter.
    :param own_process: Stored identifiers of the party's own addressed process, or empty ones.
    :return: 400 or 413 response carrying the operation's DSP error document.
    """
    json_content_type = error.operation.request_schema is None or _is_json_media_type(
        error.request.header("content-type")
    )
    protocol_error = schema_error(
        error.operation.operation_id,
        status=413 if error.status == 413 else 400,
        json_content_type=json_content_type,
        detail=error.detail,
    )
    return _protocol_error_response(protocol_error, own_process)


def adapt_protocol_error(
    error: Exception, _request: OpenAPIRequest, own_process: tuple[str, str] = _NO_PROCESS
) -> OpenAPIResponse:
    """Narrow the generic exception hook to DSP protocol exceptions.

    Register it under [``DspProtocolError``][mc_server.dsp.errors.DspProtocolError].

    :param error: Exception raised by an operation.
    :param _request: Request that failed.
    :param own_process: Stored identifiers of the party's own addressed process, or empty ones.
    :return: Error response with the exception's status.
    :raises TypeError: If ``error`` is not a DSP protocol exception.
    """
    if not isinstance(error, DspProtocolError):
        raise TypeError("DSP exception adapter received a non-DSP exception")
    return _protocol_error_response(error, own_process)


def route_error_document(
    route: DspRoute,
    status: int,
    code: str,
    reason: str,
    headers: Mapping[str, str] | None = None,
    own_process: tuple[str, str] = _NO_PROCESS,
) -> tuple[dict[str, JsonValue], dict[str, str]]:
    """Build the error document and headers of a request answered outside its operation.

    A catalogue-area route gets a ``CatalogError``. Under the negotiation and
    transfer areas a ``404`` is the uniform
    [``process_not_found``][mc_server.dsp.errors.process_not_found] document,
    other documents carry only the stored identifiers of the party's own
    addressed process (otherwise ``""``), a ``405`` on a creation path allows
    only ``POST``, and the headers gain ``Cache-Control: no-store``. Nothing
    taken from the request is carried.

    :param route: The request path's area, from [``classify_route``][mc_server.dsp.errors.classify_route].
    :param status: HTTP status of the answer.
    :param code: Machine-readable DSP error code.
    :param reason: Fixed human-readable reason.
    :param headers: Server-built headers to send along.
    :param own_process: Stored identifiers of the party's own addressed process, or empty ones.
    :return: The error document and the response headers to send with it.
    """
    headers = dict(headers or {})
    document: dict[str, JsonValue]
    if route.kind == "catalog":
        return error_document("catalog", reason, code=code), headers
    if status == 404:
        document = process_not_found(route.kind).as_document()
    else:
        document = process_error_document(route.kind, reason, code, *own_process)
    if status == 405 and route.creation:
        # The router reports the methods of the provider-process route that shadows this path.
        headers = {**headers, "Allow": "POST"}
    return document, {**headers, "Cache-Control": "no-store"}


def unrouted_error(path: str, root_path: str = "") -> tuple[dict[str, JsonValue], dict[str, str]]:
    """Return the ``404`` error document and headers for a path that reaches no DSP operation.

    Under the negotiation and transfer areas this is the uniform
    [``process_not_found``][mc_server.dsp.errors.process_not_found] document with
    ``Cache-Control: no-store``; elsewhere it is a ``CatalogError``.

    :param path: Decoded request path.
    :param root_path: Mount prefix of the DSP application the path belongs to.
    :return: The error document and the response headers to send with it.
    """
    return route_error_document(classify_route(path, root_path), 404, "not-found", "not found")


def _route_error(
    request: Request, status: int, code: str, reason: str, headers: dict[str, str], own_process: OwnProcess | None
) -> Response:
    """Answer a request that reached no operation with the DSP error document of its route's area."""
    route = classify_route(request.scope["path"], request.scope.get("root_path", ""))
    own = _NO_PROCESS if own_process is None else own_process()
    document, headers = route_error_document(route, status, code, reason, headers, own)
    return JSONResponse(document, status_code=status, headers=headers)


async def _not_found(request: Request, _error: Exception, *, own_process: OwnProcess | None = None) -> Response:
    """Answer an unrouted path."""
    return _route_error(request, 404, "not-found", "not found", {}, own_process)


async def _method_not_allowed(request: Request, error: Exception, *, own_process: OwnProcess | None = None) -> Response:
    """Answer a routed path with a method it does not serve, keeping ``Allow`` in a stable order."""
    headers = dict(error.headers or {}) if isinstance(error, HTTPException) else {}
    if "Allow" in headers:
        # The router joins a set of methods, whose order varies between processes.
        headers["Allow"] = ", ".join(sorted(method.strip() for method in headers["Allow"].split(",")))
    return _route_error(request, 405, "method-not-allowed", "method not allowed", headers, own_process)


async def _internal_error(request: Request, _error: Exception, *, own_process: OwnProcess | None = None) -> Response:
    """Answer an unexpected failure without revealing its detail."""
    return _route_error(request, 500, "internal-error", "internal error", {}, own_process)


def install_route_error_handlers(app: ServeApp, own_process: OwnProcess | None = None) -> None:
    """Answer requests that reach no DSP operation with DSP JSON error documents.

    DSP requires ``application/json`` for every response. An unrouted path
    (``404``), a method the route does not serve (``405``, keeping ``Allow`` with
    its methods sorted, which is ``POST`` on the two process creation paths) and
    an unexpected failure (``500``, with no detail) answer with the error document
    of the area the path belongs to (see [``classify_route``][mc_server.dsp.errors.classify_route]):
    the uniform [``process_not_found``][mc_server.dsp.errors.process_not_found] document under
    the negotiation and transfer areas, which also carry ``Cache-Control:
    no-store``, and a ``CatalogError`` elsewhere. Errors that operations return
    themselves are unaffected. Trailing-slash redirects are disabled, so a
    trailing-slash variant of a route is an unrouted path. No document carries a
    value taken from the request: a process-area document other than the
    ``404`` carries the identifiers ``own_process`` returns, those of the
    authenticated party's own addressed process, or ``""``.

    :param app: DSP application created by the OpenAPI adapter.
    :param own_process: Optional source of the party's own addressed process
        identifiers; without one they are always ``""``.
    """
    app.router.redirect_slashes = False
    app.add_exception_handler(404, partial(_not_found, own_process=own_process))
    app.add_exception_handler(405, partial(_method_not_allowed, own_process=own_process))
    app.add_exception_handler(Exception, partial(_internal_error, own_process=own_process))


def _adapter_limits(limits: Mapping[str, int]) -> HttpLimits:
    """Return the OpenAPI adapter's body limits taken from mc-server's resolved limits."""
    return {"request_body_bytes": limits["request_body_bytes"], "json_depth": limits["json_depth"]}


def create_tier1_app(
    store: EntryStore,
    *,
    page_size: int = 100,
    debug: bool = False,
    limits: Limits | Mapping[str, int] | None = None,
) -> ServeApp:
    """Create the Tier 1 catalogue application of a store.

    The catalogue is the store's Tier 1 catalogue (see
    [``CatalogService``][mc_server.catalogue.service.CatalogService]): the one
    catalogue publication whose access service claims the Tier 1 profile, of
    the directly downloadable datasets. Mount the application at the path of
    that service's endpoint URL without its version, such as ``/mc-tier1`` for
    ``https://data.example.org/mc-tier1/2025-1``. The catalogue is exposed as
    ``app.state.catalogue``.

    Routes, methods, body schemas, status codes, and media types come from the
    packaged two-operation Tier 1 contract; there are no negotiation or
    transfer routes, and no version discovery: Tier 1 makes no DSP conformance
    claim, so [``create_tier1_discovery_app``][mc_server.tier1.api.create_tier1_discovery_app]
    publishes the catalogue's version document at ``/.well-known/mc-tier1-version``
    instead. Requests that reach no operation answer with DSP JSON error
    documents (see [``install_route_error_handlers``][mc_server.tier1.api.install_route_error_handlers]).

    No response carries a value taken from the request: error reasons are
    fixed server text. The OpenAPI adapter reads a catalogue request body within
    the ``request_body_bytes`` limit (``413`` beyond it) and parses it as strict
    JSON within the ``json_depth`` limit: a body nested deeper, or holding a
    non-finite number or a lone surrogate, answers ``400``. The application's
    request boundary (see [``RequestBoundary``][mc_server.boundary.RequestBoundary])
    refuses a path holding a control character, a malformed ``Content-Length``
    and a body over ``request_body_bytes`` before routing, with the DSP error
    document of the path's area (see
    [``boundary_error_response``][mc_server.tier1.api.boundary_error_response]).

    :param store: Caller-owned store configured with the publication family.
    :param page_size: Maximum number of datasets on one catalogue page.
    :param debug: Whether Starlette debug responses are enabled for unexpected
        failures. Starlette's debug page renders request data, so this is for
        development only.
    :param limits: Partial [``Limits``][mc_server.limits.Limits], or limits
        already resolved by [``resolve_limits``][mc_server.limits.resolve_limits]; omitted keys
        keep their [``DEFAULT_LIMITS``][mc_server.limits.DEFAULT_LIMITS] values.
    :return: Mountable serving application.
    :raises TypeError: If ``store`` is not an entry store, or a limit is not an ``int``.
    :raises ValueError: If the store holds no single Tier 1 catalogue, or
        ``limits`` names an unknown limit or a non-positive value.
    """
    catalogue = CatalogService(store, page_size=page_size)
    resolved = resolve_limits(limits)
    app = create_openapi_app(
        tier1_contract(),
        catalogue_operations(catalogue),
        request_error_handler=request_error,
        exception_handlers={DspProtocolError: adapt_protocol_error},
        limits=_adapter_limits(resolved),
        debug=debug,
        path_converters={"id": "path"},
    )
    install_route_error_handlers(app)
    app.add_middleware(
        RequestBoundary, request_body_bytes=resolved["request_body_bytes"], error_response=boundary_error_response
    )
    app.state.catalogue = catalogue
    return app


def boundary_error_response(path: str, status: int, reason: str) -> Response:
    """Answer a request that the request boundary refuses with the DSP error document of its area.

    A ``404`` carries the code ``not-found``, a ``400`` or ``413`` the code
    ``invalid-message``; see [``route_error_document``][mc_server.tier1.api.route_error_document].

    :param path: The request path relative to the application's mount point.
    :param status: ``400``, ``404`` or ``413``.
    :param reason: The boundary's fixed reason text.
    :return: The DSP error response.
    """
    code = "not-found" if status == 404 else "invalid-message"
    document, headers = route_error_document(classify_route(path), status, code, reason)
    return JSONResponse(document, status_code=status, headers=headers)


def origin_version_document(document: Mapping[str, JsonValue], mount: str) -> dict[str, JsonValue]:
    """Return a version-discovery document with every entry's ``path`` relative to the origin.

    :param document: A version document whose entries' paths are relative to ``mount``.
    :param mount: The root-relative path the entries' paths are relative to, such as ``/dsp``.
    :return: A new document, each entry's ``path`` prefixed with ``mount``.
    """
    versions = document["protocolVersions"]
    assert isinstance(versions, list)
    entries: list[JsonValue] = []
    for entry in versions:
        assert isinstance(entry, dict)
        entries.append({**entry, "path": f"{mount}{entry['path']}"})
    return {"protocolVersions": entries}


def create_tier1_discovery_app(store: EntryStore) -> ServeApp:
    """Create the application answering Tier 1 version discovery of a store at ``/.well-known/mc-tier1-version``.

    The document lists the store's Tier 1 catalogue (see
    [``create_tier1_app``][mc_server.tier1.api.create_tier1_app]), its
    ``path`` relative to the origin: the path of its access service's endpoint
    URL. Tier 1 makes
    no DSP conformance claim, so this is never a DSP
    ``/.well-known/dspace-version``. ``GET`` and ``HEAD`` only. The
    application serves ``/mc-tier1-version``: mount it at ``/.well-known``
    with [``create_well_known_app``][mc_server.well_known.create_well_known_app].

    :param store: Caller-owned store configured with the publication family.
    :return: Application serving the discovery document.
    :raises TypeError: If ``store`` is not an entry store.
    :raises ValueError: If the store holds no single Tier 1 catalogue.
    """
    catalogue = CatalogService(store)
    return json_get_app(
        lambda: origin_version_document(catalogue.version_document(), catalogue.config.dsp_mount),
        path=well_known_route(TIER1_DISCOVERY_PATH),
    )


__all__ = [
    "TIER1_DISCOVERY_PATH",
    "OwnProcess",
    "adapt_protocol_error",
    "boundary_error_response",
    "catalogue_operations",
    "create_tier1_app",
    "create_tier1_discovery_app",
    "install_route_error_handlers",
    "origin_version_document",
    "request_error",
    "route_error_document",
    "unrouted_error",
]
