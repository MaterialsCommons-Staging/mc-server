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
  adds contract negotiation and transfer bound to anonymous-session bearer
  tokens issued by ``POST /dsp/session``. The provider's own data plane, if
  given files, is at ``/data``.
- With Tier 0: the Tier 0 DCAT-AP catalogue, a static-capable ``GET`` of the
  complete Tier 1 catalogue under the DCAT-AP context, at the path of the
  DCAT-AP companion service that the store declares, and the Tier 0 well-known
  discovery document at the origin root.

Public data files, if given, are served under ``/files``. With Tier 2, the
origin root also answers DSP version discovery with the provider's entry, its
path relative to the origin, as RFC 8615 places well-known URIs at the origin
root.

The session endpoint is ``<root>/session`` for the version-discovery root
``<root>`` (``/dsp``); it lies outside the versioned DSP paths and needs no
authorization.

Every request first passes the [``RequestBoundary``][mc_server.boundary.RequestBoundary]:
a decoded path containing a control character never reaches routing, and a
request body over the ``request_body_bytes`` limit is refused, both answered
at the session endpoint with its ``{"error"}`` object, otherwise under ``/dsp``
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

from mc_server.anonymous_session import AnonymousSessions, create_anonymous_session_app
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

_DSP_MOUNT = "/dsp"
_TIER1_MOUNT = "/mc-tier1"
_SESSION_PATH = "/dsp/session"
_FILES_MOUNT = "/files"
_DATA_MOUNT = "/data"
_NO_STORE = {"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"}
_VERSION_DISCOVERY_PATH = "/.well-known/dspace-version"
_TIER1_DISCOVERY_PATH = "/.well-known/mc-tier1"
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


def _route_path(scope: Scope) -> str:
    """Return the request path relative to the application's mount point, as routing sees it."""
    path: str = scope["path"]
    root_path: str = scope.get("root_path", "")
    if root_path and (path == root_path or path.startswith(root_path + "/")):
        return path[len(root_path) :]
    return path


class _SessionEndpoint:
    """Serve the session application at exactly ``/dsp/session`` below the mount point.

    The session application serves ``/session`` relative to its ``root_path``,
    so it receives the DSP connector root ``/dsp`` added to the ``root_path``,
    as a mount at ``/dsp`` would give it. The placing route also matches the
    path followed by a newline, which a regular expression ``$`` admits; that
    and any other path answer ``404``.
    """

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if _route_path(scope) == _SESSION_PATH:
            root_path = str(scope.get("root_path", "")) + _DSP_MOUNT
            await self.app({**scope, "root_path": root_path}, receive, send)
            return
        await JSONResponse({"error": "not_found"}, status_code=404, headers=_NO_STORE)(scope, receive, send)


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
class Deployment:
    """Describe what one server serves: a publication store, its catalogues, the tiers and the files.

    Every tier builds on Tier 1, so ``tiers`` always holds 1:

    - ``{1}``: the Tier 1 catalogue of the store's Tier 1-conforming datasets
      at ``/mc-tier1``;
    - with 2: the Tier 2 DSP provider at ``/dsp``, described by ``tier2``,
      whose catalogue lists every dataset of the store;
    - with 0: the Tier 0 DCAT-AP catalogue, at the path of the DCAT-AP
      companion service the store declares, and its well-known discovery.

    :param store: Store configured with the publication declaration, such as
        one from [``create_publication_store``][mc_server.publications.create_publication_store];
        its dataset and service publications are served, read live.
    :param public_base_url: Public HTTPS origin, in visible ASCII.
    :param participant_id: Absolute IRI of the providing participant.
    :param tier1: The Tier 1 catalogue.
    :param tier2: The Tier 2 provider's catalogue, which lists every dataset of
        the store; given exactly when ``tiers`` holds 2.
    :param tiers: The tiers to serve: 1, and optionally 0 and 2.
    :param files: Public files served under ``/files``, by path below it, such
        as ``{"/dataset1.csv": path}``; a distribution's download URL names them.
    :param data_plane_files: Files of datasets obtained only through the Tier 2
        provider, served under ``/data`` to a started transfer's credential, by
        path below it, each with its dataset identifier (see
        [``create_data_plane_app``][mc_server.tier2.data_plane.create_data_plane_app]).
        Tier 2 only.
    :raises ValueError: If ``tiers`` lacks 1 or names another tier, or
        ``tier2`` or ``data_plane_files`` is given without Tier 2, or ``tier2``
        is missing with it.
    """

    store: EntryStore
    public_base_url: str
    participant_id: str
    tier1: CatalogueDescription
    tier2: CatalogueDescription | None = None
    tiers: Collection[int] = frozenset({0, 1, 2})
    files: Mapping[str, str | Path] = field(default_factory=dict)
    data_plane_files: Mapping[str, tuple[str, str | Path]] = field(default_factory=dict)

    def __post_init__(self) -> None:
        tiers = frozenset(self.tiers)
        object.__setattr__(self, "tiers", tiers)
        if not tiers <= _TIERS or 1 not in tiers:
            raise ValueError("tiers must hold 1, and optionally 0 and 2")
        if (2 in tiers) != (self.tier2 is not None):
            raise ValueError("tier2 describes the Tier 2 catalogue: give it exactly when tiers holds 2")
        if self.data_plane_files and 2 not in tiers:
            raise ValueError("data_plane_files are served only by the Tier 2 provider")


