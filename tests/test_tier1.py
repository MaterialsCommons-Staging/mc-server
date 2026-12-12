"""Checks for the Materials Commons DSP Tier 1 catalogue, standalone and inside Tier 2."""

import ast
from dataclasses import replace
from pathlib import Path

import pytest
from httk.core import Dataset, DatasetDistribution, DatasetRecord, Service
from httk.store import Backend, SqlStore
from prototype_app import TIER1, TIER1_NEGOTIATING, TIER2, catalogue_records, create_prototype_app
from starlette.testclient import TestClient

import mc_server
from mc_server.catalogue import CatalogService, CatalogueConfig
from mc_server.catalogue.serializers import serialize_catalogue, serialize_data_service
from mc_server.catalogue.service import build_catalogue, catalogue_fingerprint
from mc_server.dsp.errors import DSP_CONTEXT
from mc_server.profiles import (
    DCAT_AP_3_0_1_PROFILE,
    DCAT_AP_MEDIA_TYPE,
    MATERIALS_COMMONS_DCAT_AP_CONTENT_NEGOTIATION,
    MATERIALS_COMMONS_DCAT_AP_TIER0_PROFILE,
    MATERIALS_COMMONS_DSP_TIER1_PROFILE,
)
from mc_server.publications import MCDSP_PUBLICATION_DECLARATION, MCDSPDatasetPublication, MCDSPPublicationRecord
from mc_server.tier1 import create_tier1_app
from mc_server.tier1.validation import tier1_contract
from mc_server.tier2 import Tier2Provider, create_tier2_app

BASE = "https://provider.example"
DATASET = f"{BASE}/datasets/one"
SERVICE = f"{BASE}/services/dsp"
LICENSE = "http://creativecommons.org/licenses/by/4.0/"
PROFILED = f'application/ld+json;profile="{DCAT_AP_3_0_1_PROFILE}"'
DSP_SPECIFICATION = "https://eclipse-dataspace-protocol-base.github.io/DataspaceProtocol/2025-1-err2/"


def _catalog_request(**members: object) -> dict[str, object]:
    return {"@context": [DSP_CONTEXT], "@type": "CatalogRequestMessage", **members}


def _publication(identity: str, *, license: str | None = LICENSE) -> MCDSPDatasetPublication:
    return MCDSPDatasetPublication(
        Dataset(
            f"{BASE}/datasets/{identity}",
            identity.title(),
            f"Dataset {identity}",
            f"{BASE}/participants/example",
            "Materials Commons prototype publisher",
            (DatasetDistribution(access_url=f"/files/{identity}.json"),),
        ),
        license=license,
    )


def _records(claims: tuple[str, ...] = TIER1) -> tuple[MCDSPPublicationRecord, ...]:
    """Return the catalogue ``one`` and its access service ``SERVICE``, mounted at ``/dsp``."""
    return catalogue_records(
        BASE,
        "one",
        "/dsp",
        claims,
        participant_id=f"{BASE}/participants/one",
        service_id=SERVICE,
        title="A catalogue",
        description="A useful catalogue",
    )


def _config(claims: tuple[str, ...] = TIER1) -> CatalogueConfig:
    """Return the configuration of the catalogue ``one``: Tier 1 by default, Tier 2 for ``TIER2``."""
    return CatalogueConfig.from_publications(_records(claims), conforming_to=claims[0])


def _store(*, dcat_ap_content_negotiation: bool = False, companion: bool = True) -> SqlStore:
    """Build a store of a standalone one-dataset Tier 1 catalogue, optionally with a DCAT-AP companion service."""
    publications = [MCDSPPublicationRecord(dataset=_publication("one"))]
    if companion:
        service = Service(
            f"{BASE}/services/mc-dcat-ap",
            "Public DCAT-AP catalogue",
            f"{BASE}/mc-dcat-ap/",
            (MATERIALS_COMMONS_DCAT_AP_TIER0_PROFILE, DCAT_AP_3_0_1_PROFILE),
        )
        publications.append(MCDSPPublicationRecord(service=service))
    store = SqlStore(Backend.sqlite(), entry_families=(MCDSP_PUBLICATION_DECLARATION,))
    for record in (*publications, *_records(TIER1_NEGOTIATING if dcat_ap_content_negotiation else TIER1)):
        store.save(record)
    return store


def _standards(values: object) -> list[str]:
    assert isinstance(values, list)
    assert all(value["@type"] == "dct:Standard" for value in values)
    return [value["@id"] for value in values]


