"""Serve the Materials Commons tiers from an httk store.

[``create_app``][mc_server.server.create_app] composes one deployment of the
tiers from a caller-owned store holding the DSP publication family
([``MCDSPPublicationRecord``][mc_server.publications.MCDSPPublicationRecord]
entries), and [``serve``][mc_server.server.serve] runs it. Which tiers are
served is a parameter; every tier builds on Tier 1:

- Tier 1: the Tier 1 catalogue of the store's Tier 1-conforming datasets,
  its endpoints at ``/mc-tier1/2025-1``. Tier 1 uses the DSP catalogue schema
  but makes no DSP conformance claim, so it lies outside the DSP connector
  root, and its version discovery is ``/.well-known/mc-tier1`` only, never a
  DSP ``/.well-known/dspace-version``.
- With Tier 2: the DSP connector root ``/dsp``, with the Tier 2 provider at
  ``/dsp/2025-1``, whose catalogue holds every dataset of the store and which
  adds contract negotiation and transfer, bound to the parties that the
  deployment's authenticator identifies. The provider's own data plane, if
  given files, is at ``/data``.
- With Tier 0: the Tier 0 DCAT-AP catalogue, a static-capable ``GET`` of the
  complete Tier 1 catalogue under the DCAT-AP context, at the path of the
  DCAT-AP companion service that the store declares, and the Tier 0 well-known
  discovery document at the origin root.

Public data files, if given, are served under ``/files``. With Tier 2, the
origin root also answers DSP version discovery with the provider's entry, its
path relative to the origin, as RFC 8615 places well-known URIs at the origin
root.

Further services, such as the endpoints of the protocol that issues the
authenticator's credentials, are served as [``Endpoint``][mc_server.server.Endpoint]s
at exact paths of their own; the server knows nothing about them beyond that.

Every request first passes the [``RequestBoundary``][mc_server.boundary.RequestBoundary]:
a decoded path containing a control character never reaches routing, and a
request body over the ``request_body_bytes`` limit is refused, both answered
at an endpoint in its own error format, under ``/dsp`` and ``/mc-tier1``
with the DSP error document of the path's area, and elsewhere with fixed plain
text. No response carries a value taken from the request;
the single exception is a consumer's own ``consumerPid`` in the documents of its
own processes. A bare mount path redirects to its trailing-slash form with
a ``Location`` built from the deployment's ``root_path`` only (*httk-serve*'s
``compose_asgi_apps``), so no ``Location`` header is ever built from the
request's ``Host``.
"""

from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from urllib.parse import urlsplit

from httk.serve import ASGIAppMount, compose_asgi_apps
from httk.serve.http import ServeApp, create_file_map_app
from httk.serve.http.webhook import WebhookSender
from httk.serve.jsondata import JsonValue
from httk.store import EntryStore
from starlette.responses import JSONResponse, PlainTextResponse, Response
from starlette.routing import Route
from starlette.types import ASGIApp, Receive, Scope, Send

from mc_server.boundary import RequestBoundary
from mc_server.limits import Limits, resolve_limits
from mc_server.tier0 import (
    DCAT_AP_3_0_1_PROFILE,
    MATERIALS_COMMONS_DCAT_AP_TIER0_PROFILE,
    DcatAPDiscoveryService,
    create_dcat_ap_get_app,
    create_discovery_app,
)
from mc_server.tier1 import Tier1Config, create_tier1_app
from mc_server.tier1.catalogue import CatalogService
from mc_server.tier1.models import DcatDataServiceProfile
from mc_server.tier2 import MCDSPProvider, create_data_plane_app, create_dsp_app
from mc_server.tier2.authentication import ConsumerAuthenticator

_DSP_MOUNT = "/dsp"
_TIER1_MOUNT = "/mc-tier1"
_FILES_MOUNT = "/files"
_DATA_MOUNT = "/data"
_VERSION_DISCOVERY_PATH = "/.well-known/dspace-version"
_TIER1_DISCOVERY_PATH = "/.well-known/mc-tier1"
_TIER0_DISCOVERY_PATH = "/.well-known/mc-dcat-ap"
_TIERS = frozenset({0, 1, 2})


