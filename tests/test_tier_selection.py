"""The generic composition: which tiers ``create_app`` serves, and what it refuses."""

from typing import Any

import pytest
from httk.core import Dataset, DatasetDistribution, Service
from httk.store import Backend, SqlStore
from starlette.testclient import TestClient
from startup_prototype import DATASET1, DATASET4, prototype_store

from mc_server import CatalogueDescription, Deployment, create_app
from mc_server.publications import MCDSP_PUBLICATION_DECLARATION, MCDSPDatasetPublication, MCDSPPublicationRecord
from mc_server.tier0 import DCAT_AP_3_0_1_PROFILE, MATERIALS_COMMONS_DCAT_AP_TIER0_PROFILE
from mc_server.tier1 import DSP_CONTEXT

BASE = "https://provider.example"
PARTICIPANT = f"{BASE}/participants/p"
TIER1 = CatalogueDescription(
    catalog_id=f"{BASE}/catalogues/c1",
    catalog_title="Catalogue",
    catalog_description="One public file.",
    service_id=f"{BASE}/services/dsp-c1",
    service_title="Catalogue service",
)
TIER2 = CatalogueDescription(
    catalog_id=f"{BASE}/catalogues/c2",
    catalog_title="Provider catalogue",
    catalog_description="Every dataset.",
    service_id=f"{BASE}/services/dsp",
    service_title="Provider service",
)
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


def _deployment(store: SqlStore, **options: Any) -> Deployment:
    return Deployment(store=store, public_base_url=BASE, participant_id=PARTICIPANT, tier1=TIER1, **options)


def _app(store: SqlStore, **options: Any) -> Any:
    return create_app(_deployment(store, **options))


def test_tier1_alone_serves_the_catalogue_and_no_dsp_version_discovery() -> None:
    app = _app(_store(), tiers={1}, files={"/d1.csv": DATASET1})
    assert app.state.provider is None
    assert app.state.sessions is None
    with TestClient(app, base_url=BASE) as client:
        version = client.get("/.well-known/mc-tier1").json()
        catalogue = client.post("/mc-tier1/2025-1/catalog/request", json=REQUEST)
        # No DSP conformance claim without Tier 2: no DSP version discovery anywhere.
        for path in (
            "/.well-known/dspace-version",
            "/dsp/.well-known/dspace-version",
            "/mc-tier1/.well-known/dspace-version",
        ):
            assert client.get(path).status_code == 404, path
        assert client.get("/files/d1.csv").content == DATASET1.read_bytes()
        assert client.post("/dsp/session").status_code == 404
        assert client.get("/.well-known/mc-dcat-ap").status_code == 404
        unrouted = client.get("/mc-tier1/2025-1/negotiations/x")
        wrong_method = client.post("/.well-known/mc-tier1")
        assert (wrong_method.status_code, wrong_method.headers["allow"]) == (405, "GET, HEAD")
    assert version == {
        "protocolVersions": [
            {"version": "2025-1", "path": "/mc-tier1/2025-1", "binding": "HTTPS", "serviceId": TIER1.service_id}
        ]
    }
    assert catalogue.status_code == 200
    assert catalogue.json()["@id"] == TIER1.catalog_id
    # The Tier 1 catalogue has no negotiation: the path is unrouted, answered with a DSP error document.
    assert unrouted.status_code == 404
    assert unrouted.headers["content-type"] == "application/json"


def test_tier0_is_mounted_where_the_store_declares_its_companion_service() -> None:
    app = _app(_store(COMPANION), tiers={0, 1})
    with TestClient(app, base_url=BASE, follow_redirects=False) as client:
        dcat = client.get("/dcat-ap/")
        discovery = client.get("/.well-known/mc-dcat-ap").json()
        bare = client.get("/dcat-ap")
    assert dcat.status_code == 200
    assert dcat.json()["@id"] == TIER1.catalog_id
    [service] = discovery["services"]
    assert service["endpoint"] == f"{BASE}/dcat-ap/"
    assert "dspVersionDiscovery" not in service
    assert bare.status_code == 307
    assert bare.headers["location"] == "/dcat-ap/"


def test_tier2_without_data_plane_files_mounts_no_data_plane() -> None:
    app = _app(_store(), tiers={1, 2}, tier2=TIER2)
    assert app.state.provider is not None
    with TestClient(app, base_url=BASE) as client:
        assert client.post("/dsp/session").status_code == 200
        assert client.post("/mc-tier1/2025-1/catalog/request", json=REQUEST).status_code == 200
        assert client.get("/data/anything").status_code == 404
        origin = client.get("/.well-known/dspace-version").json()
        tier1 = client.get("/.well-known/mc-tier1").json()
    assert [entry["path"] for entry in origin["protocolVersions"]] == ["/dsp/2025-1"]
    assert [entry["path"] for entry in tier1["protocolVersions"]] == ["/mc-tier1/2025-1"]


def test_create_app_takes_only_a_deployment() -> None:
    with pytest.raises(TypeError, match="Deployment"):
        create_app(_store())  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("options", "message"),
    [
        ({"tiers": {2}, "tier2": TIER2}, "tiers must hold 1"),
        ({"tiers": {0, 1, 3}}, "tiers must hold 1"),
        ({"tiers": {1}, "tier2": TIER2}, "tier2 describes"),
        ({"tiers": {1, 2}}, "tier2 describes"),
        ({"tiers": {1}, "data_plane_files": {"/d4.csv": (f"{BASE}/datasets/d4", DATASET4)}}, "data_plane_files"),
        ({"tiers": {0, 1}}, "Tier 0 needs a DCAT-AP companion service"),
    ],
)
def test_inconsistent_tier_selections_are_refused(options: dict[str, Any], message: str) -> None:
    with pytest.raises(ValueError, match=message):
        _app(_store(), **options)


def test_a_declared_companion_service_must_be_served_here() -> None:
    with pytest.raises(ValueError, match="Tier 0 is not served"):
        _app(_store(COMPANION), tiers={1})
    elsewhere = Service(COMPANION.id, COMPANION.title, "https://elsewhere.example/dcat-ap/", COMPANION.conforms_to)
    with pytest.raises(ValueError, match="below public_base_url"):
        _app(_store(elsewhere), tiers={0, 1})
    clashing = Service(COMPANION.id, COMPANION.title, f"{BASE}/files/dcat/", COMPANION.conforms_to)
    with pytest.raises(ValueError, match="another mount"):
        _app(_store(clashing), tiers={0, 1})


def test_the_prototype_store_serves_all_three_tiers_through_the_generic_composition() -> None:
    store = prototype_store(BASE)
    app = create_app(
        _deployment(
            store,
            tier2=TIER2,
            data_plane_files={"/dataset4.csv": (f"{BASE}/datasets/dataset4", DATASET4)},
        )
    )
    assert app.state.store is store
    with TestClient(app, base_url=BASE) as client:
        assert client.get("/mc-dcat-ap/prototype/").status_code == 200
        assert client.get("/data/dataset4.csv").status_code == 401