def test_standalone_tier1_app_serves_only_the_catalogue_endpoint() -> None:
    assert {(operation.method, operation.path) for operation in tier1_contract().operations} == {
        ("post", "/2025-1/catalog/request"),
        ("get", "/2025-1/catalog/datasets/{id}"),
    }
    with TestClient(create_tier1_app(_store())) as client:
        # Tier 1 makes no DSP conformance claim, so it serves no DSP version discovery.
        assert client.get("/.well-known/dspace-version").status_code == 404
        catalogue = client.post("/2025-1/catalog/request", json=_catalog_request())
        dataset = client.get(f"/2025-1/catalog/datasets/{DATASET}")
        assert catalogue.status_code == dataset.status_code == 200
        assert catalogue.json()["dataset"][0]["@id"] == dataset.json()["@id"] == DATASET
        assert client.get("/2025-1/catalog/datasets/unknown").json()["@type"] == "CatalogError"
        for flow in ("negotiations", "transfers"):
            assert client.post(f"/2025-1/{flow}/request", json={}).status_code == 404


@pytest.mark.parametrize(
    ("package", "forbidden"),
    [
        ("tier0", ("tier1", "tier2")),
        ("tier1", ("tier0", "tier2")),
        ("catalogue", ("tier0", "tier1", "tier2")),
        ("dsp", ("tier0", "tier1", "tier2", "catalogue")),
    ],
)
def test_the_tiers_share_the_catalogue_and_import_no_other_tier(package: str, forbidden: tuple[str, ...]) -> None:
    """Every tier reads the shared catalogue; only Tier 2 builds on another tier, Tier 1's request handling."""
    root = Path(mc_server.__file__).parent / package
    paths = list(root.rglob("*.py"))
    assert paths
    for path in paths:
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.ImportFrom):
                modules = [("." * node.level) + (node.module or "")]
            elif isinstance(node, ast.Import):
                modules = [alias.name for alias in node.names]
            else:
                continue
            for module in modules:
                parts = module.split(".")
                assert not any(name in parts for name in forbidden), f"{path.name} imports {module}"


@pytest.mark.parametrize("deployment", ["tier1", "tier1-negotiating", "tier2"])
def test_service_and_catalogue_conformance(deployment: str) -> None:
    """Section 7.2/8.6/9.3 conformance sets; the DSP specification IRI is never claimed."""
    service = SERVICE
    if deployment == "tier2":
        # The Tier 1 catalogue served beside the Tier 2 provider's split catalogue.
        with TestClient(create_prototype_app(BASE)) as client:
            catalogue = client.post("/mc-tier1/2025-1/catalog/request", json=_catalog_request()).json()
        negotiating = True
        service = f"{BASE}/services/dsp-tier1"
    else:
        negotiating = deployment == "tier1-negotiating"
        with TestClient(create_tier1_app(_store(dcat_ap_content_negotiation=negotiating))) as client:
            catalogue = client.post("/2025-1/catalog/request", json=_catalog_request()).json()
    expected = [MATERIALS_COMMONS_DSP_TIER1_PROFILE]
    if negotiating:
        expected += [MATERIALS_COMMONS_DCAT_AP_CONTENT_NEGOTIATION, DCAT_AP_3_0_1_PROFILE]
    access_service = next(item for item in catalogue["service"] if item["@id"] == service)
    assert _standards(access_service["dct:conformsTo"]) == expected
    assert DSP_SPECIFICATION not in str(catalogue)
    assert "DataspaceProtocol/2025-1-err1" not in str(catalogue)
    for dataset in catalogue["dataset"]:
        assert dataset["distribution"][0]["accessService"] == access_service
    assert _standards(catalogue["dct:conformsTo"]) == [MATERIALS_COMMONS_DCAT_AP_TIER0_PROFILE, DCAT_AP_3_0_1_PROFILE]


def test_profile_selection_needs_no_companion_service() -> None:
    with TestClient(create_tier1_app(_store(dcat_ap_content_negotiation=True, companion=False))) as client:
        response = client.post("/2025-1/catalog/request", json=_catalog_request(), headers={"Accept": PROFILED})
    assert response.status_code == 200
    assert [service["@id"] for service in response.json()["service"]] == [SERVICE]


