"""Adapt the full DSP Tier 2 contract: the provider's catalogue plus the connector."""

import asyncio
import logging
import re
from collections.abc import Mapping
from contextlib import asynccontextmanager, suppress
from contextvars import ContextVar
from dataclasses import dataclass, field, replace
from datetime import datetime
from functools import partial
from pathlib import Path

from httk.serve import ASGIAppMount, compose_asgi_apps
from httk.serve.http import ServeApp, json_get_app
from httk.serve.http.identifiers import is_json_encodable_text
from httk.serve.http.openapi import (
    OpenAPIRequest,
    OpenAPIRequestError,
    OpenAPIResponse,
    OperationBinding,
    OperationContext,
    create_openapi_app,
    operation,
)
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from mc_server.boundary import RequestBoundary
from mc_server.dsp.errors import (
    DspProtocolError,
    authentication_failed,
    classify_route,
    error_kind,
    process_not_found,
)
from mc_server.dsp.messages import is_visible_ascii_identifier
from mc_server.tier1 import (
    adapt_protocol_error,
    boundary_error_response,
    catalogue_operations,
    install_route_error_handlers,
    origin_version_document,
    request_error,
    route_error_document,
)
from mc_server.well_known import well_known_route

from .connector.service import AutomaticBatch
from .data_plane import DATA_PLANE_PATH, data_plane_app
from .provider import Tier2Provider
from .validation import mcdsp_contract

DSP_DISCOVERY_PATH = "/.well-known/dspace-version"
"""The origin path of DSP version discovery."""

_LOGGER = logging.getLogger(__name__)

_PARTY_MAX_LENGTH = 4096
"""Most characters of the party identifier an authenticator may return.

The bound is fixed, independent of the ``identifier_length`` limit on
consumer-chosen identifiers: the party is server-side state, and a deployment
that tightens message identifiers must not break its own authenticated parties.
"""

_PARTY_LOG_LENGTH = 64
"""Most characters of a malformed party identifier that are logged."""

_RETRY_AFTER_SECONDS = 30
"""``Retry-After`` value, in seconds, of a ``429`` answered when a limit of the connector refuses a request."""


def _operations(provider: Tier2Provider) -> dict[str, OperationBinding]:
    """Bind every contract operation: the provider's catalogue plus the connector.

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
async def _scope(provider: Tier2Provider, request: OpenAPIRequest):
    """Supply per-request DSP inputs and defer automatic callbacks past a clean response.

    Negotiation and transfer operations receive the party the gate authenticated,
    and the creation operations also its expiry; without one they answer with
    the uniform not-found error.
    """
    extras: dict[str, object] = {}
    kind = error_kind(request.operation.operation_id)
    consumer = _CONSUMER.get()
    if kind != "catalog":
        if consumer is None:
            raise process_not_found(kind)
        extras["consumer"] = consumer.party
        extras["consumer_expires_at"] = consumer.expires_at
    batch = provider.connector.automatic_batch()
    extras["_automatic_batch"] = batch
    if consumer is not None:
        # The gate gives back the admissions of callbacks whose response is never sent.
        consumer.batches.append(batch)
    context = OperationContext(extras=extras)
    try:
        yield context
    except BaseException:
        provider.connector._discard_automatic(batch)
        raise
    if provider.connector.has_automatic_actions(batch):
        context.after_response = partial(provider.connector.release_automatic, batch)


_MISSING = object()
_FIELD_VALUE = re.compile(r"[\x20-\x7e]+")
"""A non-empty printable-ASCII header field value."""


@dataclass(frozen=True, slots=True)
class _Party:
    """The values the gate validated, used for the rest of the request.

    ``process`` holds the stored ``providerPid`` and ``consumerPid`` of the
    process the request addresses, once the gate has resolved it as the
    party's own; it is ``None`` on the creation paths. ``batches`` collects the
    request's automatic-callback holders, whose admissions the gate gives
    back if the response never releases them.
    """

    party: str
    expires_at: datetime | None
    process: tuple[str, str] | None = None
    batches: list[AutomaticBatch] = field(default_factory=list)


_CONSUMER: ContextVar[_Party | None] = ContextVar("mc_server_tier2_consumer", default=None)
"""Party authenticated by the gate for the request being served."""


def _own_process() -> tuple[str, str]:
    """Return the stored identifiers of the process the gate resolved for its own party, or empty ones."""
    consumer = _CONSUMER.get()
    if consumer is None or consumer.process is None:
        return "", ""
    return consumer.process


def _request_error(error: OpenAPIRequestError) -> OpenAPIResponse:
    """Answer an adapter request failure with a fixed-text DSP error carrying only the party's own pids."""
    return request_error(error, _own_process())


