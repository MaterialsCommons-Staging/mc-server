"""End-to-end checks for the Materials Commons DSP Tier 2 provider (catalogue plus connector)."""

import asyncio
import hashlib
import json
from importlib.resources import files

import pytest
from httk.core import Dataset, DatasetDistribution
from httk.core.register import known_entry_families, known_entry_records
from httk.serve.jsondata import JsonValue
from prototype_app import TIER2, catalogue_records, create_prototype_app, tier1_catalogue
from starlette.testclient import TestClient

from mc_server.anonymous_session import AnonymousSessions
from mc_server.dsp.errors import DSP_CONTEXT
from mc_server.profiles import DSP_SPECIFICATION_IRI
from mc_server.publications import (
    MCDSP_PUBLICATION_DECLARATION,
    MCDSPDatasetPublication,
    MCDSPPublicationEntry,
    MCDSPPublicationRecord,
)
from mc_server.tier2 import Tier2Provider
from mc_server.tier2.validation import mcdsp_contract

LICENSE = "http://creativecommons.org/licenses/by/4.0/"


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
    assert len(provenance["artifacts"]) == 72
    for artifact in provenance["artifacts"]:
        root = files(artifact.get("package", "mc_server.dsp_schemas"))
        content = root.joinpath(artifact["path"]).read_bytes()
        assert hashlib.sha256(content).hexdigest() == artifact["sha256"]
    owned_contracts = []
    for package in ("mc_server.tier0", "mc_server.tier1", "mc_server.tier2"):
        owned_contracts.append(files(package).joinpath("openapi.yaml"))
        owned_contracts.extend(files(package).joinpath("profile").iterdir())
    for contract in owned_contracts:
        if contract.name.endswith((".json", ".yaml")):
            assert "schemas.httk.org" not in contract.read_text(encoding="utf-8")


@pytest.mark.parametrize(
    ("format_iri", "media_type_iri", "license"),
    [
        (
            "https://example.org/not-an-eu-file-type",
            "https://example.org/not-an-iana-media-type",
            LICENSE,
        ),
        (
            "http://publications.europa.eu/resource/authority/file-type/CSV",
            "https://www.iana.org/assignments/media-types/application/json",
            LICENSE,
        ),
        (
            "http://publications.europa.eu/resource/authority/file-type/JSON",
            "https://www.iana.org/assignments/media-types/application/json",
            None,
        ),
    ],
)
def test_live_store_never_serves_an_unvalidated_profiled_snapshot(
    format_iri: str, media_type_iri: str, license: str | None
) -> None:
    """Unsupported or mismatched controlled values, or a missing licence, fail before profile claiming."""
    app = create_prototype_app("https://provider.example")
    app.state.store.save(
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
                ),
                license=license,
            )
        )
    )
    with TestClient(app, raise_server_exceptions=False) as client:
        dsp = client.post("/dsp/2025-1/catalog/request", json=_catalog_request())
        dcat = client.get("/mc-dcat-ap/prototype/")
    assert dsp.status_code == dcat.status_code == 500


def test_full_negotiation_and_transfer_emit_the_declared_http_data_address() -> None:
    async def exercise() -> None:
        app = create_prototype_app("https://provider.example")
        original = app.state.provider
        publication = MCDSPDatasetPublication(
            Dataset(
                "https://provider.example/datasets/direct",
                "Direct dataset",
                "A dataset for the full process check.",
                "https://provider.example/participants/example",
                "Materials Commons prototype publisher",
                (DatasetDistribution(access_url="https://provider.example/files/direct.json"),),
            ),
            license=LICENSE,
        )
        callbacks: list[dict[str, JsonValue]] = []

        async def sender(_url: str, message: dict[str, JsonValue]) -> int:
            callbacks.append(message)
            return 204

        provider = Tier2Provider(
            authenticator=AnonymousSessions(),
            publications=(
                MCDSPPublicationRecord(dataset=publication),
                *catalogue_records(
                    original.config.public_base_url,
                    "dsp",
                    original.config.dsp_mount,
                    TIER2,
                    participant_id=original.config.participant_id,
                ),
            ),
            automatic_progression=False,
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
            },
            consumer="urn:uuid:party",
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
            consumer="urn:uuid:party",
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
            },
            consumer="urn:uuid:party",
        )
        await provider.connector.start_transfer(str(transfer["providerPid"]))
        assert callbacks[-1]["dataAddress"] == {
            "@type": "DataAddress",
            "endpointType": "https://w3id.org/idsa/v4.1/HTTP",
            "endpoint": publication.access_url,
        }

    asyncio.run(exercise())


def test_provider_requires_an_authenticator() -> None:
    """A provider that cannot bind consumers is refused."""
    app = create_prototype_app("https://provider.example")
    composed, store = app.state.provider, app.state.store
    with pytest.raises(TypeError):
        Tier2Provider(store)  # type: ignore[call-arg]
    with pytest.raises(TypeError, match="authenticator"):
        Tier2Provider(store, authenticator=object())  # type: ignore[arg-type]
    provider = Tier2Provider(store, authenticator=composed.authenticator)
    assert provider.catalog is not composed.catalog
    assert provider.config == composed.config


def test_provider_access_service_claims_dsp_and_the_tier1_service_does_not() -> None:
    """Tier 1 section 8.6: the provider meets DSP in full and may claim it; the Tier 1 catalogue never does."""
    app = create_prototype_app("https://provider.example")
    provider = app.state.provider
    assert provider.catalog.profile.data_service.conforms_to == (
        DSP_SPECIFICATION_IRI,
        "tag:materialscommons.eu,2026:dsp/prototype-tier-1#dcat-ap-content-negotiation",
        "https://semiceu.github.io/DCAT-AP/releases/3.0.1/",
    )
    assert tier1_catalogue(app).profile.data_service.conforms_to == (
        "tag:materialscommons.eu,2026:dsp/prototype-tier-1",
        "tag:materialscommons.eu,2026:dsp/prototype-tier-1#dcat-ap-content-negotiation",
        "https://semiceu.github.io/DCAT-AP/releases/3.0.1/",
    )