@pytest.mark.parametrize(
    ("negotiating", "accept", "expected"),
    [
        (True, None, "application/json"),
        (True, "*/*", "application/json"),
        (True, "application/*", "application/json"),
        (True, "application/json", "application/json"),
        (True, "application/ld+json", 406),
        (True, PROFILED, DCAT_AP_MEDIA_TYPE),
        (True, DCAT_AP_MEDIA_TYPE, DCAT_AP_MEDIA_TYPE),
        (True, f"{PROFILED};q=1", DCAT_AP_MEDIA_TYPE),
        (True, 'application/ld+json;profile="https://example.org/other-profile"', 406),
        (True, f"application/json, {PROFILED}", "application/json"),
        (True, f"{PROFILED};q=0.5", 406),
        (True, f'{PROFILED};version="1"', 406),
        (True, "application/json;q=0", 406),
        (True, "text/plain", 406),
        (False, PROFILED, 406),
        (False, "application/ld+json", 406),
        (False, f"application/json, {PROFILED}", "application/json"),
    ],
)
def test_catalogue_accept_selection(negotiating: bool, accept: str | None, expected: str | int) -> None:
    """Section 9.4: only a single profiled ld+json range selects DCAT-AP."""
    headers = {} if accept is None else {"Accept": accept}
    with TestClient(create_tier1_app(_store(dcat_ap_content_negotiation=negotiating))) as client:
        response = client.post("/2025-1/catalog/request", json=_catalog_request(), headers=headers)
    if expected == 406:
        assert response.status_code == 406
        assert response.headers["content-type"] == "application/json"
        assert response.json()["@type"] == "CatalogError"
        return
    assert response.status_code == 200
    assert response.headers["content-type"] == expected
    assert ("vary" in response.headers) is negotiating
    if negotiating:
        assert response.headers["vary"] == "Accept"
    if expected == DCAT_AP_MEDIA_TYPE:
        assert response.headers["link"] == f'<{DCAT_AP_3_0_1_PROFILE}>; rel="profile"'
        assert isinstance(response.json()["@context"], dict)
    else:
        assert "link" not in response.headers
        assert response.json()["@context"] == [DSP_CONTEXT]


@pytest.mark.parametrize(
    ("members", "status", "code"),
    [
        ({}, 200, None),
        ({"filter": []}, 200, None),
        ({"filter": ["x"]}, 400, "unsupported-filter"),
        ({"filter": [{}]}, 400, "unsupported-filter"),
        ({"filter": ""}, 400, "invalid-message"),
    ],
)
def test_only_an_absent_or_empty_filter_is_accepted(members: dict[str, object], status: int, code: str | None) -> None:
    """Section 7.1; a non-array filter already fails the DSP schema."""
    with TestClient(create_tier1_app(_store())) as client:
        response = client.post("/2025-1/catalog/request", json=_catalog_request(**members))
    assert response.status_code == status
    if code is not None:
        assert response.json()["@type"] == "CatalogError"
        assert response.json()["code"] == code


