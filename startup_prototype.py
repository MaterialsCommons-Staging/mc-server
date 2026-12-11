"""Start the Materials Commons tiers prototype: four example datasets served at Tiers 0, 1 and 2.

This file holds everything specific to the prototype: it builds an in-memory
httk store with the example datasets in ``datasets/`` and the services they
refer to, and hands it to [``serve``][mc_server.server.serve], which composes
and runs the tiers. To serve other datasets, edit the publications here, or
write a startup file of your own that builds another store.

Run it from a checkout, behind an HTTPS-terminating proxy::

    MC_SERVER_BASE_URL=https://data.example.org python startup_prototype.py

``MC_SERVER_BASE_URL`` is the public HTTPS origin (default
``https://localhost:8000``); ``MC_DSP_HOST`` and ``MC_DSP_PORT`` set the
interface and port to listen on (default ``127.0.0.1`` and ``8000``).
"""

import hashlib
import os
from pathlib import Path
from typing import Any

from httk.core import Dataset, DatasetDistribution, Service
from httk.serve.http import ServeApp
from httk.store import Backend, SqlStore

from mc_server.publications import (
    EU_FILE_TYPE_CSV,
    IANA_MEDIA_TYPE_CSV,
    MCDSP_PUBLICATION_DECLARATION,
    MCDSPDatasetPublication,
    MCDSPPublicationRecord,
)
from mc_server.server import CatalogueDescription, create_app, serve
from mc_server.tier0 import DCAT_AP_3_0_1_PROFILE, MATERIALS_COMMONS_DCAT_AP_TIER0_PROFILE
from mc_server.tier1 import DSP_SPECIFICATION_IRI

DATASETS = Path(__file__).resolve().parent / "datasets"
"""The directory holding the example data files."""
DATASET1 = DATASETS / "dataset1.csv"
DATASET2 = DATASETS / "dataset2.json"
DATASET4 = DATASETS / "dataset4.csv"
LICENSE = "http://creativecommons.org/licenses/by/4.0/"
"""The licence of every example dataset: CC BY 4.0."""
PARTNER_SERVICE = "https://partner.example/services/dsp"
"""The illustrative partner DSP connector that holds ``dataset3``."""


def _dataset(base: str, identity: str, title: str, description: str, access_url: str, path: Path) -> Dataset:
    """Describe one example dataset with a single distribution of the file at ``path``."""
    content = path.read_bytes()
    return Dataset(
        f"{base}/datasets/{identity}",
        title,
        description,
        f"{base}/participants/example",
        "Materials Commons prototype publisher",
        (
            DatasetDistribution(
                access_url=access_url,
                byte_size=len(content),
                sha256=hashlib.sha256(content).hexdigest(),
            ),
        ),
    )


def prototype_store(public_base_url: str) -> SqlStore:
    """Build an in-memory store holding the prototype's publications.

    It holds four datasets: ``dataset1`` and ``dataset2``, public files served
    under ``/files``; ``dataset3``, held at a partner's DSP connector; and
    ``dataset4``, obtained only through this provider's connector and served by
    its data plane under ``/data``. It also holds the services they refer to:
    the Tier 0 DCAT-AP companion catalogue and the partner's connector.

    :param public_base_url: Public HTTPS origin the identifiers are minted under.
    :return: The populated store.
    """
    base = public_base_url.rstrip("/")
    publications = (
        MCDSPDatasetPublication(
            _dataset(
                base, "dataset1", "Tabular example", "A small public CSV dataset.", "/files/dataset1.csv", DATASET1
            ),
            license=LICENSE,
        ),
        MCDSPDatasetPublication(
            _dataset(
                base, "dataset2", "JSON example", "A small public JSON dataset.", "/files/dataset2.json", DATASET2
            ),
            license=LICENSE,
        ),
        MCDSPDatasetPublication(
            Dataset(
                f"{base}/datasets/dataset3",
                "Partner-held example",
                "A dataset obtained only through contract negotiation and transfer at a partner's DSP"
                " connector, and therefore not in the Tier 1 catalogue.",
                f"{base}/participants/example",
                "Materials Commons prototype publisher",
                (
                    DatasetDistribution(
                        access_url="https://partner.example/dsp/2025-1",
                        format_iri=EU_FILE_TYPE_CSV,
                        media_type_iri=IANA_MEDIA_TYPE_CSV,
                    ),
                ),
            ),
            license=LICENSE,
            access_service_id=PARTNER_SERVICE,
        ),
        MCDSPDatasetPublication(
            _dataset(
                base,
                "dataset4",
                "Negotiated-access example",
                "A small CSV dataset with no download URL, obtained only through contract negotiation and"
                " transfer at this provider, whose data plane serves it to a started transfer's credential.",
                "/data/dataset4.csv",
                DATASET4,
            ),
            license=LICENSE,
            access_service_id=f"{base}/services/dsp",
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
    store.save(
        MCDSPPublicationRecord(
            service=Service(
                PARTNER_SERVICE,
                "Partner DSP connector (illustrative)",
                "https://partner.example/dsp/2025-1",
                (DSP_SPECIFICATION_IRI,),
                serves_dataset_ids=(f"{base}/datasets/dataset3",),
            )
        )
    )
    return store


def _deployment(public_base_url: str) -> dict[str, Any]:
    """Return the arguments shared by ``create_app`` and ``serve`` for the prototype."""
    base = public_base_url.rstrip("/")
    return {
        "store": prototype_store(base),
        "public_base_url": base,
        "participant_id": f"{base}/participants/example",
        "tier1": CatalogueDescription(
            catalog_id=f"{base}/catalogues/prototype-tier1",
            catalog_title="Materials Commons prototype Tier 1 catalogue",
            catalog_description=(
                "Two public files, catalogued by the Tier 1 catalogue endpoint of a Tier 2 DSP provider"
                " and published as a Tier 0 DCAT-AP catalogue."
            ),
            service_id=f"{base}/services/dsp-tier1",
            service_title="Materials Commons Tier 1 catalogue service",
        ),
        "tier2": CatalogueDescription(
            catalog_id=f"{base}/catalogues/prototype",
            catalog_title="Materials Commons prototype catalogue",
            catalog_description=(
                "Two public files, one dataset obtained only through this provider's DSP connector and"
                " one held at a partner's DSP connector, catalogued by a Tier 2 DSP provider."
            ),
            service_id=f"{base}/services/dsp",
            service_title="Materials Commons Tier 2 DSP service",
        ),
        "tiers": (0, 1, 2),
        "files": {"/dataset1.csv": DATASET1, "/dataset2.json": DATASET2},
        "data_plane_files": {"/dataset4.csv": (f"{base}/datasets/dataset4", DATASET4)},
    }


def create_prototype_app(public_base_url: str = "https://localhost:8000", **options: Any) -> ServeApp:
    r"""Compose the prototype without serving it, for tests and other ASGI servers.

    :param public_base_url: Public HTTPS origin, in visible ASCII.
    :param \*\*options: Further keyword arguments of [``create_app``][mc_server.server.create_app],
        such as ``limits``, ``sessions`` or ``callback_sender``.
    :return: The composed application.
    """
    return create_app(**_deployment(public_base_url), **options)


def main() -> None:
    """Serve the prototype as configured by the environment."""
    serve(
        **_deployment(os.environ.get("MC_SERVER_BASE_URL", "https://localhost:8000")),
        host=os.environ.get("MC_DSP_HOST", "127.0.0.1"),
        port=int(os.environ.get("MC_DSP_PORT", "8000")),
    )


if __name__ == "__main__":
    main()
