"""End-to-end checks for the independent Materials Commons Tier 1 protocol."""

import asyncio
import hashlib
import json
from dataclasses import replace
from importlib.resources import files
from pathlib import Path

import pytest
from httk.core import Dataset, DatasetDistribution, DatasetRecord, Service
from httk.core.register import known_entry_families, known_entry_records
from pyshacl import validate as validate_shacl
from rdflib import Graph, Namespace
from starlette.testclient import TestClient

from mc_server import create_app
from mc_server.dcat_ap_get_tier1 import (
    DCAT_AP_MEDIA_TYPE,
    MATERIALS_COMMONS_DCAT_AP_TIER1_PROFILE,
    DcatAPDiscoveryService,
    create_dcat_ap_get_app,
    create_discovery_app,
)
from mc_server.dsp_tier1 import (
    DSP_CONTEXT,
    MCDSP_PUBLICATION_DECLARATION,
    JsonValue,
    MaterialsCommonsTier1CataloguePolicy,
    MCDSPDatasetPublication,
    MCDSPProvider,
    MCDSPPublicationEntry,
    MCDSPPublicationRecord,
    create_dsp_app,
)
from mc_server.dsp_tier1.validation import mcdsp_contract

SCHEMAS = Path(__file__).parents[1] / "src" / "mc_server" / "dsp_tier1" / "schemas"


def _catalog_request() -> dict[str, object]:
    return {"@context": [DSP_CONTEXT], "@type": "CatalogRequestMessage"}


def test_owned_protocol_has_full_official_routes_and_local_store_declaration() -> None:
    assert "mc-dsp-publications" not in known_entry_families()
    assert "mc-dsp-publication" not in known_entry_records()
    assert MCDSP_PUBLICATION_DECLARATION.family is MCDSPPublicationEntry
    assert MCDSP_PUBLICATION_DECLARATION.records[0].record is MCDSPPublicationRecord
    assert {(operation.method, operation.path) for operation in mcdsp_contract().operations} == {
        ("get", "/.well-known/dspace-version"),
        ("post", "/2025-1/catalog/request"),
        ("get", "/2025-1/catalog/datasets/{id}"),
        ("get", "/2025-1/negotiations/{providerPid}"),
        ("post", "/2025-1/negotiations/request"),
        ("post", "/2025-1/negotiations/{providerPid}/request"),
        ("post", "/2025-1/negotiations/{providerPid}/events"),
        ("post", "/2025-1/negotiations/{providerPid}/agreement/verification"),
        ("post", "/2025-1/negotiations/{providerPid}/termination"),
        ("get", "/2025-1/transfers/{providerPid}"),
        ("post", "/2025-1/transfers/request"),
        ("post", "/2025-1/transfers/{providerPid}/start"),
        ("post", "/2025-1/transfers/{providerPid}/suspension"),
        ("post", "/2025-1/transfers/{providerPid}/completion"),
        ("post", "/2025-1/transfers/{providerPid}/termination"),
    }


def test_vendored_protocol_inventory_matches_every_packaged_asset() -> None:
    """Pinned upstream bytes and prototype-owned assets match their inventory."""
    schema_root = files("mc_server.dsp_tier1").joinpath("schemas")
    provenance = json.loads(schema_root.joinpath("provenance.json").read_text(encoding="utf-8"))
    assert len(provenance["artifacts"]) == 69
    for artifact in provenance["artifacts"]:
        content = schema_root.joinpath(artifact["path"]).read_bytes()
        assert hashlib.sha256(content).hexdigest() == artifact["sha256"]
    owned_contracts = [schema_root.joinpath("openapi.yaml")]
    owned_contracts.extend(schema_root.joinpath("profile").iterdir())
    for contract in owned_contracts:
        if contract.name.endswith((".json", ".yaml")):
            assert "schemas.httk.org" not in contract.read_text(encoding="utf-8")


def test_protocol_implementations_have_separate_public_packages() -> None:
    """The runnable example composes, rather than owns, both protocols."""
    assert create_dsp_app.__module__.startswith("mc_server.dsp_tier1.")
    assert create_dcat_ap_get_app.__module__ == "mc_server.dcat_ap_get_tier1.app"
    assert create_discovery_app.__module__ == "mc_server.dcat_ap_get_tier1.app"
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