def create_app(
    deployment: Deployment,
    *,
    limits: Limits | None = None,
    allow_private_callback_addresses: bool = False,
    callback_sender: WebhookSender | None = None,
    sessions: AnonymousSessions | None = None,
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
    :param sessions: Optional anonymous-session issuer, for example with a fixed key
        and clock in tests; by default one with a random per-process key. The
        Tier 2 connector shares its clock, for agreement timestamps and to
        decide which sessions have expired. Tier 2 only.
    :return: Composed ASGI application, exposing ``app.state.store``,
        ``app.state.catalogue`` (the Tier 1 catalogue), and with Tier 2
        ``app.state.provider`` and ``app.state.sessions`` (otherwise ``None``).
    :raises TypeError: If ``deployment`` is not a
        [``Deployment``][mc_server.server.Deployment], or a limit is not an ``int``.
    :raises ValueError: If Tier 0 is served without exactly one DCAT-AP
        companion service in the store or the store declares one without Tier
        0, ``limits`` names an unknown limit or a non-positive value, or
        ``public_base_url`` is not a visible-ASCII HTTPS origin.
    """
    if not isinstance(deployment, Deployment):
        raise TypeError("deployment must be a Deployment")
    store = deployment.store
    participant_id = deployment.participant_id
    tier1 = deployment.tier1
    tier2 = deployment.tier2
    served = deployment.tiers
    files = deployment.files
    data_plane_files = deployment.data_plane_files
    resolved_limits = resolve_limits(limits)
    base = deployment.public_base_url.rstrip("/")
    provider: MCDSPProvider | None = None
    mounts: list[ASGIAppMount] = []
    if tier2 is not None:
        if sessions is None:
            sessions = AnonymousSessions()
        provider = MCDSPProvider(
            tier2.config(base, participant_id, _DSP_MOUNT),
            tier1_config=tier1.config(base, participant_id, _TIER1_MOUNT),
            authenticator=sessions,
            store=store,
            callback_sender=callback_sender,
            utc_clock=sessions.clock,
            limits=resolved_limits,
            allow_private_callback_addresses=allow_private_callback_addresses,
        )
        catalogue = provider.tier1_catalog
        mounts.append(ASGIAppMount(_DSP_MOUNT, create_dsp_app(provider)))
        mounts.append(ASGIAppMount(_TIER1_MOUNT, create_tier1_app(catalogue, limits=resolved_limits)))
        if data_plane_files:
            mounts.append(
                ASGIAppMount(
                    _DATA_MOUNT,
                    create_data_plane_app(
                        provider, {path: (dataset, Path(file)) for path, (dataset, file) in data_plane_files.items()}
                    ),
                )
            )
        dsp_roots: tuple[str, ...] = (_DSP_MOUNT, _TIER1_MOUNT)
    else:
        sessions = None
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
    app = compose_asgi_apps(mounts, root=root)
    # Exact-path routes ahead of the mounts: Mount("/dsp") would otherwise take the
    # session request, and a Mount("/dsp/session") never matches the bare path. The
    # root mount would otherwise answer 404 for the origin's well-known documents.
    tier1_discovery = _OriginVersionDiscovery([(catalogue.version_document, _TIER1_MOUNT)])
    app.router.routes.insert(0, Route(_TIER1_DISCOVERY_PATH, endpoint=tier1_discovery))
    if provider is not None and sessions is not None:
        app.router.routes.insert(
            0, Route(_SESSION_PATH, endpoint=_SessionEndpoint(create_anonymous_session_app(sessions)))
        )
        dsp_discovery = _OriginVersionDiscovery([(provider.version_document, _DSP_MOUNT)])
        app.router.routes.insert(0, Route(_VERSION_DISCOVERY_PATH, endpoint=dsp_discovery))
    app.add_middleware(
        RequestBoundary,
        request_body_bytes=resolved_limits["request_body_bytes"],
        dsp_roots=dsp_roots,
        json_error_paths=(_SESSION_PATH,) if sessions is not None else (),
    )
    app.state.store = store
    app.state.catalogue = catalogue
    app.state.provider = provider
    app.state.sessions = sessions
    return app


def serve(
    deployment: Deployment,
    *,
    host: str = "127.0.0.1",
    port: int = 8000,
    limits: Limits | None = None,
    allow_private_callback_addresses: bool = False,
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
    """
    import uvicorn

    app = create_app(deployment, limits=limits, allow_private_callback_addresses=allow_private_callback_addresses)
    uvicorn.run(app, host=host, port=port)


__all__ = ["CatalogueDescription", "Deployment", "create_app", "serve"]
