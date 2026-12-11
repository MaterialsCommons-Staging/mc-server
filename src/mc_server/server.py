"""Run the composed Materials Commons tiers prototype.

The application serves the two public data files under ``/files``; the
provider's own data plane under ``/data``, which serves the file of the
negotiated-access dataset only to a started transfer's credential; the Tier 2
DSP provider under ``/dsp``, whose catalogue holds all four example datasets,
including the negotiated-access one and one obtained only through a partner's
DSP connector, and which adds
contract negotiation and transfer (paginated, with DCAT-AP profile selection),
bound to anonymous-session bearer tokens issued by ``POST /dsp/session``; the
separate Tier 1 catalogue of the two Tier 1-conforming datasets under
``/dsp/tier1`` (paginated, with DCAT-AP profile selection), listed as a second
entry of the ``/dsp`` version discovery; the Tier 0 DCAT-AP catalogue, a
static-capable ``GET`` of the complete Tier 1 catalogue under the DCAT-AP
context, under ``/mc-dcat-ap/prototype/``; and the Tier 0 well-known discovery
document at the root.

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
own processes. No application of the composition redirects a trailing-slash
path, so no ``Location`` header is ever built from the request's ``Host``.
"""

import hashlib
import os
from pathlib import Path
from urllib.parse import quote

from httk.core import Dataset, DatasetDistribution, Service
from httk.serve import ASGIAppMount, compose_asgi_apps
from httk.serve.http import create_file_map_app
from httk.serve.http.webhook import WebhookSender
from httk.store import Backend, SqlStore
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Route
from starlette.types import ASGIApp, Receive, Scope, Send

from mc_server.anonymous_session import AnonymousSessions, create_anonymous_session_app
from mc_server.boundary import RequestBoundary
from mc_server.limits import Limits, resolve_limits
from mc_server.publications import (
    EU_FILE_TYPE_CSV,
    IANA_MEDIA_TYPE_CSV,
    MCDSP_PUBLICATION_DECLARATION,
    MCDSPDatasetPublication,
    MCDSPPublicationRecord,
)
from mc_server.tier0 import (
    DCAT_AP_3_0_1_PROFILE,
    MATERIALS_COMMONS_DCAT_AP_TIER0_PROFILE,
    DcatAPDiscoveryService,
    create_dcat_ap_get_app,
    create_discovery_app,
)
from mc_server.tier1 import DSP_SPECIFICATION_IRI, Tier1Config, create_tier1_app
from mc_server.tier2 import MCDSPProvider, create_data_plane_app, create_dsp_app

LICENSE = "http://creativecommons.org/licenses/by/4.0/"
PACKAGE_DIRECTORY = Path(__file__).resolve().parent
DATASET1 = PACKAGE_DIRECTORY / "dataset1.csv"
DATASET2 = PACKAGE_DIRECTORY / "dataset2.json"
DATASET4 = PACKAGE_DIRECTORY / "dataset4.csv"
PARTNER_SERVICE = "https://partner.example/services/dsp"
_DSP_MOUNT = "/dsp"
_TIER1_MOUNT = "/dsp/tier1"
_SESSION_PATH = "/dsp/session"
_DATA_MOUNT = "/data"
_PROTECTED = ("dataset4", "/dataset4.csv", DATASET4)
"""The negotiated-access dataset's name, data-plane path and file: one row for its publication and the data plane."""
_NO_STORE = {"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"}


def _route_path(scope: Scope) -> str:
    """Return the request path relative to the application's mount point, as routing sees it."""
    path: str = scope["path"]
    root_path: str = scope.get("root_path", "")
    if root_path and (path == root_path or path.startswith(root_path + "/")):
        return path[len(root_path) :]
    return path


class _SessionEndpoint:
    """Serve the session application at exactly ``/dsp/session`` below the mount point.

    The placing route also matches the path followed by a newline, which a
    regular expression ``$`` admits; that and any other path answer ``404``.
    """

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if _route_path(scope) == _SESSION_PATH:
            await self.app(scope, receive, send)
            return
        await JSONResponse({"error": "not_found"}, status_code=404, headers=_NO_STORE)(scope, receive, send)


def _dataset(base: str, identity: str, title: str, description: str, access_url: str, path: Path) -> Dataset:
    content = path.read_bytes()
    return Dataset(
        f"{base}/datasets/{identity}",
        title,
        description,
        f"{base}/participants/example",
        "Materials Commons prototype publisher",
        (
            DatasetDistribution(
                access_url=access_url,
                byte_size=len(content),
                sha256=hashlib.sha256(content).hexdigest(),
            ),
        ),
    )