def test_dcat_get_package_is_dsp_independent_and_uses_generic_http_apps() -> None:
    implementation = files("mc_server.dcat_ap_get_tier1").joinpath("app.py").read_text(encoding="utf-8")
    # The GET-protocol layer must not reference the DSP layer: keep the
    # dcat_ap_get_tier1 package independent of dsp_tier1 (no imports, no names).
    assert "dsp_tier1" not in implementation
    assert "httk.serve.http" in implementation
    assert "httk.core.validation.iris" in implementation
    catalogue = {"@context": {}, "@id": "https://provider.example/catalogues/public"}
    service = DcatAPDiscoveryService(
        endpoint="https://provider.example/catalogue/",
        catalogue_id="https://provider.example/catalogues/public",
        service_id="urn:uuid:catalogue-service",
        dsp_version_discovery=("https://provider.example/dsp/.well-known/dspace-version"),
    )
    with TestClient(create_dcat_ap_get_app(catalogue)) as client:
        response = client.get("/", headers={"Accept": "application/ld+json"})
    assert response.status_code == 200
    assert response.headers["content-type"] == DCAT_AP_MEDIA_TYPE
    assert response.headers["link"] == (f'<{MATERIALS_COMMONS_DCAT_AP_TIER1_PROFILE}>; rel="profile"')

    with TestClient(create_discovery_app(service)) as client:
        response = client.get("/.well-known/mc-dcat-ap")
        head = client.head("/.well-known/mc-dcat-ap")
        cached = client.get(
            "/.well-known/mc-dcat-ap",
            headers={"If-None-Match": f'W/{response.headers["etag"]}, "other"'},
        )
    assert response.json() == {
        "services": [
            {
                "version": "3.0.1",
                "profile": MATERIALS_COMMONS_DCAT_AP_TIER1_PROFILE,
                "endpoint": "https://provider.example/catalogue/",
                "catalogueId": "https://provider.example/catalogues/public",
                "serviceId": "urn:uuid:catalogue-service",
                "dspVersionDiscovery": ("https://provider.example/dsp/.well-known/dspace-version"),
            }
        ]
    }
    assert head.status_code == 200 and head.content == b""
    assert cached.status_code == 304


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("endpoint", "http://provider.example/catalogue"),
        ("catalogue_id", "relative"),
        ("service_id", "bad%escape"),
        ("dsp_version_discovery", "https://provider.example/dsp/versions"),
    ],
)
def test_dcat_discovery_declaration_rejects_invalid_identifiers(field: str, value: str) -> None:
    values = {
        "endpoint": "https://provider.example/catalogue/",
        "catalogue_id": "https://provider.example/catalogues/public",
        "service_id": "urn:uuid:catalogue-service",
        "dsp_version_discovery": ("https://provider.example/dsp/.well-known/dspace-version"),
    }
    values[field] = value
    with pytest.raises(ValueError, match=field):
        DcatAPDiscoveryService(**values)


def test_neutral_publications_hydrate_from_sql_and_catalogue_is_live() -> None:
    app = create_app("https://provider.example")
    provider, store = app.state.prototype_provider, app.state.prototype_store
    publication = MCDSPDatasetPublication(
        Dataset(
            "https://provider.example/datasets/late",
            "Late dataset",
            "Inserted after provider construction.",
            "https://provider.example/participants/example",
            "Materials Commons prototype publisher",
            (DatasetDistribution(access_url="https://provider.example/files/late.json"),),
        )
    )
    assert isinstance(publication.dataset, DatasetRecord)
    store.save(MCDSPPublicationRecord(dataset=publication))
    store.save(
        MCDSPPublicationRecord(
            service=Service(
                "https://provider.example/services/extra",
                "Extra service",
                "https://provider.example/extra/",
                (MATERIALS_COMMONS_DCAT_AP_TIER1_PROFILE,),
            )
        )
    )
    assert {item.dataset.dataset.id for item in provider.catalog._publications() if item.dataset is not None} >= {
        publication.dataset.id
    }
    assert {item.dataset.id for item in provider.catalog.profile.datasets} >= {publication.dataset.id}


def test_root_relative_distribution_urls_resolve_at_the_protocol_boundary() -> None:
    """Neutral file paths remain relative until projected into a public catalogue."""
    app = create_app("https://provider.example")
    provider = app.state.prototype_provider
    publications = tuple(item.dataset for item in provider.catalog._publications() if item.dataset is not None)
    assert {publication.access_url for publication in publications} == {
        "/files/dataset1.csv",
        "/files/dataset2.json",
    }
    assert {dataset.distribution.access_url for dataset in provider.catalog.profile.datasets} == {
        "https://provider.example/files/dataset1.csv",
        "https://provider.example/files/dataset2.json",
    }


