"""Adapt the Tier 1 catalogue to the bundled OpenAPI contract."""

from httk.serve.http import ServeApp
from httk.serve.http.openapi import (
    OpenAPIRequest,
    OpenAPIRequestError,
    OpenAPIResponse,
    OperationBinding,
    create_openapi_app,
    operation,
)
from httk.serve.jsondata import JsonValue
from starlette.exceptions import HTTPException
from starlette.requests import Request
from starlette.responses import JSONResponse, Response

from .catalogue import CatalogService
from .errors import (
    DspProtocolError,
    DspRoute,
    classify_route,
    error_document,
    process_error_document,
    process_not_found,
    protocol_error_document,
    schema_error,
)
from .validation import tier1_contract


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


def _protocol_error_response(error: DspProtocolError, request: OpenAPIRequest) -> OpenAPIResponse:
    """Convert a DSP protocol exception to its official JSON error response.

    :param error: Raised protocol error.
    :param request: Request that failed.
    :return: Error response with the exception's status.
    """
    return OpenAPIResponse(
        error.status_code,
        protocol_error_document(error, request.path_params, request.body),
        media_type="application/json",
    )


def request_error(error: OpenAPIRequestError) -> OpenAPIResponse:
    """Convert a neutral request-validation failure to a DSP error response.

    :param error: Request failure reported by the OpenAPI adapter.
    :return: 400 response carrying the operation's DSP error document.
    """
    protocol_error = schema_error(
        error.operation.operation_id,
        error.detail,
        error.request.path_params,
        error.request.body,
    )
    return _protocol_error_response(protocol_error, error.request)


def adapt_protocol_error(error: Exception, request: OpenAPIRequest) -> OpenAPIResponse:
    """Narrow the generic exception hook to DSP protocol exceptions.

    Register it under [``DspProtocolError``][mc_server.tier1.errors.DspProtocolError].

    :param error: Exception raised by an operation.
    :param request: Request that failed.
    :return: Error response with the exception's status.
    :raises TypeError: If ``error`` is not a DSP protocol exception.
    """
    if not isinstance(error, DspProtocolError):
        raise TypeError("DSP exception adapter received a non-DSP exception")
    return _protocol_error_response(error, request)


def _route_error_document(
    route: DspRoute, status: int, code: str, reason: str, headers: dict[str, str]
) -> tuple[dict[str, JsonValue], dict[str, str]]:
    """Build the error document and headers for a request that reached no operation."""
    document: dict[str, JsonValue]
    if route.kind == "catalog":
        return error_document("catalog", reason, code=code), headers
    if status == 404:
        document = process_not_found(route.kind, route.provider_pid).as_document()
    else:
        document = process_error_document(route.kind, reason, code, route.provider_pid)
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
    return _route_error_document(classify_route(path, root_path), 404, "not-found", "not found", {})


def _route_error(request: Request, status: int, code: str, reason: str, headers: dict[str, str]) -> Response:
    """Answer a request that reached no operation with the DSP error document of its route's area."""
    route = classify_route(request.scope["path"], request.scope.get("root_path", ""))
    document, headers = _route_error_document(route, status, code, reason, headers)
    return JSONResponse(document, status_code=status, headers=headers)


async def _not_found(request: Request, _error: Exception) -> Response:
    """Answer an unrouted path."""
    return _route_error(request, 404, "not-found", "not found", {})


async def _method_not_allowed(request: Request, error: Exception) -> Response:
    """Answer a routed path with a method it does not serve, keeping ``Allow`` in a stable order."""
    headers = dict(error.headers or {}) if isinstance(error, HTTPException) else {}
    if "Allow" in headers:
        # The router joins a set of methods, whose order varies between processes.
        headers["Allow"] = ", ".join(sorted(method.strip() for method in headers["Allow"].split(",")))
    return _route_error(request, 405, "method-not-allowed", "method not allowed", headers)


async def _internal_error(request: Request, _error: Exception) -> Response:
    """Answer an unexpected failure without revealing its detail."""
    return _route_error(request, 500, "internal-error", "internal error", {})


def install_route_error_handlers(app: ServeApp) -> None:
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
    trailing-slash variant of a route is an unrouted path.

    :param app: DSP application created by the OpenAPI adapter.
    """
    app.router.redirect_slashes = False
    app.add_exception_handler(404, _not_found)
    app.add_exception_handler(405, _method_not_allowed)
    app.add_exception_handler(Exception, _internal_error)


def create_tier1_app(catalogue: CatalogService, *, debug: bool = False) -> ServeApp:
    """Create a mountable standalone Tier 1 DSP catalogue application.

    Routes, methods, body schemas, status codes, and media types come from the
    packaged three-operation Tier 1 contract; there are no negotiation or
    transfer routes. Requests that reach no operation answer with DSP JSON error
    documents (see [``install_route_error_handlers``][mc_server.tier1.api.install_route_error_handlers]).

    :param catalogue: Catalogue service whose operations are exposed.
    :param debug: Whether Starlette debug responses are enabled for unexpected failures.
    :return: Mountable serving application.
    :raises TypeError: If ``catalogue`` is not a [``CatalogService``][mc_server.tier1.catalogue.CatalogService].
    """
    if not isinstance(catalogue, CatalogService):
        raise TypeError("catalogue must be a CatalogService")
    app = create_openapi_app(
        tier1_contract(),
        catalogue_operations(catalogue),
        request_error_handler=request_error,
        exception_handlers={DspProtocolError: adapt_protocol_error},
        debug=debug,
        path_converters={"id": "path"},
    )
    install_route_error_handlers(app)
    return app


__all__ = [
    "adapt_protocol_error",
    "catalogue_operations",
    "create_tier1_app",
    "install_route_error_handlers",
    "request_error",
    "unrouted_error",
]
