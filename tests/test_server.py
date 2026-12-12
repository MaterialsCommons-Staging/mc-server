"""Checks for the composed Materials Commons prototype server."""

import json
from dataclasses import replace
from importlib.resources import files
from pathlib import Path

import pytest
from httk.core import Dataset, DatasetDistribution
from httk.serve.http.openapi import OpenAPISchemaError
from prototype_app import create_prototype_app
from pyshacl import validate as validate_shacl
from rdflib import RDF, Graph, Literal, Namespace, URIRef
from rdflib.namespace import DCTERMS
from starlette.testclient import TestClient
from startup_prototype import DATASET1

from mc_server.publications import MCDSPDatasetPublication, MCDSPPublicationRecord
from mc_server.tier0 import (
    DCAT_AP_3_0_1_PROFILE,
    DCAT_AP_MEDIA_TYPE,
    MATERIALS_COMMONS_DCAT_AP_TIER0_PROFILE,
    create_dcat_ap_get_app,
    create_discovery_app,
)
from mc_server.tier1 import DSP_CONTEXT, CatalogService, create_tier1_app
from mc_server.tier2 import MCDSPProvider, create_dsp_app
from mc_server.tier2.validation import mcdsp_contract

SCHEMAS = Path(__file__).parents[1] / "src" / "mc_server" / "dsp_schemas"


def _catalog_request() -> dict[str, object]:
    return {"@context": [DSP_CONTEXT], "@type": "CatalogRequestMessage"}


def test_protocol_implementations_have_separate_public_packages() -> None:
    """The generic composition composes, rather than owns, both protocols; the example data lives outside it."""
    assert create_dsp_app.__module__.startswith("mc_server.tier2.")
    assert create_tier1_app.__module__ == "mc_server.tier1.api"
    assert create_dcat_ap_get_app.__module__ == "mc_server.tier0.app"
    assert create_discovery_app.__module__ == "mc_server.tier0.app"
    package_files = {item.name for item in files("mc_server").iterdir() if item.is_file()}
    assert {"__init__.py", "py.typed", "server.py"}.issubset(package_files)
    assert "tier1.py" not in package_files
    assert not any(name.startswith("_dsp_") for name in package_files)
    assert not any(name.endswith((".csv", ".json")) for name in package_files)
    assert {path.name for path in DATASET1.parent.iterdir()} == {"dataset1.csv", "dataset2.json", "dataset4.csv"}


def _usable_dcat_shapes(*filenames: str) -> Graph:
    """Load pinned shapes while removing only their upstream dangling references."""
    graph = Graph()
    for filename in filenames:
        graph += Graph().parse(SCHEMAS / "dcat-ap" / filename, format="turtle")
    shacl = Namespace("http://www.w3.org/ns/shacl#")
    for shape, prop in list(graph.subject_objects(shacl.property)):
        if not list(graph.predicate_objects(prop)):
            graph.remove((shape, shacl.property, prop))
    return graph


_SHACL = Namespace("http://www.w3.org/ns/shacl#")
_DCAT = Namespace("http://www.w3.org/ns/dcat#")
_SCHEMA_PREFIX = "tag:materialscommons.eu,2026:dsp/prototype-tier-1/schema/dcat-ap-catalogue"
_PROFILES = (
    ("dcat-ap-SHACL.ttl",),
    ("dcat-ap-SHACL.ttl", "dcat-ap-ranges.ttl"),
    ("dcat-ap-SHACL.ttl", "dcat-ap-controlled-vocabularies.shape.ttl"),
)


def _offline_dsp_context() -> dict[str, object]:
    """Return the vendored DSP context with its ODRL ``@import`` inlined, so expansion stays offline."""
    odrl = json.loads((SCHEMAS / "context" / "odrl.jsonld").read_text(encoding="utf-8"))["@context"]

    def inline(value: object) -> object:
        if isinstance(value, dict):
            value = {key: inline(child) for key, child in value.items()}
            if "@import" in value:
                value = {**odrl, **{key: child for key, child in value.items() if key != "@import"}}
        elif isinstance(value, list):
            value = [inline(child) for child in value]
        return value

    context = inline(json.loads((SCHEMAS / "context" / "dspace.jsonld").read_text(encoding="utf-8"))["@context"])
    assert isinstance(context, dict)
    return context


