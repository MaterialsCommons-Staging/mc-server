"""Adapt the Tier 1 catalogue to the bundled OpenAPI contract."""

from collections.abc import Callable, Mapping
from contextlib import asynccontextmanager
from functools import partial

from httk.serve.http import ServeApp
from httk.serve.http.openapi import (
    OpenAPIRequest,
    OpenAPIRequestError,
    OpenAPIResponse,
    OperationBinding,
    OperationContext,
    create_openapi_app,
    operation,
)
from httk.serve.jsondata import JsonValue
from starlette.exceptions import HTTPException
from starlette.requests import Request
from starlette.responses import JSONResponse, Response

from mc_server.limits import Limits, resolve_limits

from .catalogue import CatalogService
from .errors import (
    DspProtocolError,
    DspRoute,
    classify_route,
    error_document,
    error_kind,
    process_error_document,
    process_not_found,
    protocol_error_document,
    schema_error,
)
from .messages import BODY_TOO_DEEP, check_json_body
from .validation import tier1_contract

type OwnProcess = Callable[[], tuple[str, str]]
"""Return the stored ``providerPid`` and ``consumerPid`` of the authenticated party's own addressed process.

Two empty strings when the request addresses no process the party owns.
"""

_NO_PROCESS = ("", "")


def catalogue_operations(catalogue: CatalogService) -> dict[str, OperationBinding]:
    """Bind the three DSP catalogue operations to a catalogue service.

    A full DSP provider merges these bindings with its connector bindings, so
    its catalogue endpoints are served by exactly this code.

    :param catalogue: Catalogue service implementing the operations.
    :return: Bindings for ``version_discovery``, ``catalog_request`` and ``dataset_request``.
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
        "version_discovery": operation(catalogue.version_document),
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

    The adapter's ``detail`` is never used, since *httk-serve* 2.1.5 quotes the
    request in it: the reason comes from the closed table of
    [``schema_error``][mc_server.tier1.errors.schema_error]. The status is the
    error's ``status`` (``413`` for an oversized body, from adapters that report
    it), and ``400`` otherwise.

    :param error: Request failure reported by the OpenAPI adapter.
    :param own_process: Stored identifiers of the party's own addressed process, or empty ones.
    :return: 400 or 413 response carrying the operation's DSP error document.
    """
    status = getattr(error, "status", 400)
    json_content_type = error.operation.request_schema is None or _is_json_media_type(
        error.request.header("content-type")
    )
    protocol_error = schema_error(
        error.operation.operation_id,
        status=status if status == 413 else 400,
        json_content_type=json_content_type,
    )
    return _protocol_error_response(protocol_error, own_process)


def adapt_protocol_error(
    error: Exception, _request: OpenAPIRequest, own_process: tuple[str, str] = _NO_PROCESS
) -> OpenAPIResponse:
    """Narrow the generic exception hook to DSP protocol exceptions.

    Register it under [``DspProtocolError``][mc_server.tier1.errors.DspProtocolError].

    :param error: Exception raised by an operation.
    :param _request: Request that failed.
    :param own_process: Stored identifiers of the party's own addressed process, or empty ones.
    :return: Error response with the exception's status.
    :raises TypeError: If ``error`` is not a DSP protocol exception.
    """
    if not isinstance(error, DspProtocolError):
        raise TypeError("DSP exception adapter received a non-DSP exception")
    return _protocol_error_response(error, own_process)