def test_stateless_snapshot_pinned_pagination_through_tier2() -> None:
    """Section 7.5/9.5: a provider over the demo store pages its catalogue, two datasets per page.

    The provider's catalogue holds every stored dataset, the one beyond Tier 1
    included; the composed ``/dsp`` catalogue at the end lists them on one page.
    """
    app = create_prototype_app(BASE)
    composed, store = app.state.provider, app.state.store
    provider = Tier2Provider(store, authenticator=composed.authenticator, page_size=2)
    root = provider.config.connector_root_url
    fingerprint = catalogue_fingerprint(serialize_catalogue(provider.catalog.profile))

    def links(response) -> dict[str, str]:
        found = {}
        for item in response.headers.get("link", "").split(", "):
            if item:
                target, relation = item.split("; rel=")
                found[relation.strip('"')] = target.strip("<>")
        return found

    with TestClient(create_tier2_app(provider)) as client:
        first = client.post("/2025-1/catalog/request", json=_catalog_request())
        assert first.status_code == 200
        assert first.headers["etag"] == f'W/"{fingerprint}"'
        assert set(links(first)) == {"next"}
        next_url = links(first)["next"]
        assert next_url == f"{root}/2025-1/catalog/request?page=1&snapshot={fingerprint}"
        second = client.post(next_url.removeprefix(root), json=_catalog_request())
        assert second.status_code == 200
        assert second.headers["etag"] == f'W/"{fingerprint}"'
        assert set(links(second)) == {"previous"}
        assert links(second)["previous"] == f"{root}/2025-1/catalog/request?page=0&snapshot={fingerprint}"
        previous = client.post(links(second)["previous"].removeprefix(root), json=_catalog_request())
        assert previous.status_code == 200
        assert previous.json() == first.json()
        pages = [first.json(), second.json()]
        identities = [dataset["@id"] for page in pages for dataset in page["dataset"]]
        assert sorted(identities) == sorted(f"{BASE}/datasets/dataset{index}" for index in (1, 2, 3, 4))
        assert [len(page["dataset"]) for page in pages] == [2, 2]
        common = [{key: value for key, value in page.items() if key != "dataset"} for page in pages]
        assert common[0] == common[1]
        assert len(common[0]["service"][0]["dcat:servesDataset"]) == 3  # dataset4: only through this connector

        profiled = client.post(next_url.removeprefix(root), json=_catalog_request(), headers={"Accept": PROFILED})
        assert profiled.status_code == 200
        assert profiled.headers["content-type"] == DCAT_AP_MEDIA_TYPE
        assert profiled.headers["vary"] == "Accept"
        assert profiled.headers["etag"] == second.headers["etag"]
        assert links(profiled) == {**links(second), "profile": DCAT_AP_3_0_1_PROFILE}
        assert {key: value for key, value in profiled.json().items() if key != "@context"} == {
            key: value for key, value in second.json().items() if key != "@context"
        }

        page_path = "/2025-1/catalog/request"
        for query in (
            "?page=1",
            f"?snapshot={fingerprint}",
            f"?page=99&snapshot={fingerprint}",
            f"?page=2&snapshot={fingerprint}",
            f"?page=-1&snapshot={fingerprint}",
            f"?page=01&snapshot={fingerprint}",
            f"?page=1&snapshot={'0' * 32}",
        ):
            stale = client.post(page_path + query, json=_catalog_request())
            assert stale.status_code == 404, query
            assert stale.json()["@type"] == "CatalogError"

        store.save(MCDSPPublicationRecord(dataset=_publication("late")))
        expired = client.post(next_url.removeprefix(root), json=_catalog_request())
        assert expired.status_code == 404
        assert expired.json()["@type"] == "CatalogError"

        collected: list[str] = []
        path: str | None = "/2025-1/catalog/request"
        while path is not None:
            response = client.post(path, json=_catalog_request())
            assert response.status_code == 200
            collected.extend(dataset["@id"] for dataset in response.json()["dataset"])
            path = links(response).get("next")
            path = None if path is None else path.removeprefix(root)
        stored = {item.dataset.dataset.id for item in provider.catalog.publications() if item.dataset is not None}
        assert len(collected) == len(set(collected)) == len(stored) == 5
        assert set(collected) == stored

    with TestClient(app) as client:
        single = client.post("/dsp/2025-1/catalog/request", json=_catalog_request())
    assert single.status_code == 200
    assert len(single.json()["dataset"]) == 5
    assert "link" not in single.headers
    assert single.headers["etag"] == f'W/"{catalogue_fingerprint(single.json())}"'


def test_every_distribution_states_its_licence() -> None:
    with TestClient(create_prototype_app(BASE)) as client:
        catalogue = client.post("/dsp/2025-1/catalog/request", json=_catalog_request()).json()
    for dataset in catalogue["dataset"]:
        assert dataset["distribution"][0]["dct:license"] == {"@id": LICENSE, "@type": "dct:LicenseDocument"}
    unlicensed = CatalogService(
        publications=(MCDSPPublicationRecord(dataset=_publication("one", license=None)), *_records())
    )
    with pytest.raises(ValueError, match="licence"):
        unlicensed.dataset_maps()


def test_neutral_publications_hydrate_from_sql_and_catalogue_is_live() -> None:
    app = create_prototype_app("https://provider.example")
    provider, store = app.state.provider, app.state.store
    publication = MCDSPDatasetPublication(
        Dataset(
            "https://provider.example/datasets/late",
            "Late dataset",
            "Inserted after provider construction.",
            "https://provider.example/participants/example",
            "Materials Commons prototype publisher",
            (DatasetDistribution(access_url="https://provider.example/files/late.json"),),
        ),
        license=LICENSE,
    )
    assert isinstance(publication.dataset, DatasetRecord)
    store.save(MCDSPPublicationRecord(dataset=publication))
    store.save(
        MCDSPPublicationRecord(
            service=Service(
                "https://provider.example/services/extra",
                "Extra service",
                "https://provider.example/extra/",
                (MATERIALS_COMMONS_DCAT_AP_TIER0_PROFILE,),
            )
        )
    )
    assert {item.dataset.dataset.id for item in provider.catalog.publications() if item.dataset is not None} >= {
        publication.dataset.id
    }
    assert {item.dataset.id for item in provider.catalog.profile.datasets} >= {publication.dataset.id}


