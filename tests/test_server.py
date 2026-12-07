"""Checks for the composed Materials Commons prototype server."""

import json
from importlib.resources import files
from pathlib import Path

from pyshacl import validate as validate_shacl
from rdflib import Graph, Namespace
from starlette.testclient import TestClient

from mc_server import create_app
from mc_server.tier0 import (
    DCAT_AP_MEDIA_TYPE,
    create_dcat_ap_get_app,
    create_discovery_app,
)
from mc_server.tier2 import (
    DSP_CONTEXT,
    MaterialsCommonsTier1CataloguePolicy,
    MCDSPProvider,
    create_dsp_app,
)

SCHEMAS = Path(__file__).parents[1] / "src" / "mc_server" / "dsp_schemas"


def _catalog_request() -> dict[str, object]:
    return {"@context": [DSP_CONTEXT], "@type": "CatalogRequestMessage"}


def test_protocol_implementations_have_separate_public_packages() -> None:
    """The runnable example composes, rather than owns, both protocols."""
    assert create_dsp_app.__module__.startswith("mc_server.tier2.")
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


def test_dcat_get_graph_passes_all_pinned_dcat_ap_profiles() -> None:
    """The profiled GET representation is known-valid before release."""
    app = create_app("https://provider.example")
    document = app.state.prototype_provider.catalog.dcat_catalogue()
    data = Graph().parse(data=json.dumps(document), format="json-ld")
    for fixture in (
        "eu-file-type-csv.rdf",
        "eu-file-type-json.rdf",
        "spdx-2.3-ontology.owl.xml",
    ):
        data += Graph().parse(SCHEMAS / "dcat-ap" / fixture, format="xml")
    for profile in (
        ("dcat-ap-SHACL.ttl",),
        ("dcat-ap-SHACL.ttl", "dcat-ap-ranges.ttl"),
        ("dcat-ap-SHACL.ttl", "dcat-ap-controlled-vocabularies.shape.ttl"),
    ):
        conforms, _report, report_text = validate_shacl(
            data,
            shacl_graph=_usable_dcat_shapes(*profile),
            inference="rdfs",
            advanced=True,
            allow_warnings=True,
            allow_infos=True,
            do_owl_imports=False,
        )
        assert conforms, report_text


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
        assert client.get("/.well-known/mc-dcat-ap").status_code == 200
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
    assert isinstance(defaulted.catalog.catalogue_policy, MaterialsCommonsTier1CataloguePolicy)