def _dcat_ap_discovery(provider: MCDSPProvider) -> DcatAPDiscoveryService:
    """Declare the Tier 0 companion catalogue, pointing at the Tier 1 catalogue's version discovery."""
    catalogue = provider.tier1_catalog
    profile = catalogue.profile
    matching = [
        service
        for service in profile.dcat_data_services
        if MATERIALS_COMMONS_DCAT_AP_TIER0_PROFILE in service.conforms_to
        and DCAT_AP_3_0_1_PROFILE in service.conforms_to
    ]
    if len(matching) != 1:
        raise RuntimeError("the prototype requires exactly one DCAT-AP companion service")
    service = matching[0]
    return DcatAPDiscoveryService(
        endpoint=service.endpoint_url,
        catalogue_id=profile.id,
        service_id=service.id,
        dsp_version_discovery=f"{catalogue.config.connector_root_url}/.well-known/dspace-version",
    )


_REDIRECTED_METHODS = ("GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS")
"""Methods redirected from a mount path to its slash form; ``307`` keeps the method and body."""


def _slash_redirect(path: str):
    """Return an endpoint answering ``307`` from a mount path to its slash form.

    The ``Location`` is the deployment's ``root_path`` (server configuration)
    without trailing slashes, followed by the mount path and ``/``: no part of
    it, and not the query, comes from the request. Stripping the slashes keeps
    a ``root_path`` of ``/`` from producing ``//mount/``, which a browser
    reads as a network-path reference to the host ``mount``.
    """
    target = path + "/"

    async def redirect(request: Request) -> Response:
        root_path = str(request.scope.get("root_path", "")).rstrip("/")
        location = quote(f"{root_path}{target}", safe="/!$&'()*+,;=:@-._~")
        return Response(status_code=307, headers={"Location": location})

    return redirect