def _violations(data: Graph, profile: tuple[str, ...]) -> list[tuple[str, object]]:
    """Validate against one pinned DCAT-AP profile and return its top-level violations."""
    for fixture in ("eu-file-type-csv.rdf", "eu-file-type-json.rdf", "spdx-2.3-ontology.owl.xml"):
        data += Graph().parse(SCHEMAS / "dcat-ap" / fixture, format="xml")
    _conforms, report, _text = validate_shacl(
        data,
        shacl_graph=_usable_dcat_shapes(*profile),
        inference="rdfs",
        advanced=True,
        allow_warnings=True,
        allow_infos=True,
        do_owl_imports=False,
    )
    assert isinstance(report, Graph)
    return [
        (str(report.value(result, _SHACL.resultPath)), report.value(result, _SHACL.value))
        for result in report.objects(None, _SHACL.result)
        if report.value(result, _SHACL.resultSeverity) == _SHACL.Violation
    ]


def test_dcat_get_graph_passes_all_pinned_dcat_ap_profiles() -> None:
    """The profiled GET representation is known-valid before release."""
    app = create_prototype_app("https://provider.example")
    document = app.state.provider.tier1_catalog.dcat_catalogue()
    # Guard against a vacuous pass: a broken context would drop triples yet report no violations.
    graph = Graph().parse(data=json.dumps(document), format="json-ld")
    counts = {name: len(set(graph.subjects(RDF.type, _DCAT[name]))) for name in ("Catalog", "Dataset", "Distribution")}
    assert counts == {"Catalog": 1, "Dataset": 2, "Distribution": 2}
    assert set(graph.subjects(RDF.type, _DCAT.DataService)) == {
        URIRef("https://provider.example/services/dsp-tier1"),
        URIRef("https://provider.example/services/mc-dcat-ap"),
    }
    for distribution in graph.subjects(RDF.type, _DCAT.Distribution):
        licences = list(graph.objects(distribution, DCTERMS.license))
        assert len(licences) == 1
        assert isinstance(licences[0], URIRef)
        assert (licences[0], RDF.type, DCTERMS.LicenseDocument) in graph
    for profile in _PROFILES:
        data = Graph().parse(data=json.dumps(document), format="json-ld")
        assert _violations(data, profile) == []


def test_reconstructed_dsp_snapshot_fails_dcat_ap_only_on_literal_endpoint_urls() -> None:
    """Tier 1 section 7.6: the paged DSP snapshot differs from DCAT-AP only in endpointURL literals."""
    app = create_prototype_app("https://provider.example")
    composed = app.state.provider
    catalogue = CatalogService(replace(composed.tier1_catalog.config, page_size=1), store=app.state.store)
    root = catalogue.config.connector_root_url
    pages = []
    with TestClient(create_tier1_app(catalogue)) as client:
        path: str | None = "/2025-1/catalog/request"
        while path is not None:
            response = client.post(path, json=_catalog_request())
            assert response.status_code == 200
            pages.append(response.json())
            link = response.links.get("next")
            path = None if link is None else link["url"].removeprefix(root)
    assert len(pages) == 2
    document = {**pages[0], "dataset": [dataset for page in pages for dataset in page["dataset"]]}
    with TestClient(app) as client:
        tier0 = client.get("/mc-dcat-ap/prototype/").json()
    # Tier 1 section 9.5: the companion GET carries the reconstructed DSP catalogue's common value.
    assert {key: value for key, value in tier0.items() if key != "@context"} == {
        key: value for key, value in document.items() if key != "@context"
    }
    document["@context"] = _offline_dsp_context()
    for profile in _PROFILES:
        data = Graph().parse(data=json.dumps(document), format="json-ld")
        violations = _violations(data, profile)
        assert violations, "the DSP context must leave endpointURL values as literals"
        assert {path for path, _value in violations} == {str(_DCAT.endpointURL)}
        assert all(isinstance(value, Literal) for _path, value in violations)
        repaired = Graph()
        for subject, predicate, value in data:
            if predicate == _DCAT.endpointURL:
                value = URIRef(str(value))
            repaired.add((subject, predicate, value))
        assert _violations(repaired, profile) == []


