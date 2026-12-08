"""Adapt the full DSP Tier 2 contract: the Tier 1 catalogue plus the connector."""

from contextlib import asynccontextmanager
from functools import partial

from httk.serve.http import ServeApp
from httk.serve.http.openapi import (
    OpenAPIRequest,
    OperationBinding,
    OperationContext,
    create_openapi_app,
    operation,
)

from mc_server.tier1 import adapt_protocol_error, catalogue_operations, request_error
from mc_server.tier1.errors import DspProtocolError

from .provider import MCDSPProvider
from .validation import mcdsp_contract


def _operations(provider: MCDSPProvider) -> dict[str, OperationBinding]:
    """Bind every contract operation: the Tier 1 catalogue plus the connector.

    :param provider: Provider whose ``catalog`` and ``connector`` service methods
        implement the operations; the provider itself owns version discovery.
    :return: Operation bindings keyed by contract operation id.
    """
    connector = provider.connector
    return catalogue_operations(provider.catalog) | {
        "version_discovery": operation(provider.version_document),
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
    app = create_openapi_app(
        contract,
        _operations(provider),
        request_error_handler=request_error,
        exception_handlers={DspProtocolError: adapt_protocol_error},
        request_scope=partial(_scope, provider),
        scope_names=("_automatic_batch",),
        lifespan=lifespan,
        debug=debug,
        path_converters={"id": "path"},
    )
    app.state.dsp_provider = provider
    return app


__all__ = ["create_dsp_app"]
