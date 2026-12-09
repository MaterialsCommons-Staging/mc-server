"""Adapt the full DSP Tier 2 contract: the Tier 1 catalogue plus the connector."""

import asyncio
import re
from contextlib import asynccontextmanager, suppress
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import datetime
from functools import partial

from httk.serve.http import ServeApp
from httk.serve.http.identifiers import is_json_encodable_text
from httk.serve.http.openapi import (
    OpenAPIRequest,
    OperationBinding,
    OperationContext,
    create_openapi_app,
    operation,
)
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from mc_server.tier1 import adapt_protocol_error, catalogue_operations, install_route_error_handlers, request_error
from mc_server.tier1.errors import (
    DspProtocolError,
    authentication_failed,
    classify_route,
    error_kind,
    process_not_found,
)

from .authentication import AuthenticatedParty
from .provider import MCDSPProvider
from .validation import mcdsp_contract

_CONSUMER: ContextVar[AuthenticatedParty | None] = ContextVar("mc_server_tier2_consumer", default=None)
"""Party authenticated by the gate for the request being served."""


def _operations(provider: MCDSPProvider) -> dict[str, OperationBinding]:
    """Bind every contract operation: the Tier 1 catalogue plus the connector.

    :param provider: Provider whose ``catalog`` and ``connector`` service methods
        implement the operations; the provider itself owns version discovery.
    :return: Operation bindings keyed by contract operation id.
    """
    connector = provider.connector
    body = {"body": "message"}
    return catalogue_operations(provider.catalog) | {
        "version_discovery": operation(provider.version_document),
        "negotiation_state": operation(connector.get_negotiation, extras=("consumer",)),
        "negotiation_request": operation(
            connector.request_negotiation,
            aliases=body,
            extras=("_automatic_batch", "consumer", "consumer_expires_at"),
        ),
        "negotiation_counter_request": operation(connector.counter_request, aliases=body, extras=("consumer",)),
        "negotiation_event": operation(connector.negotiation_event, aliases=body, extras=("consumer",)),
        "agreement_verification": operation(
            connector.verify_agreement,
            aliases=body,
            extras=("_automatic_batch", "consumer"),
        ),
        "negotiation_termination": operation(
            connector.receive_negotiation_termination, aliases=body, extras=("consumer",)
        ),
        "transfer_state": operation(connector.get_transfer, extras=("consumer",)),
        "transfer_request": operation(
            connector.request_transfer,
            aliases=body,
            extras=("_automatic_batch", "consumer", "consumer_expires_at"),
        ),
        "transfer_start": operation(connector.resume_transfer, aliases=body, extras=("consumer",)),
        "transfer_suspension": operation(connector.receive_transfer_suspension, aliases=body, extras=("consumer",)),
        "transfer_completion": operation(connector.receive_transfer_completion, aliases=body, extras=("consumer",)),
        "transfer_termination": operation(connector.receive_transfer_termination, aliases=body, extras=("consumer",)),
    }


@asynccontextmanager
async def _scope(provider: MCDSPProvider, request: OpenAPIRequest):
    """Supply per-request DSP inputs and defer automatic callbacks past a clean response.

    Negotiation and transfer operations receive the party the gate authenticated,
    and the creation operations also its expiry; without one they answer with
    the uniform not-found error.
    """
    extras: dict[str, object] = {}
    kind = error_kind(request.operation.operation_id)
    if kind != "catalog":
        consumer = _CONSUMER.get()
        if consumer is None:
            raise process_not_found(kind, request.path_params.get("providerPid", ""))
        extras["consumer"] = consumer.party
        extras["consumer_expires_at"] = consumer.expires_at
    batch = provider.connector.automatic_batch()
    extras["_automatic_batch"] = batch
    context = OperationContext(extras=extras)
    yield context
    if provider.connector.has_automatic_actions(batch):
        context.after_response = partial(provider.connector.release_automatic, batch)


_MISSING = object()
_FIELD_VALUE = re.compile(r"[\x20-\x7e]+")
"""A non-empty printable-ASCII header field value."""


@dataclass(frozen=True, slots=True)
class _Party:
    """The values the gate validated, used for the rest of the request."""

    party: str
    expires_at: datetime | None


