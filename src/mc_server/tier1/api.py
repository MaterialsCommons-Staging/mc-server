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

from .catalogue import CatalogService
from .errors import DspProtocolError, protocol_error_document, schema_error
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

    Register it under :class:`~mc_server.tier1.errors.DspProtocolError`.

    :param error: Exception raised by an operation.
    :param request: Request that failed.
    :return: Error response with the exception's status.
    :raises TypeError: If ``error`` is not a DSP protocol exception.
    """
    if not isinstance(error, DspProtocolError):
        raise TypeError("DSP exception adapter received a non-DSP exception")
    return _protocol_error_response(error, request)


def create_tier1_app(catalogue: CatalogService, *, debug: bool = False) -> ServeApp:
    """Create a mountable standalone Tier 1 DSP catalogue application.

    Routes, methods, body schemas, status codes, and media types come from the
    packaged three-operation Tier 1 contract; there are no negotiation or
    transfer routes.

    :param catalogue: Catalogue service whose operations are exposed.
    :param debug: Whether Starlette debug responses are enabled for unexpected failures.
    :return: Mountable serving application.
    :raises TypeError: If ``catalogue`` is not a :class:`~mc_server.tier1.catalogue.CatalogService`.
    """
    if not isinstance(catalogue, CatalogService):
        raise TypeError("catalogue must be a CatalogService")
    return create_openapi_app(
        tier1_contract(),
        catalogue_operations(catalogue),
        request_error_handler=request_error,
        exception_handlers={DspProtocolError: adapt_protocol_error},
        debug=debug,
        path_converters={"id": "path"},
    )


__all__ = [
    "adapt_protocol_error",
    "catalogue_operations",
    "create_tier1_app",
    "request_error",
]
