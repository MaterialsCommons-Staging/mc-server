"""Adapt the bundled DSP OpenAPI contract through the public OpenAPI adapter."""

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

from .catalog.service import CatalogService
from .errors import DspProtocolError, protocol_error_document, schema_error
from .provider import MCDSPProvider
from .validation import mcdsp_contract


def _catalog_request_handler(
    catalog: CatalogService,
) -> Callable[[dict[str, object], OpenAPIRequest], OpenAPIResponse]:
    """Build the ``catalog_request`` handler negotiating the catalogue representation.

    :param catalog: Catalog service selecting and serializing the representation.
    :return: Handler binding the validated body and request to a negotiated response.
    """

    def catalog_request(body: dict[str, object], request: OpenAPIRequest) -> OpenAPIResponse:
        representation = catalog.select_catalogue_representation(request.header("accept"))
        return OpenAPIResponse(
            body=catalog.catalogue(body, representation),
            media_type=representation.media_type,
            headers=dict(representation.headers),
        )

    return catalog_request


def _operations(provider: MCDSPProvider) -> Mapping[str, OperationBinding]:
    """Bind each contract operation id to a bound service method of ``provider``.

    :param provider: Provider whose ``catalog`` and ``connector`` service methods
        implement the operations.
    :return: Operation bindings keyed by contract operation id.
    """
    catalog = provider.catalog
    connector = provider.connector
    return {
        "version_discovery": operation(catalog.version_document),
        "catalog_request": operation(_catalog_request_handler(catalog)),
        "dataset_request": operation(catalog.dsp_dataset, aliases={"id": "dataset_id"}),
        "negotiation_state": operation(connector.get_negotiation),
        "negotiation_request": operation(
            connector.request_negotiation,
            aliases={"body": "message"},
            extras=("_automatic_batch",),
        ),
        "negotiation_counter_request": operation(connector.counter_request, aliases={"body": "message"}),
        "negotiation_event": operation(connector.negotiation_event, aliases={"body": "message"}),
        "agreement_verification": operation(
            connector.verify_agreement,
            aliases={"body": "message"},
            extras=("_automatic_batch",),
        ),
        "negotiation_termination": operation(connector.receive_negotiation_termination, aliases={"body": "message"}),
        "transfer_state": operation(connector.get_transfer),
        "transfer_request": operation(
            connector.request_transfer,
            aliases={"body": "message"},
            extras=("_automatic_batch",),
        ),
        "transfer_start": operation(connector.resume_transfer, aliases={"body": "message"}),
        "transfer_suspension": operation(connector.receive_transfer_suspension, aliases={"body": "message"}),
        "transfer_completion": operation(connector.receive_transfer_completion, aliases={"body": "message"}),
        "transfer_termination": operation(connector.receive_transfer_termination, aliases={"body": "message"}),
    }


@asynccontextmanager
async def _scope(provider: MCDSPProvider, request: OpenAPIRequest):
    """Supply per-request DSP inputs and defer automatic callbacks past a clean response."""
    del request
    batch = provider.connector.automatic_batch()
    context = OperationContext(extras={"_automatic_batch": batch})
    yield context
    if provider.connector.has_automatic_actions(batch):
        context.after_response = partial(provider.connector.release_automatic, batch)


def _request_error(error: OpenAPIRequestError) -> OpenAPIResponse:
    """Convert neutral request failures to DSP's schema-validated error response."""
    protocol_error = schema_error(
        error.operation.operation_id,
        error.detail,
        error.request.path_params,
        error.request.body,
    )
    return _protocol_error(protocol_error, error.request)


def _protocol_error(error: DspProtocolError, request: OpenAPIRequest) -> OpenAPIResponse:
    """Convert a DSP protocol exception to the neutral response contract."""
    return OpenAPIResponse(
        error.status_code,
        protocol_error_document(error, request.path_params, request.body),
        media_type="application/json",
    )


def _adapt_protocol_error(error: Exception, request: OpenAPIRequest) -> OpenAPIResponse:
    """Narrow the generic exception hook to DSP protocol exceptions."""
    if not isinstance(error, DspProtocolError):
        raise TypeError("DSP exception adapter received a non-DSP exception")
    return _protocol_error(error, request)


def create_dsp_app(provider: MCDSPProvider, *, debug: bool = False) -> ServeApp:
    """Create a mountable serving application for one DSP provider.

    Routes, methods, body schemas, status codes, and media types are loaded from
    the packaged OpenAPI 3.1 contract. Request and response validation resolves
    only the packaged offline schema registry.

    :param provider: In-memory provider whose business operations are exposed.
    :param debug: Whether Starlette debug responses are enabled for unexpected failures.
    :return: Mountable serving application with the provider on ``app.state``.
    :raises TypeError: If ``provider`` is not a :class:`MCDSPProvider`.
    :raises RuntimeError: If the packaged contract uses an unsupported construct.
    """
    if not isinstance(provider, MCDSPProvider):
        raise TypeError("provider must be a MCDSPProvider")

    @asynccontextmanager
    async def lifespan(_app: ServeApp):
        try:
            yield
        finally:
            await provider.connector.cancel_automatic()

    contract = mcdsp_contract()
    exception_handlers: Mapping[type[Exception], Callable[[Exception, OpenAPIRequest], OpenAPIResponse]] = {
        DspProtocolError: _adapt_protocol_error
    }
    app = create_openapi_app(
        contract,
        _operations(provider),
        request_error_handler=_request_error,
        exception_handlers=exception_handlers,
        request_scope=partial(_scope, provider),
        scope_names=("_automatic_batch",),
        lifespan=lifespan,
        debug=debug,
        path_converters={"id": "path"},
    )
    app.state.dsp_provider = provider
    return app


__all__ = ["create_dsp_app"]
