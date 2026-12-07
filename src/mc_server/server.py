"""Run the composed Materials Commons tiers prototype.

The application serves the two data files under ``/files``; the Tier 2 DSP
provider under ``/dsp``, whose catalogue is the Tier 1 catalogue endpoint
(paginated, with DCAT-AP profile selection) and which adds contract negotiation
and transfer; the Tier 0 DCAT-AP catalogue, a static-capable ``GET`` of the same
complete catalogue under the DCAT-AP context, under ``/mc-dcat-ap/prototype/``;
and the Tier 0 well-known discovery document at the root.
"""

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
from mc_server.tier1 import Tier1Config
from mc_server.tier2 import MCDSPProvider, create_dsp_app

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
    """Declare the Tier 0 companion catalogue, pointing at the ``/dsp`` version discovery."""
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
    """Create the file, Tier 2 DSP, Tier 0 DCAT-AP GET, and discovery applications.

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
                "Materials Commons Tier 0 DCAT-AP catalogue",
                f"{base}/mc-dcat-ap/prototype/",
                (MATERIALS_COMMONS_DCAT_AP_TIER0_PROFILE, DCAT_AP_3_0_1_PROFILE),
            )
        )
    )
    provider = MCDSPProvider(
        Tier1Config(
            public_base_url=base,
            dsp_mount="/dsp",
            service_id=f"{base}/services/dsp",
            service_title="Materials Commons Tier 2 DSP service",
            participant_id=f"{base}/participants/example",
            catalog_id=f"{base}/catalogues/prototype",
            catalog_title="Materials Commons prototype catalogue",
            catalog_description=(
                "Two public files, catalogued by the Tier 1 catalogue endpoint of a Tier 2 DSP provider"
                " and published as a Tier 0 DCAT-AP catalogue."
            ),
            dcat_ap_content_negotiation=True,
        ),
        store=store,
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