def _adapt_protocol_error(error: Exception, request: OpenAPIRequest) -> OpenAPIResponse:
    """Answer a DSP protocol exception, carrying no process identifier but the party's own; a ``429`` carries ``Retry-After``."""
    response = adapt_protocol_error(error, request, _own_process())
    if response.status == 429:
        return replace(response, headers={**response.headers, "Retry-After": str(_RETRY_AFTER_SECONDS)})
    return response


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

    def __init__(self, app: ASGIApp, provider: Tier2Provider) -> None:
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
            error = authentication_failed(kind, status_code=status_code, code=code, reason=reason)
            response = JSONResponse(
                error.as_document(), status_code=status_code, headers={"WWW-Authenticate": www_authenticate}
            )
            await response(scope, receive, send_no_store)
            return
        party = _party(consumer)
        if not is_visible_ascii_identifier(party.party, _PARTY_MAX_LENGTH):
            # An authenticator bug, not a client error: the party must be a bounded visible-ASCII identifier.
            _LOGGER.error(
                "the consumer authenticator returned a party that is not a bounded visible-ASCII identifier: %r",
                party.party[:_PARTY_LOG_LENGTH],
            )
            document, headers = route_error_document(
                classify_route(scope["path"], scope.get("root_path", "")), 500, "internal-error", "internal error"
            )
            await JSONResponse(document, status_code=500, headers=headers)(scope, receive, send_no_store)
            return
        if not creation:
            process = await self.provider.connector.owned_pids(kind, provider_pid, party.party)
            if process is None:
                response = JSONResponse(process_not_found(kind).as_document(), status_code=404)
                await response(scope, receive, send_no_store)
                return
            party = _Party(party.party, party.expires_at, process)
        token = _CONSUMER.set(party)
        try:
            await self.app(scope, receive, send_no_store)
        finally:
            _CONSUMER.reset(token)
            # A response's post-send hook releases its callbacks inside the call above;
            # those of a response that failed or was never sent are given back here.
            for batch in party.batches:
                self.provider.connector._discard_automatic(batch)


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


def create_tier2_app(
    provider: Tier2Provider,
    *,
    data_files: Mapping[str, tuple[str, Path]] | None = None,
    debug: bool = False,
) -> ServeApp:
    """Create a mountable serving application for one DSP provider, with its data plane.

    The application serves the DSP endpoints and, at
    [``DATA_PLANE_PATH``][mc_server.tier2.data_plane.DATA_PLANE_PATH]
    (``/data``), the provider's own data plane (see
    [``mc_server.tier2.data_plane``][mc_server.tier2.data_plane]), which
    serves ``data_files`` to started transfers. A dataset obtained only through
    the provider therefore has its access URL below ``<mount>/data``. The data
    plane answers in its own RFC 6750 style; nothing below describes it.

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
    authorization. A malformed answer from the authenticator is an internal
    error, including a party identifier that is not 1 to 4096 visible ASCII
    characters, a fixed bound independent of the ``identifier_length`` limit;
    it is logged.

    No response carries a value taken from the request. Error reasons are fixed
    server text, and a negotiation or transfer error document carries in
    ``providerPid`` and ``consumerPid`` only the identifiers stored on the
    authenticated party's own process that the path addresses; otherwise both
    are ``""``. The single exception is protocol-required: a party's own
    ``consumerPid``, which it chose, appears in the documents of its own
    processes. The OpenAPI adapter reads a request body within the
    ``request_body_bytes`` of
    [``limits``][mc_server.tier2.provider.Tier2Provider.limits] (``413``
    beyond it) and parses it as strict JSON within their ``json_depth``: a
    body nested deeper, or holding a non-finite number or a lone surrogate,
    answers ``400``. The application's request boundary (see
    [``RequestBoundary``][mc_server.boundary.RequestBoundary]) refuses a path
    holding a control character, a malformed ``Content-Length`` and a body over
    ``request_body_bytes`` before anything else, with the DSP error document of
    the path's area (see
    [``boundary_error_response``][mc_server.tier1.api.boundary_error_response]).
    Mount it at the path of the provider's access-service endpoint URL
    without its version (``dsp_mount`` of its configuration). A
    request that the connector's process or pending-callback limits refuse
    answers ``429`` with ``Retry-After: 30`` (see
    [``request_negotiation``][mc_server.tier2.connector.service.ConnectorService.request_negotiation]);
    the automatic callbacks of a response that fails or is never sent are not
    scheduled, and their admission is given back. While the application runs,
    its lifespan evicts the records that the retention limits no longer keep
    and terminates the open processes of parties whose authentication has
    expired (see
    [``sweep_expired``][mc_server.tier2.connector.service.ConnectorService.sweep_expired]).
    Several applications may serve one provider; when the last of them shuts
    down, the connector's own default callback poster is closed and
    replaced, so that a restarted
    application still delivers callbacks. Requests that reach no operation answer with DSP JSON error
    documents (see [``install_route_error_handlers``][mc_server.tier1.api.install_route_error_handlers]).

    :param provider: In-memory provider whose business operations are exposed.
    :param data_files: Request paths relative to ``/data`` (such as
        ``/dataset4.csv``), each mapped to the dataset identifier it belongs
        to and the file served; by default none.
    :param debug: Whether Starlette debug responses are enabled for unexpected
        failures. Starlette's debug page renders request data, so this is for
        development only.
    :return: Mountable serving application with the provider on ``app.state``.
    :raises TypeError: If ``provider`` is not a [``Tier2Provider``][mc_server.tier2.provider.Tier2Provider],
        or an entry of ``data_files`` is malformed.
    :raises ValueError: If a ``data_files`` path is not a single absolute path.
    :raises RuntimeError: If the packaged contract uses an unsupported construct.
    """
    if not isinstance(provider, Tier2Provider):
        raise TypeError("provider must be a Tier2Provider")
    data_plane = data_plane_app(provider, data_files or {})
    app = compose_asgi_apps(
        [ASGIAppMount(DATA_PLANE_PATH, data_plane)], root=ASGIAppMount("/", _dsp_app(provider, debug=debug))
    )
    app.state.dsp_provider = provider
    return app