@dataclass(frozen=True, slots=True)
class CatalogueDescription:
    """Identify and describe one served DSP catalogue and its DSP access service.

    :param catalog_id: Absolute IRI of the catalogue.
    :param catalog_title: Human-readable catalogue title.
    :param catalog_description: Human-readable catalogue description.
    :param service_id: Absolute IRI of the catalogue's DSP access service.
    :param service_title: Human-readable access-service title.
    """

    catalog_id: str
    catalog_title: str
    catalog_description: str
    service_id: str
    service_title: str

    def config(self, public_base_url: str, participant_id: str, dsp_mount: str) -> Tier1Config:
        """Return the catalogue configuration for one mount of this description.

        :param public_base_url: Public HTTPS origin of the deployment.
        :param participant_id: Provider participant identifier.
        :param dsp_mount: Root-relative path at which the catalogue's DSP root is mounted.
        :return: Validated configuration, offering DCAT-AP by ``Accept`` profile.
        :raises TypeError: If a value has the wrong type.
        :raises ValueError: If a value is malformed.
        """
        return Tier1Config(
            public_base_url=public_base_url,
            service_id=self.service_id,
            service_title=self.service_title,
            participant_id=participant_id,
            catalog_id=self.catalog_id,
            catalog_title=self.catalog_title,
            catalog_description=self.catalog_description,
            dsp_mount=dsp_mount,
            dcat_ap_content_negotiation=True,
        )


class _ExactEndpoint:
    """Pass a request to an endpoint's ASGI application unchanged.

    A route given a plain function takes it for a request handler, restricted
    to ``GET``; given this object, it passes every method through as ASGI.
    """

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        await self.app(scope, receive, send)


class _OriginVersionDiscovery:
    """Serve a version-discovery document at the origin root (RFC 8615).

    The document lists the entries of the given roots' version documents, in
    the order given, each ``path`` prefixed with its root's mount so that it is
    relative to the origin. It is a plain ASGI application, so
    that the route placing it takes every method: it answers ``405`` itself to
    all but ``GET`` and ``HEAD``, which a method-restricted route would instead
    let fall through to the root mount's ``404``.
    """

    def __init__(self, roots: Sequence[tuple[Callable[[], dict[str, JsonValue]], str]]) -> None:
        self.roots = tuple(roots)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["method"] in ("GET", "HEAD"):
            entries: list[JsonValue] = []
            for document, mount in self.roots:
                versions = document()["protocolVersions"]
                assert isinstance(versions, list)
                for entry in versions:
                    assert isinstance(entry, dict)
                    entries.append({**entry, "path": f"{mount}{entry['path']}"})
            response: Response = JSONResponse({"protocolVersions": entries})
        else:
            response = PlainTextResponse("Method Not Allowed", status_code=405, headers={"Allow": "GET, HEAD"})
        await response(scope, receive, send)


def _companion(catalogue: CatalogService) -> DcatDataServiceProfile | None:
    """Return the Tier 0 DCAT-AP companion service the catalogue lists, if any."""
    matching = [
        service
        for service in catalogue.profile.dcat_data_services
        if MATERIALS_COMMONS_DCAT_AP_TIER0_PROFILE in service.conforms_to
        and DCAT_AP_3_0_1_PROFILE in service.conforms_to
    ]
    if len(matching) > 1:
        raise ValueError("the Tier 1 catalogue lists more than one DCAT-AP companion service")
    return matching[0] if matching else None


def _dcat_ap_discovery(catalogue: CatalogService) -> DcatAPDiscoveryService:
    """Declare the Tier 0 companion catalogue.

    The declaration carries no ``dspVersionDiscovery``: Tier 0 requires that URL
    to be a DSP ``/.well-known/dspace-version``, and the Tier 1 catalogue,
    which makes no DSP conformance claim, is discovered at
    ``/.well-known/mc-tier1`` instead. The Tier 0 catalogue still lists the
    Tier 1 service and its endpoint URL.
    """
    service = _companion(catalogue)
    if service is None:
        raise RuntimeError("the Tier 1 catalogue no longer lists its DCAT-AP companion service")
    return DcatAPDiscoveryService(
        endpoint=service.endpoint_url,
        catalogue_id=catalogue.profile.id,
        service_id=service.id,
    )