def create_app(
    public_base_url: str = "https://localhost:8000",
    *,
    callback_sender: WebhookSender | None = None,
    sessions: AnonymousSessions | None = None,
    limits: Limits | None = None,
    allow_private_callback_addresses: bool = False,
):
    """Create the file, data-plane, session, Tier 2 DSP, Tier 1 catalogue, Tier 0 DCAT-AP GET, and discovery apps.

    :param public_base_url: Public HTTPS origin, in visible ASCII.
    :param callback_sender: Optional callback transport for controlled deployments or tests.
    :param sessions: Optional anonymous-session issuer, for example with a fixed key
        and clock in tests; by default one with a random per-process key. The
        Tier 2 connector shares its clock, for agreement timestamps and to
        decide which sessions have expired.
    :param limits: Partial [``Limits``][mc_server.limits.Limits], resolved once
        against [``DEFAULT_LIMITS``][mc_server.limits.DEFAULT_LIMITS] and passed
        to the request boundary, the Tier 1 catalogue and the Tier 2 provider.
    :param allow_private_callback_addresses: Admit consumer callback addresses
        on private, loopback or other rejected addresses and ``localhost``; for
        tests and closed networks only (see
        [``MCDSPProvider``][mc_server.tier2.provider.MCDSPProvider]).
    :return: Composed ASGI application, exposing the issuer as
        ``app.state.prototype_sessions``.
    :raises TypeError: If a limit is not an ``int``.
    :raises ValueError: If ``limits`` names an unknown limit or a non-positive
        value, or ``public_base_url`` is not a visible-ASCII HTTPS origin.
    """
    resolved_limits = resolve_limits(limits)
    base = public_base_url.rstrip("/")
    if sessions is None:
        sessions = AnonymousSessions()
    dsp_service = f"{base}/services/dsp"
    publications = (
        MCDSPDatasetPublication(
            _dataset(
                base,
                "dataset1",
                "Tabular example",
                "A small public CSV dataset.",
                "/files/dataset1.csv",
                DATASET1,
            ),
            license=LICENSE,
        ),
        MCDSPDatasetPublication(
            _dataset(
                base,
                "dataset2",
                "JSON example",
                "A small public JSON dataset.",
                "/files/dataset2.json",
                DATASET2,
            ),
            license=LICENSE,
        ),
        MCDSPDatasetPublication(
            Dataset(
                f"{base}/datasets/dataset3",
                "Partner-held example",
                "A dataset obtained only through contract negotiation and transfer at a partner's DSP"
                " connector, and therefore not in the Tier 1 catalogue.",
                f"{base}/participants/example",
                "Materials Commons prototype publisher",
                (
                    DatasetDistribution(
                        access_url="https://partner.example/dsp/2025-1",
                        format_iri=EU_FILE_TYPE_CSV,
                        media_type_iri=IANA_MEDIA_TYPE_CSV,
                    ),
                ),
            ),
            license=LICENSE,
            access_service_id=PARTNER_SERVICE,
        ),
        MCDSPDatasetPublication(
            _dataset(
                base,
                _PROTECTED[0],
                "Negotiated-access example",
                "A small CSV dataset with no download URL, obtained only through contract negotiation and"
                " transfer at this provider, whose data plane serves it to a started transfer's credential.",
                _DATA_MOUNT + _PROTECTED[1],
                _PROTECTED[2],
            ),
            license=LICENSE,
            access_service_id=dsp_service,
        ),
    )
    store = SqlStore(Backend.sqlite(), entry_families=(MCDSP_PUBLICATION_DECLARATION,))
    for publication in publications:
        store.save(MCDSPPublicationRecord(dataset=publication))
    store.save(
        MCDSPPublicationRecord(
            service=Service(
                f"{base}/services/mc-dcat-ap",
                "Materials Commons Tier 0 DCAT-AP catalogue",
                f"{base}/mc-dcat-ap/prototype/",
                (MATERIALS_COMMONS_DCAT_AP_TIER0_PROFILE, DCAT_AP_3_0_1_PROFILE),
            )
        )
    )
    store.save(
        MCDSPPublicationRecord(
            service=Service(
                PARTNER_SERVICE,
                "Partner DSP connector (illustrative)",
                "https://partner.example/dsp/2025-1",
                (DSP_SPECIFICATION_IRI,),
                serves_dataset_ids=(f"{base}/datasets/dataset3",),
            )
        )
    )
    provider = MCDSPProvider(
        Tier1Config(
            public_base_url=base,
            dsp_mount=_DSP_MOUNT,
            service_id=dsp_service,
            service_title="Materials Commons Tier 2 DSP service",
            participant_id=f"{base}/participants/example",
            catalog_id=f"{base}/catalogues/prototype",
            catalog_title="Materials Commons prototype catalogue",
            catalog_description=(
                "Two public files, one dataset obtained only through this provider's DSP connector and"
                " one held at a partner's DSP connector, catalogued by a Tier 2 DSP provider."
            ),
            dcat_ap_content_negotiation=True,
        ),
        tier1_config=Tier1Config(
            public_base_url=base,
            dsp_mount=_TIER1_MOUNT,
            service_id=f"{base}/services/dsp-tier1",
            service_title="Materials Commons Tier 1 catalogue service",
            participant_id=f"{base}/participants/example",
            catalog_id=f"{base}/catalogues/prototype-tier1",
            catalog_title="Materials Commons prototype Tier 1 catalogue",
            catalog_description=(
                "Two public files, catalogued by the Tier 1 catalogue endpoint of a Tier 2 DSP provider"
                " and published as a Tier 0 DCAT-AP catalogue."
            ),
            dcat_ap_content_negotiation=True,
        ),
        authenticator=sessions,
        store=store,
        callback_sender=callback_sender,
        utc_clock=sessions.clock,
        limits=resolved_limits,
        allow_private_callback_addresses=allow_private_callback_addresses,
    )
    files = create_file_map_app({"/dataset1.csv": DATASET1, "/dataset2.json": DATASET2})
    # Starlette would build a trailing-slash redirect's Location from the request's Host.
    files.router.redirect_slashes = False
    mounts = [
        ASGIAppMount("/files", files),
        ASGIAppMount(
            _DATA_MOUNT,
            create_data_plane_app(provider, {_PROTECTED[1]: (f"{base}/datasets/{_PROTECTED[0]}", _PROTECTED[2])}),
        ),
        ASGIAppMount(_DSP_MOUNT, create_dsp_app(provider)),
        ASGIAppMount(_TIER1_MOUNT, create_tier1_app(provider.tier1_catalog, limits=resolved_limits)),
        ASGIAppMount(
            "/mc-dcat-ap/prototype",
            create_dcat_ap_get_app(provider.tier1_catalog.dcat_catalogue),
        ),
    ]
    app = compose_asgi_apps(mounts, root=ASGIAppMount("/", create_discovery_app(lambda: _dcat_ap_discovery(provider))))
    # A bare mount path redirects to its slash form, with a Location built from
    # configuration only (newer httk-serve does the same; httk-serve 2.1.5 would
    # otherwise answer 404 once Starlette's Host-derived slash redirect is off).
    for mount in mounts:
        app.router.routes.insert(
            0, Route(mount.path, endpoint=_slash_redirect(mount.path), methods=_REDIRECTED_METHODS)
        )
    # An exact-path route ahead of the mounts: Mount("/dsp") would otherwise take the
    # request, and a Mount("/dsp/session") never matches the bare path.
    app.router.routes.insert(0, Route(_SESSION_PATH, endpoint=_SessionEndpoint(create_anonymous_session_app(sessions))))
    app.router.redirect_slashes = False
    app.add_middleware(
        RequestBoundary,
        request_body_bytes=resolved_limits["request_body_bytes"],
        dsp_roots=(_DSP_MOUNT, _TIER1_MOUNT),
        json_error_paths=(_SESSION_PATH,),
    )
    app.state.prototype_sessions = sessions
    app.state.prototype_store = store
    app.state.prototype_provider = provider
    return app


def main() -> None:
    """Run behind an HTTPS-terminating deployment proxy."""
    import uvicorn

    uvicorn.run(
        create_app(os.environ.get("MC_SERVER_BASE_URL", "https://localhost:8000")),
        host=os.environ.get("MC_DSP_HOST", "127.0.0.1"),
        port=int(os.environ.get("MC_DSP_PORT", "8000")),
    )


__all__ = ["create_app", "main"]