def test_dsp_dcat_get_discovery_files_and_transfer_validation() -> None:
    with TestClient(create_prototype_app("https://provider.example")) as client:
        version = client.get("/.well-known/mc-tier1")
        dsp = client.post("/mc-tier1/2025-1/catalog/request", json=_catalog_request())
        alternate = client.post(
            "/mc-tier1/2025-1/catalog/request",
            json=_catalog_request(),
            headers={"Accept": DCAT_AP_MEDIA_TYPE},
        )
        dcat = client.get("/mc-dcat-ap/prototype/")
        assert version.status_code == dsp.status_code == alternate.status_code == dcat.status_code == 200
        assert alternate.headers["content-type"] == DCAT_AP_MEDIA_TYPE
        assert {key: value for key, value in dsp.json().items() if key != "@context"} == {
            key: value for key, value in dcat.json().items() if key != "@context"
        }
        discovery = client.get("/.well-known/mc-dcat-ap")
        assert discovery.status_code == 200
        [entry] = discovery.json()["services"]
        companion = next(service for service in dcat.json()["service"] if service["@id"] == entry["serviceId"])
        assert entry["endpoint"] == companion["endpointURL"] == "https://provider.example/mc-dcat-ap/prototype/"
        assert entry["catalogueId"] == dcat.json()["@id"]
        # Tier 0 requires dspVersionDiscovery to name a DSP /.well-known/dspace-version, which Tier 1 does not serve.
        assert "dspVersionDiscovery" not in entry
        assert client.get("/files/dataset1.csv").status_code == 200
        assert client.get("/files/dataset2.json").status_code == 200
        token = client.post("/mc-anonymous-session").json()["access_token"]
        invalid_transfer = client.post(
            "/dsp/2025-1/transfers/request",
            json={
                "@context": [DSP_CONTEXT],
                "@type": "TransferRequestMessage",
                "consumerPid": "consumer",
                "callbackAddress": "https://consumer.example/callback",
                "agreementId": "urn:uuid:missing",
                "format": "http://publications.europa.eu/resource/authority/file-type/CSV",
            },
            headers={"Authorization": f"Bearer {token}"},
        )
        assert invalid_transfer.status_code == 404


def test_console_factory_constructs_without_starting_server() -> None:
    app = create_prototype_app()
    configured = app.state.provider
    assert configured.config.dsp_mount == "/dsp"
    assert configured.authenticator is app.state.sessions
    defaulted = MCDSPProvider(
        configured.config,
        tier1_config=configured.tier1_catalog.config,
        authenticator=configured.authenticator,
        publications=configured.catalog._publications(),
    )
    assert defaulted.catalog.dcat_catalogue() == configured.catalog.dcat_catalogue()
    assert defaulted.tier1_catalog.dcat_catalogue() == configured.tier1_catalog.dcat_catalogue()