def test_root_relative_distribution_urls_resolve_at_the_protocol_boundary() -> None:
    """Neutral file paths remain relative until projected into a public catalogue."""
    app = create_prototype_app("https://provider.example")
    provider = app.state.provider
    publications = tuple(item.dataset for item in provider.catalog.publications() if item.dataset is not None)
    assert {publication.access_url for publication in publications} == {
        "/files/dataset1.csv",
        "/files/dataset2.json",
        "https://partner.example/dsp/2025-1",
        "/dsp/data/dataset4.csv",
    }
    assert {dataset.distribution.access_url for dataset in provider.catalog.profile.datasets} == {
        "https://provider.example/files/dataset1.csv",
        "https://provider.example/files/dataset2.json",
        "https://partner.example/dsp/2025-1",
        "https://provider.example/dsp/data/dataset4.csv",
    }


def _held(service_id: str = "https://partner.example/services/dsp") -> MCDSPPublicationRecord:
    publication = _publication("held")
    return MCDSPPublicationRecord(dataset=replace(publication, access_service_id=service_id))


def _connector(
    conforms_to: tuple[str, ...] = (DSP_SPECIFICATION,), served: tuple[str, ...] | None = None
) -> MCDSPPublicationRecord:
    return MCDSPPublicationRecord(
        service=Service(
            "https://partner.example/services/dsp",
            "Partner connector",
            "https://partner.example/dsp/2025-1",
            conforms_to,
            serves_dataset_ids=(f"{BASE}/datasets/held",) if served is None else served,
        )
    )


def test_tier1_catalogue_skips_datasets_held_at_another_connector() -> None:
    source = (MCDSPPublicationRecord(dataset=_publication("one")), _held(), _connector())
    profile = build_catalogue(_config(), source)
    assert [item.dataset.id for item in profile.datasets] == [DATASET]
    assert profile.dcat_data_services == ()
    assert profile.data_service.conforms_to == (MATERIALS_COMMONS_DSP_TIER1_PROFILE,)
    with pytest.raises(ValueError, match="no dataset publications"):
        build_catalogue(_config(), source[1:])
    beyond = build_catalogue(_config(TIER2), source)
    assert beyond.data_service.conforms_to == (DSP_SPECIFICATION,)
    assert beyond.data_service.serves_dataset_ids == (DATASET,)
    assert _standards(serialize_data_service(beyond.data_service)["dct:conformsTo"]) == [DSP_SPECIFICATION]


@pytest.mark.parametrize(
    ("source", "message"),
    [
        ((_held(),), "must name a catalogue service"),
        ((_held("https://partner.example/services/other"), _connector()), "must name a catalogue service"),
        ((_held(), _connector(conforms_to=(DCAT_AP_3_0_1_PROFILE,))), "DSP specification"),
        ((_held(), _connector(served=(DATASET,))), "explicitly serve"),
    ],
)
def test_beyond_tier1_access_service_must_be_a_listed_dsp_connector_serving_the_dataset(
    source: tuple[MCDSPPublicationRecord, ...], message: str
) -> None:
    publications = (MCDSPPublicationRecord(dataset=_publication("one")), *source)
    with pytest.raises(ValueError, match=message):
        build_catalogue(_config(TIER2), publications)


def test_a_dataset_obtained_only_through_the_own_connector() -> None:
    """``access_service_id`` naming the catalogue's own access service: served by it, never downloadable.

    A companion service without explicit datasets serves only the directly downloadable ones.
    """
    config = _config(TIER2)
    own = MCDSPPublicationRecord(dataset=replace(_publication("negotiated"), access_service_id=config.service_id))
    companion = MCDSPPublicationRecord(
        service=Service(
            "https://provider.example/services/companion",
            "Companion",
            "https://provider.example/companion/",
            (DCAT_AP_3_0_1_PROFILE,),
        )
    )
    source = (MCDSPPublicationRecord(dataset=_publication("dataset1")), own, companion)
    downloadable, negotiated = f"{BASE}/datasets/dataset1", f"{BASE}/datasets/negotiated"
    tier1 = build_catalogue(_config(), source)
    assert [item.dataset.id for item in tier1.datasets] == [downloadable]
    beyond = build_catalogue(config, source)
    profiles = {item.dataset.id: item for item in beyond.datasets}
    assert beyond.data_service.serves_dataset_ids == (downloadable, negotiated)
    [listed] = beyond.dcat_data_services
    assert listed.serves_dataset_ids == (downloadable,)
    distribution = profiles[negotiated].distribution
    assert distribution.data_service == beyond.data_service
    assert distribution.download_url is None
    assert distribution.access_url == f"{BASE}/files/negotiated.json"
    assert profiles[downloadable].distribution.download_url == f"{BASE}/files/dataset1.json"