def _tier0_mount(catalogue: CatalogService, public_base_url: str) -> str:
    """Return the path at which the store's DCAT-AP companion service is served.

    :param catalogue: The Tier 1 catalogue, listing the companion service.
    :param public_base_url: The deployment's validated public origin.
    :return: The root-relative mount path, without a trailing slash.
    :raises ValueError: If the catalogue lists no companion service, or its
        endpoint is not a path of this deployment's origin.
    """
    service = _companion(catalogue)
    if service is None:
        raise ValueError("Tier 0 needs a DCAT-AP companion service record in the store")
    endpoint = service.endpoint_url
    path = urlsplit(endpoint).path.rstrip("/")
    if not endpoint.startswith(public_base_url + "/") or not path or urlsplit(endpoint).query:
        raise ValueError("the DCAT-AP companion service's endpoint must be a path below public_base_url")
    reserved = (_DSP_MOUNT, _TIER1_MOUNT, _FILES_MOUNT, _DATA_MOUNT)
    if path in reserved or path.startswith(tuple(f"{mount}/" for mount in reserved)):
        raise ValueError("the DCAT-AP companion service's endpoint must not lie below another mount")
    return path


@dataclass(frozen=True, slots=True)
class Tier2Description:
    """Describe the Tier 2 DSP provider: its catalogue, how it authenticates consumers, and its data plane.

    :param catalogue: The provider's own catalogue, which lists every dataset
        of the store.
    :param authenticator: Identifies the consumer party behind each
        negotiation and transfer request from its ``Authorization`` header, and
        supplies the ``auth`` object of the provider's version-discovery entry
        (see [``ConsumerAuthenticator``][mc_server.tier2.authentication.ConsumerAuthenticator]).
        Whatever issues its credentials is served separately, for example as
        [``Endpoint``][mc_server.server.Endpoint]s of the deployment.
    :param data_plane_files: Files of datasets obtained only through the
        provider, served under ``/data`` to a started transfer's credential, by
        path below it, each with its dataset identifier (see
        [``create_data_plane_app``][mc_server.tier2.data_plane.create_data_plane_app]).
    """

    catalogue: CatalogueDescription
    authenticator: ConsumerAuthenticator
    data_plane_files: Mapping[str, tuple[str, str | Path]] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class Endpoint:
    """An application served at one exact origin-relative path, ahead of the tiers.

    The application receives the request unchanged, so it routes on the full
    path. Use one entry per path of an application that serves several.

    :param path: The exact path, such as ``/mc-anonymous-session``.
    :param app: The ASGI application answering it, with every method.
    :param error_response: Builds the request boundary's answer at this path
        to a status (``400``, ``404`` or ``413``), in the endpoint's own error
        format; by default the boundary answers in plain text.
    :raises ValueError: If ``path`` is not a canonical absolute path.
    """

    path: str
    app: ASGIApp
    error_response: Callable[[int], Response] | None = None

    def __post_init__(self) -> None:
        if (
            not isinstance(self.path, str)
            or not self.path.startswith("/")
            or self.path == "/"
            or self.path.endswith("/")
        ):
            raise ValueError("an endpoint path must be a canonical absolute path")


@dataclass(frozen=True, slots=True)
class Deployment:
    """Describe what one server serves: a publication store, its catalogues, the tiers and the files.

    Every tier builds on Tier 1, so ``tiers`` always holds 1:

    - ``{1}``: the Tier 1 catalogue of the store's Tier 1-conforming datasets
      at ``/mc-tier1``;
    - with 2: the Tier 2 DSP provider at ``/dsp``, described by ``tier2``;
    - with 0: the Tier 0 DCAT-AP catalogue, at the path of the DCAT-AP
      companion service the store declares, and its well-known discovery.

    :param store: Store configured with the publication declaration, such as
        one from [``create_publication_store``][mc_server.publications.create_publication_store];
        its dataset and service publications are served, read live.
    :param public_base_url: Public HTTPS origin, in visible ASCII.
    :param participant_id: Absolute IRI of the providing participant.
    :param tier1: The Tier 1 catalogue.
    :param tier2: The Tier 2 provider; given exactly when ``tiers`` holds 2.
    :param tiers: The tiers to serve: 1, and optionally 0 and 2.
    :param files: Public files served under ``/files``, by path below it, such
        as ``{"/dataset1.csv": path}``; a distribution's download URL names them.
    :param endpoints: Further applications at exact paths, served ahead of the
        tiers, such as the endpoints issuing the Tier 2 authenticator's
        credentials.
    :raises ValueError: If ``tiers`` lacks 1 or names another tier, ``tier2``
        is given without Tier 2 or missing with it, or two endpoints, or an
        endpoint and one of the server's well-known documents, share a path.
    """

    store: EntryStore
    public_base_url: str
    participant_id: str
    tier1: CatalogueDescription
    tier2: Tier2Description | None = None
    tiers: Collection[int] = frozenset({0, 1, 2})
    files: Mapping[str, str | Path] = field(default_factory=dict)
    endpoints: Sequence[Endpoint] = ()

    def __post_init__(self) -> None:
        tiers = frozenset(self.tiers)
        object.__setattr__(self, "tiers", tiers)
        if not tiers <= _TIERS or 1 not in tiers:
            raise ValueError("tiers must hold 1, and optionally 0 and 2")
        if (2 in tiers) != (self.tier2 is not None):
            raise ValueError("tier2 describes the Tier 2 provider: give it exactly when tiers holds 2")
        endpoints = tuple(self.endpoints)
        object.__setattr__(self, "endpoints", endpoints)
        paths = [endpoint.path for endpoint in endpoints]
        own = {_VERSION_DISCOVERY_PATH, _TIER1_DISCOVERY_PATH, _TIER0_DISCOVERY_PATH}
        if len(set(paths)) != len(paths) or own & set(paths):
            raise ValueError("every endpoint needs a path of its own, apart from the server's well-known documents")


