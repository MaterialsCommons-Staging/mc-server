"""End-to-end checks for the independent Materials Commons DSP Tier 2 provider."""

import asyncio
import hashlib
import json
from dataclasses import replace
from importlib.resources import files

import pytest
from httk.core import Dataset, DatasetDistribution, DatasetRecord, Service
from httk.core.register import known_entry_families, known_entry_records
from starlette.testclient import TestClient

from mc_server import create_app
from mc_server.publications import (
    MCDSP_PUBLICATION_DECLARATION,
    MCDSPDatasetPublication,
    MCDSPPublicationEntry,
    MCDSPPublicationRecord,
)
from mc_server.tier0 import (
    DCAT_AP_MEDIA_TYPE,
    MATERIALS_COMMONS_DCAT_AP_TIER0_PROFILE,
)
from mc_server.tier2 import (
    DSP_CONTEXT,
    JsonValue,
    MaterialsCommonsTier1CataloguePolicy,
    MCDSPProvider,
)
from mc_server.tier2.validation import mcdsp_contract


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
    upstream = files("mc_server.dsp_schemas")
    provenance = json.loads(upstream.joinpath("provenance.json").read_text(encoding="utf-8"))
    assert len(provenance["artifacts"]) == 69
    for artifact in provenance["artifacts"]:
        root = files(artifact.get("package", "mc_server.dsp_schemas"))
        content = root.joinpath(artifact["path"]).read_bytes()
        assert hashlib.sha256(content).hexdigest() == artifact["sha256"]
    tier2 = files("mc_server.tier2")
    owned_contracts = [tier2.joinpath("openapi.yaml")]
    owned_contracts.extend(tier2.joinpath("profile").iterdir())
    for contract in owned_contracts:
        if contract.name.endswith((".json", ".yaml")):
            assert "schemas.httk.org" not in contract.read_text(encoding="utf-8")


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
                (MATERIALS_COMMONS_DCAT_AP_TIER0_PROFILE,),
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
        assert alternate.headers["link"] == f'<{MATERIALS_COMMONS_DCAT_AP_TIER0_PROFILE}>; rel="profile"'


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