class _ConsumerGate:
    """Authenticate negotiation and transfer requests before anything else reads them.

    For a route under the negotiation or transfer area, the request must carry
    exactly one ``Authorization`` field line that the provider's authenticator
    accepts. Otherwise the authenticator's challenge answers (``401``, or
    ``400`` for a malformed request, with ``WWW-Authenticate``; RFC 6750) before
    anything about the addressed process is looked up. An authenticated party
    must address one of its own processes on every path other than the two
    exact creation paths; otherwise the uniform not-found error answers. Both
    answer before the method or body is examined further. Every response in
    these areas carries ``Cache-Control: no-store``, with one exception: an
    application created with ``debug=True`` answers an unexpected failure with
    Starlette's debug traceback (plain text, or HTML for a browser) instead of
    the JSON ``500`` document, and without that header. Debug mode is for
    development only.

    :param app: Downstream ASGI application.
    :param provider: Provider whose authenticator and connector are consulted.
    """

    def __init__(self, app: ASGIApp, provider: MCDSPProvider) -> None:
        self.app = app
        self.provider = provider

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        kind, provider_pid, creation = classify_route(scope["path"], scope.get("root_path", ""))
        if kind == "catalog":
            await self.app(scope, receive, send)
            return

        async def send_no_store(message: Message) -> None:
            if message["type"] == "http.response.start":
                headers = [(name, value) for name, value in message.get("headers", []) if name != b"cache-control"]
                message = {**message, "headers": [*headers, (b"cache-control", b"no-store")]}
            await send(message)

        authorizations = [
            value.decode("latin-1") for name, value in scope["headers"] if name.lower() == b"authorization"
        ]
        authenticator = self.provider.authenticator
        consumer = authenticator.authenticate(authorizations[0]) if len(authorizations) == 1 else None
        if consumer is None:
            challenge = authenticator.challenge(tuple(authorizations))
            status_code, www_authenticate = challenge.status_code, challenge.www_authenticate
            code, reason = challenge.code, challenge.reason
            if (
                type(status_code) is not int
                or status_code not in (400, 401)
                or not isinstance(www_authenticate, str)
                or not _FIELD_VALUE.fullmatch(www_authenticate)
                or not isinstance(code, str)
                or not isinstance(reason, str)
                or not code
                or not reason
                or not is_json_encodable_text(code)
                or not is_json_encodable_text(reason)
            ):
                raise RuntimeError("the consumer authenticator returned a malformed challenge")
            error = authentication_failed(kind, provider_pid, status_code=status_code, code=code, reason=reason)
            response = JSONResponse(
                error.as_document(), status_code=status_code, headers={"WWW-Authenticate": www_authenticate}
            )
            await response(scope, receive, send_no_store)
            return
        party = _party(consumer)
        if not creation and not await self.provider.connector.owns(kind, provider_pid, party.party):
            response = JSONResponse(process_not_found(kind, provider_pid).as_document(), status_code=404)
            await response(scope, receive, send_no_store)
            return
        token = _CONSUMER.set(party)
        try:
            await self.app(scope, receive, send_no_store)
        finally:
            _CONSUMER.reset(token)


def _party(consumer: object) -> _Party:
    """Snapshot an authenticated party.

    :param consumer: What the authenticator returned for an accepted authorization.
    :return: The validated party identifier and expiry.
    :raises RuntimeError: If the authenticator returned no valid party.
    """
    party = getattr(consumer, "party", None)
    expires_at = getattr(consumer, "expires_at", _MISSING)
    if not isinstance(party, str) or party == "":
        raise RuntimeError("the consumer authenticator returned a malformed party")
    if expires_at is not None and (not isinstance(expires_at, datetime) or expires_at.utcoffset() is None):
        raise RuntimeError("the consumer authenticator returned a malformed expiry")
    return _Party(party, expires_at)


def create_dsp_app(provider: MCDSPProvider, *, debug: bool = False) -> ServeApp:
    """Create a mountable serving application for one DSP provider.

    Routes, methods, body schemas, status codes, and media types are loaded from
    the packaged OpenAPI 3.1 contract. Request and response validation resolves
    only the packaged offline schema registry.

    Negotiation and transfer requests are authenticated first, by the
    provider's authenticator from the request's single ``Authorization`` field
    line, and bound to that party's processes and agreements. A request that
    authenticates no party (missing, duplicated, unrecognised, malformed or
    expired authorization) gets the authenticator's RFC 6750 answer: ``401``,
    or ``400`` for a malformed request, with a ``WWW-Authenticate`` challenge
    and an error document that depends only on the authorization and the
    route. For an authenticated party, a process or agreement of another
    party and an unknown one receive the same ``404`` document (DSP: "If the
    client is not authorized, the Consumer or Provider MUST return an HTTP 404
    (Not Found) response"). The authorization, and for a path addressing a
    provider process also that process's ownership, are checked before the
    method or body is examined. The
    ``agreementId`` of a transfer request is resolved for the party after the
    body passes schema validation, which depends only on the body, and before
    any other check. Every negotiation and transfer response carries
    ``Cache-Control: no-store``. Version discovery and the catalogue need no
    authorization. While the application runs, its lifespan terminates the open
    processes of parties whose authentication has expired (see
    [``terminate_expired``][mc_server.tier2.connector.service.ConnectorService.terminate_expired]). Requests that reach no operation answer with DSP JSON error
    documents (see [``install_route_error_handlers``][mc_server.tier1.api.install_route_error_handlers]).

    :param provider: In-memory provider whose business operations are exposed.
    :param debug: Whether Starlette debug responses are enabled for unexpected failures.
    :return: Mountable serving application with the provider on ``app.state``.
    :raises TypeError: If ``provider`` is not a [``MCDSPProvider``][mc_server.tier2.provider.MCDSPProvider].
    :raises RuntimeError: If the packaged contract uses an unsupported construct.
    """
    if not isinstance(provider, MCDSPProvider):
        raise TypeError("provider must be a MCDSPProvider")

    @asynccontextmanager
    async def lifespan(_app: ServeApp):
        sweep = asyncio.create_task(provider.connector.sweep_expired())
        try:
            yield
        finally:
            sweep.cancel()
            with suppress(asyncio.CancelledError):
                await sweep
            await provider.connector.cancel_automatic()

    contract = mcdsp_contract()
    app = create_openapi_app(
        contract,
        _operations(provider),
        request_error_handler=request_error,
        exception_handlers={DspProtocolError: adapt_protocol_error},
        request_scope=partial(_scope, provider),
        scope_names=("_automatic_batch", "consumer", "consumer_expires_at"),
        lifespan=lifespan,
        debug=debug,
        path_converters={"id": "path"},
    )
    install_route_error_handlers(app)
    app.add_middleware(_ConsumerGate, provider=provider)
    app.state.dsp_provider = provider
    return app


__all__ = ["create_dsp_app"]