def test_split_catalogue_serves_tier1_at_its_own_root() -> None:
    """The Tier 1 catalogue makes no DSP conformance claim, so it has its own root outside the DSP connector."""
    base = "https://provider.example"
    tier1_profile = "tag:materialscommons.eu,2026:dsp/prototype-tier-1"
    dsp_specification = "https://eclipse-dataspace-protocol-base.github.io/DataspaceProtocol/2025-1-err2/"
    datasets = [f"{base}/datasets/dataset{index}" for index in (1, 2, 3, 4)]
    app = create_prototype_app(base)
    with TestClient(app) as client:
        assert client.get("/dsp/.well-known/dspace-version").json() == {
            "protocolVersions": [
                {
                    "version": "2025-1",
                    "path": "/2025-1",
                    "binding": "HTTPS",
                    "serviceId": f"{base}/services/dsp",
                    "auth": {
                        "protocol": "tag:materialscommons.eu,2026:dsp/prototype-anonymous-session",
                        "version": "1",
                    },
                },
            ]
        }
        assert client.get("/.well-known/mc-tier1").json() == {
            "protocolVersions": [
                {
                    "version": "2025-1",
                    "path": "/mc-tier1/2025-1",
                    "binding": "HTTPS",
                    "serviceId": f"{base}/services/dsp-tier1",
                }
            ]
        }
        for nowhere_else in ("/mc-tier1/.well-known/dspace-version", "/mc-tier1/.well-known/mc-tier1"):
            assert client.get(nowhere_else).status_code == 404
        tier2 = client.post("/dsp/2025-1/catalog/request", json=_catalog_request())
        tier1 = client.post("/mc-tier1/2025-1/catalog/request", json=_catalog_request())
        tier0 = client.get("/mc-dcat-ap/prototype/").json()
        profiled = client.post(
            "/dsp/2025-1/catalog/request", json=_catalog_request(), headers={"Accept": DCAT_AP_MEDIA_TYPE}
        )
    assert tier2.status_code == tier1.status_code == profiled.status_code == 200
    assert profiled.headers["content-type"] == DCAT_AP_MEDIA_TYPE
    catalogue = tier2.json()
    mcdsp_contract().validate("https://w3id.org/dspace/2025/1/catalog/catalog-schema.json", catalogue)
    assert [dataset["@id"] for dataset in catalogue["dataset"]] == datasets
    services = {service["@id"]: service for service in catalogue["service"]}
    own, partner = services[f"{base}/services/dsp"], services["https://partner.example/services/dsp"]
    assert _standards(own) == [
        dsp_specification,
        "tag:materialscommons.eu,2026:dsp/prototype-tier-1#dcat-ap-content-negotiation",
        DCAT_AP_3_0_1_PROFILE,
    ]
    assert _standards(catalogue) == [DCAT_AP_3_0_1_PROFILE]
    assert own["dcat:servesDataset"] == [{"@id": dataset} for dataset in (*datasets[:2], datasets[3])]
    assert set(services) == {f"{base}/services/dsp", "https://partner.example/services/dsp"}, "no Tier 0 companion"
    assert {"@id": dsp_specification, "@type": "dct:Standard"} in partner["dct:conformsTo"]
    [distribution] = catalogue["dataset"][2]["distribution"]
    assert distribution["dcat:accessURL"] == {"@id": "https://partner.example/dsp/2025-1"}
    assert "dcat:downloadURL" not in distribution
    assert distribution["accessService"] == partner
    for dataset in catalogue["dataset"][:2]:
        assert dataset["distribution"][0]["accessService"] == own
        assert "dcat:downloadURL" in dataset["distribution"][0]
    # dataset4 is held here but obtained only through this connector: its access URL is the data plane.
    [distribution] = catalogue["dataset"][3]["distribution"]
    assert distribution["dcat:accessURL"] == {"@id": f"{base}/data/dataset4.csv"}
    assert "dcat:downloadURL" not in distribution
    assert distribution["accessService"] == own

    # The profiled representation carries the same catalogue, download URLs where they exist included.
    # It meets the base profile schema; only the Tier 1 schema requires a download URL everywhere.
    profiled_document = profiled.json()
    contract = mcdsp_contract()
    contract.validate(f"{_SCHEMA_PREFIX}-base", profiled_document)
    with pytest.raises(OpenAPISchemaError):
        contract.validate(_SCHEMA_PREFIX, profiled_document)
    del profiled_document["dataset"][2:]
    contract.validate(_SCHEMA_PREFIX, profiled_document)
    profiled_document = profiled.json()
    assert profiled_document["@context"] != catalogue["@context"]
    assert {key: value for key, value in profiled_document.items() if key != "@context"} == {
        key: value for key, value in catalogue.items() if key != "@context"
    }

    # The Tier 2 catalogue's data, projected under the DCAT-AP context, is valid DCAT-AP.
    document = app.state.provider.catalog.dcat_catalogue()
    graph = Graph().parse(data=json.dumps(document), format="json-ld")
    counts = {name: len(set(graph.subjects(RDF.type, _DCAT[name]))) for name in ("Catalog", "Dataset", "Distribution")}
    assert counts == {"Catalog": 1, "Dataset": 4, "Distribution": 4}
    for profile in _PROFILES:
        assert _violations(Graph().parse(data=json.dumps(document), format="json-ld"), profile) == []

    split = tier1.json()
    assert [dataset["@id"] for dataset in split["dataset"]] == datasets[:2]
    services = {service["@id"]: service for service in split["service"]}
    assert set(services) == {f"{base}/services/dsp-tier1", f"{base}/services/mc-dcat-ap"}
    own = services[f"{base}/services/dsp-tier1"]
    assert own["endpointURL"] == f"{base}/mc-tier1/2025-1"
    assert {"@id": tier1_profile, "@type": "dct:Standard"} in own["dct:conformsTo"]
    assert dsp_specification not in _standards(own), "the split Tier 1 service answers catalogue requests only"
    assert _standards(split) == [MATERIALS_COMMONS_DCAT_AP_TIER0_PROFILE, DCAT_AP_3_0_1_PROFILE]
    assert {key: value for key, value in tier0.items() if key != "@context"} == {
        key: value for key, value in split.items() if key != "@context"
    }