def adapt_recursion_error(
    error: Exception, request: OpenAPIRequest, own_process: tuple[str, str] = _NO_PROCESS
) -> OpenAPIResponse:
    """Answer a request whose body nests too deeply for the interpreter stack with a ``400``.

    *httk-serve* 2.1.5 parses and validates request bodies without a nesting
    bound, so a deeply nested body raises ``RecursionError`` there; register
    this under ``RecursionError``. The answer is the operation area's
    ``invalid-message`` error with a fixed reason.

    :param error: Exception raised while serving the request.
    :param request: Request that failed.
    :param own_process: Stored identifiers of the party's own addressed process, or empty ones.
    :return: 400 response carrying the operation's DSP error document.
    :raises TypeError: If ``error`` is not a ``RecursionError``.
    """
    if not isinstance(error, RecursionError):
        raise TypeError("recursion adapter received another exception")
    kind = error_kind(request.operation.operation_id)
    return _protocol_error_response(DspProtocolError(kind, 400, BODY_TOO_DEEP, code="invalid-message"), own_process)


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
    [``process_not_found``][mc_server.tier1.errors.process_not_found] document,
    other documents carry only the stored identifiers of the party's own
    addressed process (otherwise ``""``), a ``405`` on a creation path allows
    only ``POST``, and the headers gain ``Cache-Control: no-store``. Nothing
    taken from the request is carried.

    :param route: The request path's area, from [``classify_route``][mc_server.tier1.errors.classify_route].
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
    [``process_not_found``][mc_server.tier1.errors.process_not_found] document with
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
    of the area the path belongs to (see [``classify_route``][mc_server.tier1.errors.classify_route]):
    the uniform [``process_not_found``][mc_server.tier1.errors.process_not_found] document under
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


@asynccontextmanager
async def _json_boundary(max_depth: int, request: OpenAPIRequest):
    """Check a parsed request body against the JSON boundary before the operation runs."""
    check_json_body(request.body, error_kind(request.operation.operation_id), max_depth)
    yield OperationContext(extras={})


def create_tier1_app(
    catalogue: CatalogService, *, debug: bool = False, limits: Limits | Mapping[str, int] | None = None
) -> ServeApp:
    """Create a mountable standalone Tier 1 DSP catalogue application.

    Routes, methods, body schemas, status codes, and media types come from the
    packaged three-operation Tier 1 contract; there are no negotiation or
    transfer routes. Requests that reach no operation answer with DSP JSON error
    documents (see [``install_route_error_handlers``][mc_server.tier1.api.install_route_error_handlers]).

    No response carries a value taken from the request: error reasons are
    fixed server text. A catalogue request body nested deeper than the
    ``json_depth`` limit, or holding a non-finite number or a lone surrogate,
    answers ``400``, as does one too deep for the interpreter stack. The
    ``request_body_bytes`` limit is enforced by the composing server's request
    boundary (see [``RequestBoundary``][mc_server.boundary.RequestBoundary]), not here.

    :param catalogue: Catalogue service whose operations are exposed.
    :param debug: Whether Starlette debug responses are enabled for unexpected
        failures. Starlette's debug page renders request data, so this is for
        development only.
    :param limits: Partial [``Limits``][mc_server.limits.Limits], or limits
        already resolved by [``resolve_limits``][mc_server.limits.resolve_limits]; omitted keys
        keep their [``DEFAULT_LIMITS``][mc_server.limits.DEFAULT_LIMITS] values.
    :return: Mountable serving application.
    :raises TypeError: If ``catalogue`` is not a [``CatalogService``][mc_server.tier1.catalogue.CatalogService],
        or a limit is not an ``int``.
    :raises ValueError: If ``limits`` names an unknown limit or a non-positive value.
    """
    if not isinstance(catalogue, CatalogService):
        raise TypeError("catalogue must be a CatalogService")
    resolved = resolve_limits(limits)
    app = create_openapi_app(
        tier1_contract(),
        catalogue_operations(catalogue),
        request_error_handler=request_error,
        exception_handlers={DspProtocolError: adapt_protocol_error, RecursionError: adapt_recursion_error},
        request_scope=partial(_json_boundary, resolved["json_depth"]),
        debug=debug,
        path_converters={"id": "path"},
    )
    install_route_error_handlers(app)
    return app


__all__ = [
    "OwnProcess",
    "adapt_protocol_error",
    "adapt_recursion_error",
    "catalogue_operations",
    "create_tier1_app",
    "install_route_error_handlers",
    "request_error",
    "route_error_document",
    "unrouted_error",
]
