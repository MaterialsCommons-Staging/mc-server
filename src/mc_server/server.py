"""Run the complete Materials Commons DSP/DCAT-AP Tier 2 prototype."""

import hashlib
import os
from pathlib import Path

from httk.core import Dataset, DatasetDistribution, Service
from httk.serve import ASGIAppMount, compose_asgi_apps
from httk.serve.http import create_file_map_app
from httk.serve.http.webhook import WebhookSender
from httk.store import Backend, SqlStore

from mc_server.publications import MCDSP_PUBLICATION_DECLARATION, MCDSPDatasetPublication, MCDSPPublicationRecord
from mc_server.tier0 import (
    DCAT_AP_3_0_1_PROFILE,
    MATERIALS_COMMONS_DCAT_AP_TIER0_PROFILE,
    DcatAPDiscoveryService,
    create_dcat_ap_get_app,
    create_discovery_app,
)
from mc_server.tier2 import (
    MATERIALS_COMMONS_DCAT_AP_CONTENT_NEGOTIATION,
    MATERIALS_COMMONS_DSP_TIER1_PROFILE,
    MaterialsCommonsTier1CataloguePolicy,
    MCDSPProvider,
    MCDSPProviderConfig,
    create_dsp_app,
)

LICENSE = "http://creativecommons.org/licenses/by/4.0/"
PACKAGE_DIRECTORY = Path(__file__).resolve().parent
DATASET1 = PACKAGE_DIRECTORY / "dataset1.csv"
DATASET2 = PACKAGE_DIRECTORY / "dataset2.json"


def _dataset(base: str, identity: str, title: str, description: str, filename: str, path: Path) -> Dataset:
    content = path.read_bytes()
    return Dataset(
        f"{base}/datasets/{identity}",
        title,
        description,
        f"{base}/participants/example",
        "Materials Commons prototype publisher",
        (
            DatasetDistribution(
                access_url=f"/files/{filename}",
                byte_size=len(content),
                sha256=hashlib.sha256(content).hexdigest(),
            ),
        ),
    )


def _dcat_ap_discovery(provider: MCDSPProvider) -> DcatAPDiscoveryService:
    """Adapt the live DSP catalogue service to the companion GET protocol."""
    profile = provider.catalog.profile
    matching = [
        service
        for service in profile.dcat_data_services
        if MATERIALS_COMMONS_DCAT_AP_TIER0_PROFILE in service.conforms_to
        and DCAT_AP_3_0_1_PROFILE in service.conforms_to
    ]
    if len(matching) != 1:
        raise RuntimeError("the prototype requires exactly one DCAT-AP companion service")
    service = matching[0]
    return DcatAPDiscoveryService(
        endpoint=service.endpoint_url,
        catalogue_id=profile.id,
        service_id=service.id,
        dsp_version_discovery=(f"{provider.config.connector_root_url}/.well-known/dspace-version"),
    )


def create_app(public_base_url: str = "https://localhost:8000", *, callback_sender: WebhookSender | None = None):
    """Create the file, DSP, DCAT-AP GET, and discovery applications.

    :param public_base_url: Public HTTPS origin.
    :param callback_sender: Optional callback transport for controlled deployments or tests.
    :return: Composed ASGI application.
    """
    base = public_base_url.rstrip("/")
    publications = (
        MCDSPDatasetPublication(
            _dataset(
                base,
                "dataset1",
                "Tabular example",
                "A small public CSV dataset.",
                "dataset1.csv",
                DATASET1,
            ),
            license=LICENSE,
        ),
        MCDSPDatasetPublication(
            _dataset(
                base,
                "dataset2",
                "JSON example",
                "A small public JSON dataset.",
                "dataset2.json",
                DATASET2,
            ),
            license=LICENSE,
        ),
    )
    store = SqlStore(Backend.sqlite(), entry_families=(MCDSP_PUBLICATION_DECLARATION,))
    for publication in publications:
        store.save(MCDSPPublicationRecord(dataset=publication))
    store.save(
        MCDSPPublicationRecord(
            service=Service(
                f"{base}/services/mc-dcat-ap",
                "Materials Commons public DCAT-AP catalogue",
                f"{base}/mc-dcat-ap/prototype/",
                (MATERIALS_COMMONS_DCAT_AP_TIER0_PROFILE, DCAT_AP_3_0_1_PROFILE),
            )
        )
    )
    provider = MCDSPProvider(
        MCDSPProviderConfig(
            public_base_url=base,
            dsp_mount="/dsp",
            service_id=f"{base}/services/dsp",
            service_title="Materials Commons DSP Tier 2 prototype service",
            participant_id=f"{base}/participants/example",
            catalog_id=f"{base}/catalogues/prototype",
            catalog_title="Materials Commons Tier 2 prototype catalogue",
            catalog_description="Two public files exposed through DSP and DCAT-AP Tier 2.",
            dcat_ap_content_negotiation=True,
            dsp_profile=MATERIALS_COMMONS_DSP_TIER1_PROFILE,
            dcat_ap_profile=MATERIALS_COMMONS_DCAT_AP_TIER0_PROFILE,
            dcat_ap_content_negotiation_profile=MATERIALS_COMMONS_DCAT_AP_CONTENT_NEGOTIATION,
        ),
        store=store,
        catalogue_policy=MaterialsCommonsTier1CataloguePolicy(),
        callback_sender=callback_sender,
    )
    app = compose_asgi_apps(
        [
            ASGIAppMount(
                "/files",
                create_file_map_app({"/dataset1.csv": DATASET1, "/dataset2.json": DATASET2}),
            ),
            ASGIAppMount("/dsp", create_dsp_app(provider)),
            ASGIAppMount(
                "/mc-dcat-ap/prototype",
                create_dcat_ap_get_app(provider.catalog.dcat_catalogue),
            ),
        ],
        root=ASGIAppMount("/", create_discovery_app(lambda: _dcat_ap_discovery(provider))),
    )
    app.state.prototype_store = store
    app.state.prototype_provider = provider
    return app


def main() -> None:
    """Run behind an HTTPS-terminating deployment proxy."""
    import uvicorn

    uvicorn.run(
        create_app(os.environ.get("MC_SERVER_BASE_URL", "https://localhost:8000")),
        host=os.environ.get("MC_DSP_HOST", "127.0.0.1"),
        port=int(os.environ.get("MC_DSP_PORT", "8000")),
    )


__all__ = ["create_app", "main"]