@pytest.mark.parametrize(
    ("format_iri", "media_type_iri"),
    [
        (
            "https://example.org/not-an-eu-file-type",
            "https://example.org/not-an-iana-media-type",
        ),
        (
            "http://publications.europa.eu/resource/authority/file-type/CSV",
            "https://www.iana.org/assignments/media-types/application/json",
        ),
    ],
)
def test_live_store_never_serves_an_unvalidated_profiled_snapshot(format_iri: str, media_type_iri: str) -> None:
    """Unsupported or mismatched controlled values fail before profile claiming."""
    app = create_app("https://provider.example")
    app.state.prototype_store.save(
        MCDSPPublicationRecord(
            dataset=MCDSPDatasetPublication(
                Dataset(
                    "https://provider.example/datasets/invalid",
                    "Invalid controlled values",
                    "A deliberately invalid live-store addition.",
                    "https://provider.example/participants/example",
                    "Materials Commons prototype publisher",
                    (
                        DatasetDistribution(
                            access_url="/files/invalid.bin",
                            format_iri=format_iri,
                            media_type_iri=media_type_iri,
                        ),
                    ),
                )
            )
        )
    )
    with TestClient(app, raise_server_exceptions=False) as client:
        dsp = client.post("/dsp/2025-1/catalog/request", json=_catalog_request())
        dcat = client.get("/mc-dcat-ap/prototype/")
    assert dsp.status_code == dcat.status_code == 500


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


def test_catalogue_content_negotiation_status_and_headers_over_http() -> None:
    with TestClient(create_app("https://provider.example")) as client:
        unacceptable = client.post(
            "/dsp/2025-1/catalog/request",
            json=_catalog_request(),
            headers={"Accept": "text/plain"},
        )
        assert unacceptable.status_code == 406
        assert unacceptable.headers["content-type"] == "application/json"
        assert unacceptable.json()["@type"] == "CatalogError"

        alternate = client.post(
            "/dsp/2025-1/catalog/request",
            json=_catalog_request(),
            headers={"Accept": DCAT_AP_MEDIA_TYPE},
        )
        assert alternate.status_code == 200
        assert alternate.headers["content-type"] == DCAT_AP_MEDIA_TYPE
        assert alternate.headers["vary"] == "Accept"
        assert alternate.headers["link"] == f'<{MATERIALS_COMMONS_DCAT_AP_TIER1_PROFILE}>; rel="profile"'


def test_full_negotiation_and_transfer_emit_the_declared_http_data_address() -> None:
    async def exercise() -> None:
        app = create_app("https://provider.example")
        original = app.state.prototype_provider
        publication = MCDSPDatasetPublication(
            Dataset(
                "https://provider.example/datasets/direct",
                "Direct dataset",
                "A dataset for the full process check.",
                "https://provider.example/participants/example",
                "Materials Commons prototype publisher",
                (DatasetDistribution(access_url="https://provider.example/files/direct.json"),),
            )
        )
        callbacks: list[dict[str, JsonValue]] = []

        async def sender(_url: str, message: dict[str, JsonValue]) -> int:
            callbacks.append(message)
            return 204

        provider = MCDSPProvider(
            replace(
                original.config,
                automatic_progression=False,
                dcat_ap_content_negotiation=False,
            ),
            publications=(MCDSPPublicationRecord(dataset=publication),),
            catalogue_policy=MaterialsCommonsTier1CataloguePolicy(),
            callback_sender=sender,
            uuid_factory=iter(["negotiation", "agreement", "transfer"]).__next__,
        )
        offer = {
            "@id": publication.offer_id,
            "@type": "Offer",
            "target": publication.dataset.id,
            "permission": [{"action": "use"}],
        }
        negotiation = await provider.connector.request_negotiation(
            {
                "@context": [DSP_CONTEXT],
                "@type": "ContractRequestMessage",
                "consumerPid": "consumer",
                "callbackAddress": "https://consumer.example/callback",
                "offer": offer,
            }
        )
        pid = str(negotiation["providerPid"])
        await provider.connector.send_agreement(pid)
        await provider.connector.verify_agreement(
            pid,
            {
                "@context": [DSP_CONTEXT],
                "@type": "ContractAgreementVerificationMessage",
                "providerPid": pid,
                "consumerPid": "consumer",
            },
        )
        await provider.connector.finalize_negotiation(pid)
        transfer = await provider.connector.request_transfer(
            {
                "@context": [DSP_CONTEXT],
                "@type": "TransferRequestMessage",
                "consumerPid": "transfer",
                "callbackAddress": "https://consumer.example/callback",
                "agreementId": "urn:uuid:agreement",
                "format": publication.file_format,
            }
        )
        await provider.connector.start_transfer(str(transfer["providerPid"]))
        assert callbacks[-1]["dataAddress"] == {
            "@type": "DataAddress",
            "endpointType": "https://w3id.org/idsa/v4.1/HTTP",
            "endpoint": publication.access_url,
        }

    asyncio.run(exercise())


def test_console_factory_constructs_without_starting_server() -> None:
    app = create_app()
    configured = app.state.prototype_provider
    assert configured.config.dsp_mount == "/dsp"
    defaulted = MCDSPProvider(
        configured.config,
        publications=configured.catalog._publications(),
    )
    assert isinstance(defaulted.catalog.catalogue_policy, MaterialsCommonsTier1CataloguePolicy)
