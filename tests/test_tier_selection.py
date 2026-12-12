"""Choosing tiers: a startup file serves a tier by building its applications and mounting them."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import replace
from typing import Any

import pytest
from httk.core import Dataset, DatasetDistribution, Service
from httk.serve import ASGIAppMount, compose_asgi_apps
from httk.serve.http import ServeApp, create_file_map_app
from httk.store import Backend, SqlStore
from prototype_app import TIER1, TIER1_NEGOTIATING, TIER2, TIER2_NEGOTIATING, catalogue_records
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import PlainTextResponse, Response
from starlette.routing import Mount, Route
from starlette.testclient import TestClient
from startup_prototype import DATASET1

from mc_server.anonymous_session import AnonymousSessions
from mc_server.catalogue import CatalogService, CatalogueConfig
from mc_server.dsp.errors import DSP_CONTEXT
from mc_server.profiles import (
    DCAT_AP_3_0_1_PROFILE,
    MATERIALS_COMMONS_DCAT_AP_CONTENT_NEGOTIATION,
    MATERIALS_COMMONS_DCAT_AP_TIER0_PROFILE,
    MATERIALS_COMMONS_DSP_TIER1_PROFILE,
)
from mc_server.publications import MCDSP_PUBLICATION_DECLARATION, MCDSPDatasetPublication, MCDSPPublicationRecord
from mc_server.tier0 import create_tier0_app, create_tier0_discovery_app
from mc_server.tier1 import create_tier1_app, create_tier1_discovery_app
from mc_server.tier2 import Tier2Provider, create_tier2_app, create_tier2_discovery_app
from mc_server.well_known import create_well_known_app, well_known_route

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
    """Return a store holding one public dataset, a Tier 1 catalogue ``c1`` at ``/mc-tier1``, a Tier 2 one ``dsp`` at ``/dsp``, and the given services."""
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
    for record in (
        *catalogue_records(BASE, "c1", "/mc-tier1", TIER1_NEGOTIATING, participant_id=PARTICIPANT),
        *catalogue_records(BASE, "dsp", "/dsp", TIER2_NEGOTIATING, participant_id=PARTICIPANT),
    ):
        store.save(record)
    for service in services:
        store.save(MCDSPPublicationRecord(service=service))
    return store


def test_tier1_alone_serves_the_catalogue_and_no_dsp_version_discovery() -> None:
    store = _store()
    app = compose_asgi_apps(
        [
            ASGIAppMount("/mc-tier1", create_tier1_app(store)),
            ASGIAppMount("/files", create_file_map_app({"/d1.csv": DATASET1})),
            ASGIAppMount("/.well-known", create_well_known_app([create_tier1_discovery_app(store)])),
        ],
    )
    with TestClient(app, base_url=BASE) as client:
        version = client.get("/.well-known/mc-tier1-version").json()
        catalogue_response = client.post("/mc-tier1/2025-1/catalog/request", json=REQUEST)
        # No DSP conformance claim without Tier 2: no DSP version discovery anywhere.
        for path in (
            "/.well-known/dspace-version",
            "/dsp/.well-known/dspace-version",
            "/mc-tier1/.well-known/dspace-version",
        ):
            assert client.get(path).status_code == 404, path
        assert client.get("/files/d1.csv").content == DATASET1.read_bytes()
        assert client.post("/mc-anonymous-session/").status_code == 404
        assert client.get("/.well-known/mc-dcat-ap-version").status_code == 404
        unrouted = client.get("/mc-tier1/2025-1/negotiations/x")
        wrong_method = client.post("/.well-known/mc-tier1-version")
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
    store = _store(COMPANION)
    app = compose_asgi_apps(
        [
            ASGIAppMount("/dcat-ap", create_tier0_app(store)),
            ASGIAppMount("/.well-known", create_well_known_app([create_tier0_discovery_app(store)])),
        ],
    )
    with TestClient(app, base_url=BASE, follow_redirects=False) as client:
        dcat = client.get("/dcat-ap/")
        discovery = client.get("/.well-known/mc-dcat-ap-version").json()
        bare = client.get("/dcat-ap")
        assert client.get("/.well-known/mc-tier1-version").status_code == 404
    assert dcat.status_code == 200
    # Tier 0 is the Tier 1 catalogue, even with Tier 1 not served.
    assert dcat.json()["@id"] == f"{BASE}/catalogues/c1"
    [service] = discovery["services"]
    assert service["endpoint"] == f"{BASE}/dcat-ap/"
    assert set(service) == {"version", "profile", "endpoint", "catalogueId", "serviceId"}
    assert bare.status_code == 307
    assert bare.headers["location"] == "/dcat-ap/"


@pytest.mark.parametrize("factory", [create_tier0_app, create_tier0_discovery_app])
def test_tier0_needs_exactly_one_companion_service(factory: Any) -> None:
    with pytest.raises(ValueError, match="exactly one Tier 0"):
        factory(_store())
    second = Service(f"{BASE}/services/dcat-ap-2", COMPANION.title, f"{BASE}/dcat-ap-2/", COMPANION.conforms_to)
    with pytest.raises(ValueError, match="exactly one Tier 0"):
        factory(_store(COMPANION, second))


def _provider(store: SqlStore) -> Tier2Provider:
    return Tier2Provider(store, authenticator=AnonymousSessions())


@pytest.mark.parametrize(
    ("factory", "claims"),
    [
        (create_tier0_app, TIER1),
        (create_tier0_discovery_app, TIER1),
        (create_tier1_app, TIER1),
        (create_tier1_discovery_app, TIER1),
        (_provider, TIER2),
    ],
)
def test_each_tier_reads_exactly_one_catalogue_of_its_kind_from_the_store(
    factory: Any, claims: tuple[str, ...]
) -> None:
    store = SqlStore(Backend.sqlite(), entry_families=(MCDSP_PUBLICATION_DECLARATION,))
    store.save(MCDSPPublicationRecord(service=COMPANION))
    with pytest.raises(ValueError, match="exactly one catalogue"):
        factory(store)
    store = _store(COMPANION)
    factory(store)
    for record in catalogue_records(BASE, "c2", "/c2", claims):
        store.save(record)
    with pytest.raises(ValueError, match="exactly one catalogue"):
        factory(store)


@pytest.mark.parametrize("endpoint", [BASE, f"{BASE}/2025-1", f"{BASE}/a/", f"{BASE}/a/2025-2", f"{BASE}/a/2025-1?x"])
def test_a_catalogue_access_service_endpoint_is_a_mount_and_the_dsp_version(endpoint: str) -> None:
    store = SqlStore(Backend.sqlite(), entry_families=(MCDSP_PUBLICATION_DECLARATION,))
    service, catalogue = catalogue_records(BASE, "c1", "/a", TIER1)
    assert service.service is not None
    store.save(MCDSPPublicationRecord(service=replace(service.service, endpoint_url=endpoint)))
    store.save(catalogue)
    with pytest.raises(ValueError):
        create_tier1_app(store)


def test_a_catalogue_access_service_claims_one_tier() -> None:
    store = SqlStore(Backend.sqlite(), entry_families=(MCDSP_PUBLICATION_DECLARATION,))
    for record in catalogue_records(BASE, "c1", "/a", (*TIER1, *TIER2)):
        store.save(record)
    with pytest.raises(ValueError, match="exactly one of the Tier 1 profile and DSP"):
        create_tier1_app(store)


def test_tier2_alone_serves_the_provider_with_whatever_authenticator_it_is_given() -> None:
    sessions = AnonymousSessions()
    provider = Tier2Provider(_store(), authenticator=sessions)
    app = compose_asgi_apps(
        [
            ASGIAppMount("/dsp", create_tier2_app(provider)),
            ASGIAppMount("/.well-known", create_well_known_app([create_tier2_discovery_app(provider)])),
        ],
    )
    with TestClient(app, base_url=BASE) as client:
        [entry] = client.get("/.well-known/dspace-version").json()["protocolVersions"]
        assert client.post("/dsp/2025-1/catalog/request", json=REQUEST).status_code == 200
        # Nothing issues credentials unless the startup serves it, and Tier 1 only if built.
        assert client.post("/mc-anonymous-session/").status_code == 404
        assert client.get("/.well-known/mc-tier1-version").status_code == 404
        # The provider serves its data plane below its own mount.
        assert client.get("/dsp/data/anything").status_code == 401
        assert client.get("/dsp/2025-1/negotiations/x").status_code == 401
    assert entry["path"] == "/dsp/2025-1"
    assert entry["auth"] == sessions.auth


def test_the_factories_take_a_store_or_a_provider() -> None:
    for factory in (create_tier0_app, create_tier0_discovery_app, create_tier1_app, create_tier1_discovery_app):
        with pytest.raises(TypeError, match="EntryStore"):
            factory(object())  # type: ignore[arg-type]
    with pytest.raises(TypeError, match="Tier2Provider"):
        create_tier2_discovery_app(object())  # type: ignore[arg-type]


async def _echo_method(request: Request) -> Response:
    return PlainTextResponse(f"{request.url.path} {request.method}")


def _fixed(*paths: str, methods: list[str] | None = None) -> ServeApp:
    return Starlette(routes=[Route(path, _echo_method, methods=methods or ["GET", "POST", "DELETE"]) for path in paths])


def test_a_well_known_application_passes_its_paths_unchanged_and_nothing_else() -> None:
    well_known = create_well_known_app([_fixed("/a", "/b"), _fixed("/c", methods=["GET"])])
    with TestClient(well_known, follow_redirects=False, base_url=BASE) as client:
        assert client.delete("/a").text == "/a DELETE"
        assert client.post("/b").text == "/b POST"
        assert client.get("/c").text == "/c GET"
        # The child answers a method it does not offer itself.
        assert client.post("/c").status_code == 405
        for path in ("/a/", "/d", "/", "/.well-known/a"):
            response = client.get(path, headers={"Host": "evil.example"})
            assert (response.status_code, "location" in response.headers) == (404, False), path


def test_a_well_known_application_runs_its_children_lifespans() -> None:
    events: list[str] = []

    def child(name: str) -> ServeApp:
        @asynccontextmanager
        async def lifespan(_app: Starlette) -> AsyncIterator[None]:
            events.append(f"start {name}")
            yield
            events.append(f"stop {name}")

        return Starlette(routes=[Route(f"/{name}", _echo_method)], lifespan=lifespan)

    with TestClient(create_well_known_app([child("a"), child("b")])) as client:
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
def test_a_well_known_application_refuses_what_it_cannot_serve_exactly(
    apps: list[Any], error: type[Exception], message: str
) -> None:
    with pytest.raises(error, match=message):
        create_well_known_app(apps)


def test_the_composition_refuses_control_characters_before_the_well_known_application() -> None:
    reached: list[str] = []

    async def record(request: Request) -> Response:
        reached.append(request.url.path)
        return PlainTextResponse("reached")

    child = Starlette(routes=[Route("/a", record)])
    app = compose_asgi_apps([ASGIAppMount("/.well-known", create_well_known_app([child]))])
    with TestClient(app) as client:
        assert client.get("/.well-known/a%0A").status_code == 404
        assert client.get("/.well-known/a").text == "reached"
    assert reached == ["/.well-known/a"]


def test_well_known_routes_are_one_segment_below_well_known() -> None:
    assert well_known_route("/.well-known/mc-tier1-version") == "/mc-tier1-version"
    for path in ("/mc-tier1-version", "/.well-known/", "/.well-known/a/b", "/.well-knownx/a", "/x/.well-known/a"):
        with pytest.raises(ValueError, match="one segment"):
            well_known_route(path)


def _records(conforms_to: tuple[str, ...] = TIER1, **service: Any) -> tuple[MCDSPPublicationRecord, ...]:
    """Return the catalogue ``c1`` at ``/a``, its access service changed by ``service``."""
    access, catalogue = catalogue_records(BASE, "c1", "/a", conforms_to)
    assert access.service is not None
    return MCDSPPublicationRecord(service=replace(access.service, **service)), catalogue


@pytest.mark.parametrize(
    ("records", "message"),
    [
        (_records((*TIER1, MATERIALS_COMMONS_DCAT_AP_CONTENT_NEGOTIATION)), "needs DCAT-AP 3.0.1"),
        (_records((*TIER1, MATERIALS_COMMONS_DCAT_AP_TIER0_PROFILE)), "no Tier 0 claim"),
        (_records(serves_dataset_ids=(f"{BASE}/datasets/d1",)), "sets no serves_dataset_ids"),
        (_records(endpoint_description=f"{BASE}/openapi"), "sets no serves_dataset_ids"),
        (_records(id=f"{BASE}/services/other"), "must name a service publication"),
        ((*_records(), MCDSPPublicationRecord(service=COMPANION), MCDSPPublicationRecord(service=COMPANION)), "unique"),
    ],
)
def test_a_catalogue_is_read_only_from_well_formed_publications(
    records: tuple[MCDSPPublicationRecord, ...], message: str
) -> None:
    with pytest.raises(ValueError, match=message):
        CatalogueConfig.from_publications(records, conforming_to=MATERIALS_COMMONS_DSP_TIER1_PROFILE)


@pytest.mark.parametrize(("page_size", "error"), [(0, ValueError), (True, TypeError), (1.5, TypeError)])
def test_the_page_size_is_a_positive_int(page_size: Any, error: type[Exception]) -> None:
    with pytest.raises(error, match="page_size"):
        CatalogueConfig.from_publications(
            _records(), conforming_to=MATERIALS_COMMONS_DSP_TIER1_PROFILE, page_size=page_size
        )


def test_a_tier1_catalogue_lists_at_most_one_qualifying_companion() -> None:
    second = Service(f"{BASE}/services/dcat-ap-2", COMPANION.title, f"{BASE}/dcat-ap-2/", COMPANION.conforms_to)
    store = _store(COMPANION, second)
    with pytest.raises(ValueError, match="at most one qualifying DCAT-AP companion"):
        _ = CatalogService(store).profile


def test_tier0_discovery_declares_only_a_companion_the_catalogue_lists_for_every_dataset() -> None:
    partial = replace(COMPANION, serves_dataset_ids=(f"{BASE}/datasets/d2",))
    store = _store(partial)
    second = Dataset(
        f"{BASE}/datasets/d2",
        "Second file",
        "Another public CSV dataset.",
        PARTICIPANT,
        "Publisher",
        (DatasetDistribution(access_url="/files/d2.csv"),),
    )
    store.save(
        MCDSPPublicationRecord(
            dataset=MCDSPDatasetPublication(second, license="http://creativecommons.org/licenses/by/4.0/")
        )
    )
    discovery = create_well_known_app([create_tier0_discovery_app(store)])
    with TestClient(discovery, raise_server_exceptions=False) as client:
        assert client.get("/mc-dcat-ap-version").status_code == 500