def create_app(
    deployment: Deployment,
    *,
    limits: Limits | None = None,
    allow_private_callback_addresses: bool = False,
    callback_sender: WebhookSender | None = None,
    utc_clock: Callable[[], datetime] | None = None,
) -> ServeApp:
    """Compose the Materials Commons tiers that ``deployment`` describes, without running them.

    The store is read live: a publication saved after construction appears in
    the catalogues at once. The Tier 0 catalogue is mounted at the path of the
    DCAT-AP companion service the store declares at construction.

    :param deployment: What to serve.
    :param limits: Partial [``Limits``][mc_server.limits.Limits], resolved once
        against [``DEFAULT_LIMITS``][mc_server.limits.DEFAULT_LIMITS] and passed
        to the request boundary, the Tier 1 catalogue and the Tier 2 provider.
    :param allow_private_callback_addresses: Admit consumer callback addresses
        on private, loopback or other rejected addresses and ``localhost``; for
        tests and closed networks only (see
        [``MCDSPProvider``][mc_server.tier2.provider.MCDSPProvider]). Tier 2 only.
    :param callback_sender: Optional callback transport for controlled
        deployments or tests. Tier 2 only.
    :param utc_clock: Optional source of the current aware UTC time, for
        agreement timestamps and to decide which consumers' authentication has
        expired; by default the system clock. Give the clock of the
        authenticator, such as a fixed one in tests. Tier 2 only.
    :return: Composed ASGI application, exposing ``app.state.store``,
        ``app.state.catalogue`` (the Tier 1 catalogue), and with Tier 2
        ``app.state.provider`` (otherwise ``None``).
    :raises TypeError: If ``deployment`` is not a
        [``Deployment``][mc_server.server.Deployment], or a limit is not an ``int``.
    :raises ValueError: If Tier 0 is served without exactly one DCAT-AP
        companion service in the store or the store declares one without Tier
        0, ``limits`` names an unknown limit or a non-positive value,
        ``public_base_url`` is not a visible-ASCII HTTPS origin, or an
        endpoint's path lies at or below a path the tiers or files serve.
    """
    if not isinstance(deployment, Deployment):
        raise TypeError("deployment must be a Deployment")
    store = deployment.store
    participant_id = deployment.participant_id
    tier1 = deployment.tier1
    tier2 = deployment.tier2
    served = deployment.tiers
    files = deployment.files
    resolved_limits = resolve_limits(limits)
    base = deployment.public_base_url.rstrip("/")
    provider: MCDSPProvider | None = None
    mounts: list[ASGIAppMount] = []
    if tier2 is not None:
        provider = MCDSPProvider(
            tier2.catalogue.config(base, participant_id, _DSP_MOUNT),
            tier1_config=tier1.config(base, participant_id, _TIER1_MOUNT),
            authenticator=tier2.authenticator,
            store=store,
            callback_sender=callback_sender,
            utc_clock=utc_clock,
            limits=resolved_limits,
            allow_private_callback_addresses=allow_private_callback_addresses,
        )
        catalogue = provider.tier1_catalog
        mounts.append(ASGIAppMount(_DSP_MOUNT, create_dsp_app(provider)))
        mounts.append(ASGIAppMount(_TIER1_MOUNT, create_tier1_app(catalogue, limits=resolved_limits)))
        if tier2.data_plane_files:
            data_plane_files = {path: (dataset, Path(file)) for path, (dataset, file) in tier2.data_plane_files.items()}
            mounts.append(ASGIAppMount(_DATA_MOUNT, create_data_plane_app(provider, data_plane_files)))
        dsp_roots: tuple[str, ...] = (_DSP_MOUNT, _TIER1_MOUNT)
    else:
        catalogue = CatalogService(tier1.config(base, participant_id, _TIER1_MOUNT), store=store)
        mounts.append(ASGIAppMount(_TIER1_MOUNT, create_tier1_app(catalogue, limits=resolved_limits)))
        dsp_roots = (_TIER1_MOUNT,)
    if files:
        mounts.append(ASGIAppMount(_FILES_MOUNT, create_file_map_app(dict(files))))
    root = None
    if 0 in served:
        tier0_mount = _tier0_mount(catalogue, catalogue.config.public_base_url)
        mounts.append(ASGIAppMount(tier0_mount, create_dcat_ap_get_app(catalogue.dcat_catalogue)))
        root = ASGIAppMount("/", create_discovery_app(lambda: _dcat_ap_discovery(catalogue)))
    elif _companion(catalogue) is not None:
        raise ValueError("the store declares a DCAT-AP companion service, but Tier 0 is not served")
    for endpoint in deployment.endpoints:
        if any(endpoint.path == mount.path or endpoint.path.startswith(mount.path + "/") for mount in mounts):
            raise ValueError("an endpoint path must lie outside the paths the tiers and files serve")
    app = compose_asgi_apps(mounts, root=root)
    # Exact-path routes ahead of the mounts, which would otherwise take them: the
    # root mount answers 404 for any path the other mounts leave.
    exact_routes = [Route(endpoint.path, endpoint=_ExactEndpoint(endpoint.app)) for endpoint in deployment.endpoints]
    tier1_discovery = _OriginVersionDiscovery([(catalogue.version_document, _TIER1_MOUNT)])
    exact_routes.append(Route(_TIER1_DISCOVERY_PATH, endpoint=tier1_discovery))
    if provider is not None:
        dsp_discovery = _OriginVersionDiscovery([(provider.version_document, _DSP_MOUNT)])
        exact_routes.append(Route(_VERSION_DISCOVERY_PATH, endpoint=dsp_discovery))
    app.router.routes[:0] = exact_routes
    app.add_middleware(
        RequestBoundary,
        request_body_bytes=resolved_limits["request_body_bytes"],
        dsp_roots=dsp_roots,
        error_responses={
            endpoint.path: endpoint.error_response
            for endpoint in deployment.endpoints
            if endpoint.error_response is not None
        },
    )
    app.state.store = store
    app.state.catalogue = catalogue
    app.state.provider = provider
    return app


def serve(
    deployment: Deployment,
    *,
    host: str = "127.0.0.1",
    port: int = 8000,
    limits: Limits | None = None,
    allow_private_callback_addresses: bool = False,
    utc_clock: Callable[[], datetime] | None = None,
) -> None:
    """Serve what ``deployment`` describes with uvicorn until interrupted.

    The server speaks plain HTTP; run it behind an HTTPS-terminating proxy that
    serves the deployment's ``public_base_url``.

    :param deployment: What to serve.
    :param host: Interface to listen on.
    :param port: Port to listen on.
    :param limits: Partial [``Limits``][mc_server.limits.Limits].
    :param allow_private_callback_addresses: Admit private consumer callback
        addresses; for tests and closed networks only.
    :param utc_clock: Optional clock of the Tier 2 provider (see
        [``create_app``][mc_server.server.create_app]).
    """
    import uvicorn

    app = create_app(
        deployment,
        limits=limits,
        allow_private_callback_addresses=allow_private_callback_addresses,
        utc_clock=utc_clock,
    )
    uvicorn.run(app, host=host, port=port)


__all__ = ["CatalogueDescription", "Deployment", "Endpoint", "Tier2Description", "create_app", "serve"]
