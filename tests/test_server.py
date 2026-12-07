"""Checks for the composed Materials Commons prototype server."""

import json
from dataclasses import replace
from importlib.resources import files
from pathlib import Path

from pyshacl import validate as validate_shacl
from rdflib import RDF, Graph, Literal, Namespace, URIRef
from rdflib.namespace import DCTERMS
from starlette.testclient import TestClient

from mc_server import create_app
from mc_server.tier0 import (
    DCAT_AP_MEDIA_TYPE,
    create_dcat_ap_get_app,
    create_discovery_app,
)
from mc_server.tier1 import DSP_CONTEXT, create_tier1_app
from mc_server.tier2 import MCDSPProvider, create_dsp_app

SCHEMAS = Path(__file__).parents[1] / "src" / "mc_server" / "dsp_schemas"


def _catalog_request() -> dict[str, object]:
    return {"@context": [DSP_CONTEXT], "@type": "CatalogRequestMessage"}


def test_protocol_implementations_have_separate_public_packages() -> None:
    """The runnable example composes, rather than owns, both protocols."""
    assert create_dsp_app.__module__.startswith("mc_server.tier2.")
    assert create_tier1_app.__module__ == "mc_server.tier1.api"
    assert create_dcat_ap_get_app.__module__ == "mc_server.tier0.app"
    assert create_discovery_app.__module__ == "mc_server.tier0.app"
    prototype_files = {item.name for item in files("mc_server").iterdir() if item.is_file()}
    assert {
        "__init__.py",
        "dataset1.csv",
        "dataset2.json",
        "py.typed",
        "server.py",
    }.issubset(prototype_files)
    assert "tier1.py" not in prototype_files
    assert not any(name.startswith("_dsp_") for name in prototype_files)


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
    app = create_app("https://provider.example")
    document = app.state.prototype_provider.catalog.dcat_catalogue()
    # Guard against a vacuous pass: a broken context would drop triples yet report no violations.
    graph = Graph().parse(data=json.dumps(document), format="json-ld")
    counts = {name: len(set(graph.subjects(RDF.type, _DCAT[name]))) for name in ("Catalog", "Dataset", "Distribution")}
    assert counts == {"Catalog": 1, "Dataset": 2, "Distribution": 2}
    assert set(graph.subjects(RDF.type, _DCAT.DataService)) == {
        URIRef("https://provider.example/services/dsp"),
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
    app = create_app("https://provider.example")
    composed = app.state.prototype_provider
    provider = MCDSPProvider(replace(composed.config, page_size=1), store=app.state.prototype_store)
    root = provider.config.connector_root_url
    pages = []
    with TestClient(create_dsp_app(provider)) as client:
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
    with TestClient(create_app("https://provider.example")) as client:
        version = client.get("/dsp/.well-known/dspace-version")
        dsp = client.post("/dsp/2025-1/catalog/request", json=_catalog_request())
        alternate = client.post(
            "/dsp/2025-1/catalog/request",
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
        assert entry["dspVersionDiscovery"] == "https://provider.example/dsp/.well-known/dspace-version"
        assert client.get("/files/dataset1.csv").status_code == 200
        assert client.get("/files/dataset2.json").status_code == 200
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
        )
        assert invalid_transfer.status_code == 404


def test_console_factory_constructs_without_starting_server() -> None:
    app = create_app()
    configured = app.state.prototype_provider
    assert configured.config.dsp_mount == "/dsp"
    defaulted = MCDSPProvider(
        configured.config,
        publications=configured.catalog._publications(),
    )
    assert defaulted.catalog.dcat_catalogue() == configured.catalog.dcat_catalogue()
