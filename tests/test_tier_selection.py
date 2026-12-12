"""Choosing tiers: a startup file serves a tier by building its applications and mounting them."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

import pytest
from httk.core import Dataset, DatasetDistribution, Service
from httk.serve import ASGIAppMount, compose_asgi_apps
from httk.serve.http import ServeApp, create_file_map_app
from httk.store import Backend, SqlStore
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import PlainTextResponse, Response
from starlette.routing import Mount, Route
from starlette.testclient import TestClient
from startup_prototype import DATASET1

from mc_server.anonymous_session import AnonymousSessions
from mc_server.origin import create_origin_app
from mc_server.publications import MCDSP_PUBLICATION_DECLARATION, MCDSPDatasetPublication, MCDSPPublicationRecord
from mc_server.tier0 import (
    DCAT_AP_3_0_1_PROFILE,
    MATERIALS_COMMONS_DCAT_AP_TIER0_PROFILE,
    create_dcat_ap_get_app,
    create_discovery_app,
)
from mc_server.tier1 import DSP_CONTEXT, CatalogService, Tier1Config, create_tier1_app, create_tier1_discovery_app
from mc_server.tier2 import MCDSPProvider, create_dsp_app, create_dsp_discovery_app

BASE = "https://provider.example"
PARTICIPANT = f"{BASE}/participants/p"
COMPANION = Service(
    f"{BASE}/services/dcat-ap",
    "DCAT-AP catalogue",
    f"{BASE}/dcat-ap/",
    (MATERIALS_COMMONS_DCAT_AP_TIER0_PROFILE, DCAT_AP_3_0_1_PROFILE),
)
REQUEST = {"@context": [DSP_CONTEXT], "@type": "CatalogRequestMessage", "filter": []}


def _store(*services: Service) -> SqlStore:
    """Return a store holding one public dataset and the given services."""
    store = SqlStore(Backend.sqlite(), entry_families=(MCDSP_PUBLICATION_DECLARATION,))
    dataset = Dataset(
        f"{BASE}/datasets/d1",
        "Public file",
        "A small public CSV dataset.",
        PARTICIPANT,
        "Publisher",
        (DatasetDistribution(access_url="/files/d1.csv"),),
    )
    store.save(
        MCDSPPublicationRecord(
            dataset=MCDSPDatasetPublication(dataset, license="http://creativecommons.org/licenses/by/4.0/")
        )
    )
    for service in services:
        store.save(MCDSPPublicationRecord(service=service))
    return store


def _config(name: str, mount: str) -> Tier1Config:
    return Tier1Config(
        public_base_url=BASE,
        service_id=f"{BASE}/services/{name}",
        service_title=f"{name} service",
        participant_id=PARTICIPANT,
        catalog_id=f"{BASE}/catalogues/{name}",
        catalog_title=f"{name} catalogue",
        catalog_description="One public file.",
        dsp_mount=mount,
        dcat_ap_content_negotiation=True,
    )


def test_tier1_alone_serves_the_catalogue_and_no_dsp_version_discovery() -> None:
    catalogue = CatalogService(_config("c1", "/mc-tier1"), store=_store())
    app = compose_asgi_apps(
        [
            ASGIAppMount("/mc-tier1", create_tier1_app(catalogue)),
            ASGIAppMount("/files", create_file_map_app({"/d1.csv": DATASET1})),
        ],
        root=ASGIAppMount("/", create_origin_app([create_tier1_discovery_app(catalogue)])),
    )
    with TestClient(app, base_url=BASE) as client:
        version = client.get("/.well-known/mc-tier1").json()
        catalogue_response = client.post("/mc-tier1/2025-1/catalog/request", json=REQUEST)
        # No DSP conformance claim without Tier 2: no DSP version discovery anywhere.
        for path in (
            "/.well-known/dspace-version",
            "/dsp/.well-known/dspace-version",
            "/mc-tier1/.well-known/dspace-version",
        ):
            assert client.get(path).status_code == 404, path
        assert client.get("/files/d1.csv").content == DATASET1.read_bytes()
        assert client.post("/mc-anonymous-session").status_code == 404
        assert client.get("/.well-known/mc-dcat-ap").status_code == 404
        unrouted = client.get("/mc-tier1/2025-1/negotiations/x")
        wrong_method = client.post("/.well-known/mc-tier1")
        assert wrong_method.status_code == 405
        assert set(wrong_method.headers["allow"].split(", ")) == {"GET", "HEAD"}
    assert version == {
        "protocolVersions": [
            {"version": "2025-1", "path": "/mc-tier1/2025-1", "binding": "HTTPS", "serviceId": f"{BASE}/services/c1"}
        ]
    }
    assert catalogue_response.status_code == 200
    assert catalogue_response.json()["@id"] == f"{BASE}/catalogues/c1"
    # The Tier 1 catalogue has no negotiation: the path is unrouted, answered with a DSP error document.
    assert unrouted.status_code == 404
    assert unrouted.headers["content-type"] == "application/json"


def test_tier0_is_served_where_the_startup_mounts_it_and_declared_by_the_companion_service() -> None:
    catalogue = CatalogService(_config("c1", "/mc-tier1"), store=_store(COMPANION))
    app = compose_asgi_apps(
        [
            ASGIAppMount("/mc-tier1", create_tier1_app(catalogue)),
            ASGIAppMount("/dcat-ap", create_dcat_ap_get_app(catalogue.dcat_catalogue)),
        ],
        root=ASGIAppMount("/", create_origin_app([create_discovery_app(catalogue.dcat_ap_discovery)])),
    )
    with TestClient(app, base_url=BASE, follow_redirects=False) as client:
        dcat = client.get("/dcat-ap/")
        discovery = client.get("/.well-known/mc-dcat-ap").json()
        bare = client.get("/dcat-ap")
        assert client.get("/.well-known/mc-tier1").status_code == 404
    assert dcat.status_code == 200
    assert dcat.json()["@id"] == f"{BASE}/catalogues/c1"
    [service] = discovery["services"]
    assert service["endpoint"] == f"{BASE}/dcat-ap/"
    assert "dspVersionDiscovery" not in service
    assert bare.status_code == 307
    assert bare.headers["location"] == "/dcat-ap/"


def test_a_tier0_declaration_needs_exactly_one_companion_service() -> None:
    with pytest.raises(ValueError, match="exactly one"):
        CatalogService(_config("c1", "/mc-tier1"), store=_store()).dcat_ap_discovery()
    second = Service(f"{BASE}/services/dcat-ap-2", COMPANION.title, f"{BASE}/dcat-ap-2/", COMPANION.conforms_to)
    with pytest.raises(ValueError, match="at most one"):
        CatalogService(_config("c1", "/mc-tier1"), store=_store(COMPANION, second)).dcat_ap_discovery()


def test_tier2_alone_serves_the_provider_with_whatever_authenticator_it_is_given() -> None:
    sessions = AnonymousSessions()
    provider = MCDSPProvider(_config("dsp", "/dsp"), authenticator=sessions, store=_store())
    app = compose_asgi_apps(
        [ASGIAppMount("/dsp", create_dsp_app(provider))],
        root=ASGIAppMount("/", create_origin_app([create_dsp_discovery_app(provider)])),
    )
    with TestClient(app, base_url=BASE) as client:
        [entry] = client.get("/.well-known/dspace-version").json()["protocolVersions"]
        assert client.post("/dsp/2025-1/catalog/request", json=REQUEST).status_code == 200
        # Nothing issues credentials unless the startup serves it, and Tier 1 only if built.
        assert client.post("/mc-anonymous-session").status_code == 404
        assert client.get("/.well-known/mc-tier1").status_code == 404
        assert client.get("/data/anything").status_code == 404
        assert client.get("/dsp/2025-1/negotiations/x").status_code == 401
    assert entry["path"] == "/dsp/2025-1"
    assert entry["auth"] == sessions.auth


def test_discovery_applications_take_only_their_tier() -> None:
    with pytest.raises(TypeError, match="CatalogService"):
        create_tier1_discovery_app(object())  # type: ignore[arg-type]
    with pytest.raises(TypeError, match="MCDSPProvider"):
        create_dsp_discovery_app(object())  # type: ignore[arg-type]


async def _echo_method(request: Request) -> Response:
    return PlainTextResponse(f"{request.url.path} {request.method}")


def _fixed(*paths: str, methods: list[str] | None = None) -> ServeApp:
    return Starlette(routes=[Route(path, _echo_method, methods=methods or ["GET", "POST", "DELETE"]) for path in paths])


def test_an_origin_application_passes_its_paths_unchanged_and_nothing_else() -> None:
    origin = create_origin_app([_fixed("/a", "/b"), _fixed("/.well-known/c", methods=["GET"])])
    with TestClient(origin, follow_redirects=False, base_url=BASE) as client:
        assert client.delete("/a").text == "/a DELETE"
        assert client.post("/b").text == "/b POST"
        assert client.get("/.well-known/c").text == "/.well-known/c GET"
        # The child answers a method it does not offer itself.
        assert client.post("/.well-known/c").status_code == 405
        for path in ("/a/", "/c", "/", "/.well-known/"):
            response = client.get(path, headers={"Host": "evil.example"})
            assert (response.status_code, "location" in response.headers) == (404, False), path


def test_an_origin_application_runs_its_children_lifespans() -> None:
    events: list[str] = []

    def child(name: str) -> ServeApp:
        @asynccontextmanager
        async def lifespan(_app: Starlette) -> AsyncIterator[None]:
            events.append(f"start {name}")
            yield
            events.append(f"stop {name}")

        return Starlette(routes=[Route(f"/{name}", _echo_method)], lifespan=lifespan)

    with TestClient(create_origin_app([child("a"), child("b")])) as client:
        assert client.get("/b").status_code == 200
    assert events == ["start a", "start b", "stop b", "stop a"]


@pytest.mark.parametrize(
    ("apps", "error", "message"),
    [
        ([object()], TypeError, "Starlette"),
        ([Starlette(routes=[Route("/x/{id}", _echo_method)])], ValueError, "fixed paths"),
        ([Starlette(routes=[Mount("/x", app=_fixed("/y"))])], ValueError, "fixed paths"),
        ([Starlette()], ValueError, "at least one path"),
        ([_fixed("/a"), _fixed("/b", "/a")], ValueError, "same path"),
    ],
)
def test_an_origin_application_refuses_what_it_cannot_serve_exactly(
    apps: list[Any], error: type[Exception], message: str
) -> None:
    with pytest.raises(error, match=message):
        create_origin_app(apps)


def test_the_composition_refuses_control_characters_before_the_origin_application() -> None:
    reached: list[str] = []

    async def record(request: Request) -> Response:
        reached.append(request.url.path)
        return PlainTextResponse("reached")

    child = Starlette(routes=[Route("/a", record)])
    app = compose_asgi_apps([], root=ASGIAppMount("/", create_origin_app([child])))
    with TestClient(app) as client:
        assert client.get("/a%0A").status_code == 404
        assert client.get("/a").text == "reached"
    assert reached == ["/a"]