def _standards(catalogue: dict[str, object]) -> list[object]:
    conforms_to = catalogue["dct:conformsTo"]
    assert isinstance(conforms_to, list)
    return [standard["@id"] for standard in conforms_to]


def test_tier0_service_without_explicit_datasets_follows_the_own_access_service() -> None:
    """A service without ``serves_dataset_ids`` serves the datasets of the catalogue's own access service."""
    base = "https://provider.example"
    late = f"{base}/datasets/late"
    app = create_prototype_app(base)
    app.state.store.save(
        MCDSPPublicationRecord(
            dataset=MCDSPDatasetPublication(
                Dataset(
                    late,
                    "Late dataset",
                    "Inserted after provider construction.",
                    f"{base}/participants/example",
                    "Materials Commons prototype publisher",
                    (DatasetDistribution(access_url=f"{base}/files/late.json"),),
                ),
                license="http://creativecommons.org/licenses/by/4.0/",
            )
        )
    )
    with TestClient(app) as client:
        documents = {
            "tier0": client.get("/mc-dcat-ap/prototype/").json(),
            "tier1": client.post("/mc-tier1/2025-1/catalog/request", json=_catalog_request()).json(),
            "tier2": client.post("/dsp/2025-1/catalog/request", json=_catalog_request()).json(),
        }
    # The late dataset joins the Tier 0 service; the Tier 2 catalogue, which also holds dataset3, does not list it.
    expected = [{"@id": f"{base}/datasets/{item}"} for item in ("dataset1", "dataset2", "late")]
    # The own Tier 2 access service also serves dataset4, obtained only through it.
    own_expected = [{"@id": f"{base}/datasets/{item}"} for item in ("dataset1", "dataset2", "dataset4", "late")]
    for name in ("tier0", "tier1"):
        services = documents[name]["service"]
        [companion] = [service for service in services if service["@id"] == f"{base}/services/mc-dcat-ap"]
        assert companion["dcat:servesDataset"] == expected
    tier2_services = {service["@id"] for service in documents["tier2"]["service"]}
    assert f"{base}/services/mc-dcat-ap" not in tier2_services
    tier2_own = [service for service in documents["tier2"]["service"] if service["@id"] == f"{base}/services/dsp"]
    assert tier2_own[0]["dcat:servesDataset"] == own_expected
    assert f"{base}/datasets/dataset3" in str(documents["tier2"]["dataset"])


def test_offer_of_a_dataset_held_at_another_connector_is_refused() -> None:
    dataset = "https://provider.example/datasets/dataset3"
    with TestClient(create_prototype_app("https://provider.example")) as client:
        token = client.post("/mc-anonymous-session").json()["access_token"]
        response = client.post(
            "/dsp/2025-1/negotiations/request",
            json={
                "@context": [DSP_CONTEXT],
                "@type": "ContractRequestMessage",
                "consumerPid": "consumer",
                "callbackAddress": "https://consumer.example/callback",
                "offer": {
                    "@id": f"{dataset}#offer",
                    "@type": "Offer",
                    "target": dataset,
                    "permission": [{"action": "use"}],
                },
            },
            headers={"Authorization": f"Bearer {token}"},
        )
    assert response.status_code == 400
    assert response.json()["code"] == "invalid-offer"
    assert response.json()["reason"] == [
        "offer is negotiated at the dataset's own access service, not at this connector"
    ]