def _dsp_app(provider: Tier2Provider, *, debug: bool) -> ServeApp:
    """Create the DSP endpoints of [``create_tier2_app``][mc_server.tier2.api.create_tier2_app], without the data plane."""

    @asynccontextmanager
    async def lifespan(_app: ServeApp):
        connector = provider.connector
        connector._application_started()
        sweep: asyncio.Task[None] | None = None
        try:
            sweep = asyncio.create_task(connector.sweep_expired())
            yield
        finally:
            try:
                if sweep is not None:
                    sweep.cancel()
                    with suppress(asyncio.CancelledError):
                        await sweep
                await connector.cancel_automatic()
            finally:
                connector._application_stopped()

    contract = mcdsp_contract()
    app = create_openapi_app(
        contract,
        _operations(provider),
        request_error_handler=_request_error,
        exception_handlers={DspProtocolError: _adapt_protocol_error},
        limits={
            "request_body_bytes": provider.limits["request_body_bytes"],
            "json_depth": provider.limits["json_depth"],
        },
        request_scope=partial(_scope, provider),
        scope_names=("_automatic_batch", "consumer", "consumer_expires_at"),
        lifespan=lifespan,
        debug=debug,
        path_converters={"id": "path"},
    )
    install_route_error_handlers(app, _own_process)
    app.add_middleware(_ConsumerGate, provider=provider)
    app.add_middleware(
        RequestBoundary,
        request_body_bytes=provider.limits["request_body_bytes"],
        error_response=boundary_error_response,
    )
    return app


def create_tier2_discovery_app(provider: Tier2Provider) -> ServeApp:
    """Create the application answering DSP version discovery at the origin, ``/.well-known/dspace-version``.

    The document is the provider's
    [``version_document``][mc_server.tier2.provider.Tier2Provider.version_document],
    with its authenticator's ``auth``, and its ``path`` relative to the origin:
    prefixed with the path where the caller
    mounts the provider's [``create_tier2_app``][mc_server.tier2.api.create_tier2_app],
    which also answers version discovery below that root. RFC 8615 places
    well-known URIs at the origin root. ``GET`` and ``HEAD`` only. The
    application serves ``/dspace-version``: mount it at ``/.well-known`` with
    [``create_well_known_app``][mc_server.well_known.create_well_known_app].

    :param provider: The Tier 2 provider.
    :return: Application serving the discovery document, read live.
    :raises TypeError: If ``provider`` is not a [``Tier2Provider``][mc_server.tier2.provider.Tier2Provider].
    """
    if not isinstance(provider, Tier2Provider):
        raise TypeError("provider must be a Tier2Provider")
    return json_get_app(
        lambda: origin_version_document(provider.version_document(), provider.config.dsp_mount),
        path=well_known_route(DSP_DISCOVERY_PATH),
    )


__all__ = ["DSP_DISCOVERY_PATH", "create_tier2_app", "create_tier2_discovery_app"]
