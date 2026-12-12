"""Start the Materials Commons tiers prototype.

The prototype serves four small example datasets at Tiers 0, 1 and 2. This file
holds everything that is specific to the prototype, in three steps:

1. ``prototype_store`` puts the example datasets, and the services they refer
   to, into an in-memory httk store.
2. ``prototype_deployment`` describes what to serve: that store, its
   catalogues, the tiers and the data files, and how the Tier 2 provider
   authenticates consumers: with anonymous sessions, whose endpoints it serves
   alongside.
3. ``main`` hands the description to ``mc_server.serve``, which does the rest.

To serve other datasets, edit the store here, or copy this file and build a
store of your own.

Run it from a checkout, behind an HTTPS-terminating proxy::

    MC_SERVER_BASE_URL=https://data.example.org python startup_prototype.py

``MC_SERVER_BASE_URL`` is the public HTTPS origin (default
``https://localhost:8000``); ``MC_DSP_HOST`` and ``MC_DSP_PORT`` set the
interface and port to listen on (default ``127.0.0.1`` and ``8000``).
"""

import hashlib
import os
from pathlib import Path

from httk.core import Dataset, DatasetDistribution, Service
from httk.store import EntryStore

from mc_server import CatalogueDescription, Deployment, Endpoint, Tier2Description, serve
from mc_server.anonymous_session import (
    SESSION_DISCOVERY_PATH,
    SESSION_ENDPOINT_PATH,
    AnonymousSessions,
    create_anonymous_session_app,
    session_error_response,
)
from mc_server.publications import (
    EU_FILE_TYPE_CSV,
    IANA_MEDIA_TYPE_CSV,
    create_publication_store,
    publish_dataset,
    publish_service,
)
from mc_server.tier0 import DCAT_AP_3_0_1_PROFILE, MATERIALS_COMMONS_DCAT_AP_TIER0_PROFILE
from mc_server.tier1 import DSP_SPECIFICATION_IRI

# The example data files, in the datasets/ directory next to this file.
DATASETS = Path(__file__).resolve().parent / "datasets"
DATASET1 = DATASETS / "dataset1.csv"
DATASET2 = DATASETS / "dataset2.json"
DATASET4 = DATASETS / "dataset4.csv"

# Every example dataset is published under CC BY 4.0.
LICENSE = "http://creativecommons.org/licenses/by/4.0/"

# An illustrative partner's DSP connector, which holds dataset3.
PARTNER_SERVICE = "https://partner.example/services/dsp"
PARTNER_ENDPOINT = "https://partner.example/dsp/2025-1"

PUBLISHER_NAME = "Materials Commons prototype publisher"


def file_distribution(access_url: str, path: Path) -> DatasetDistribution:
    """Describe a data file: the URL it is served at, its size and its SHA-256 digest.

    :param access_url: URL of the file, here a path on this server.
    :param path: The file on disk.
    :return: The distribution of the file.
    """
    content = path.read_bytes()
    return DatasetDistribution(
        access_url=access_url,
        byte_size=len(content),
        sha256=hashlib.sha256(content).hexdigest(),
    )


def prototype_store(base_url: str) -> EntryStore:
    """Build an in-memory store holding the prototype's datasets and services.

    :param base_url: Public HTTPS origin under which the identifiers are minted.
    :return: The populated store.
    """
    participant_id = f"{base_url}/participants/example"
    store = create_publication_store()

    # dataset1: a public CSV file, which anyone can download from /files.
    dataset1 = Dataset(
        id=f"{base_url}/datasets/dataset1",
        title="Tabular example",
        description="A small public CSV dataset.",
        publisher_id=participant_id,
        publisher_name=PUBLISHER_NAME,
        distributions=(file_distribution("/files/dataset1.csv", DATASET1),),
    )
    publish_dataset(store, dataset1, license=LICENSE)

    # dataset2: a public JSON file, which anyone can download from /files.
    dataset2 = Dataset(
        id=f"{base_url}/datasets/dataset2",
        title="JSON example",
        description="A small public JSON dataset.",
        publisher_id=participant_id,
        publisher_name=PUBLISHER_NAME,
        distributions=(file_distribution("/files/dataset2.json", DATASET2),),
    )
    publish_dataset(store, dataset2, license=LICENSE)

    # dataset3: held at a partner's DSP connector; it is obtained there, by
    # contract negotiation and transfer, so it has no file here.
    dataset3 = Dataset(
        id=f"{base_url}/datasets/dataset3",
        title="Partner-held example",
        description=(
            "A dataset obtained only through contract negotiation and transfer at a partner's DSP"
            " connector, and therefore not in the Tier 1 catalogue."
        ),
        publisher_id=participant_id,
        publisher_name=PUBLISHER_NAME,
        distributions=(
            DatasetDistribution(
                access_url=PARTNER_ENDPOINT,
                format_iri=EU_FILE_TYPE_CSV,
                media_type_iri=IANA_MEDIA_TYPE_CSV,
            ),
        ),
    )
    publish_dataset(store, dataset3, license=LICENSE, access_service_id=PARTNER_SERVICE)

    # dataset4: obtained only through this provider's own DSP connector. After
    # a transfer starts, this provider's data plane serves the file from /data.
    dataset4 = Dataset(
        id=f"{base_url}/datasets/dataset4",
        title="Negotiated-access example",
        description=(
            "A small CSV dataset with no download URL, obtained only through contract negotiation and"
            " transfer at this provider, whose data plane serves it to a started transfer's credential."
        ),
        publisher_id=participant_id,
        publisher_name=PUBLISHER_NAME,
        distributions=(file_distribution("/data/dataset4.csv", DATASET4),),
    )
    publish_dataset(store, dataset4, license=LICENSE, access_service_id=f"{base_url}/services/dsp")

    # The Tier 0 DCAT-AP catalogue. It is served at the path of its endpoint URL.
    tier0_catalogue = Service(
        id=f"{base_url}/services/mc-dcat-ap",
        title="Materials Commons Tier 0 DCAT-AP catalogue",
        endpoint_url=f"{base_url}/mc-dcat-ap/prototype/",
        conforms_to=(MATERIALS_COMMONS_DCAT_AP_TIER0_PROFILE, DCAT_AP_3_0_1_PROFILE),
    )
    publish_service(store, tier0_catalogue)

    # The partner's DSP connector, which serves dataset3.
    partner_connector = Service(
        id=PARTNER_SERVICE,
        title="Partner DSP connector (illustrative)",
        endpoint_url=PARTNER_ENDPOINT,
        conforms_to=(DSP_SPECIFICATION_IRI,),
        serves_dataset_ids=(f"{base_url}/datasets/dataset3",),
    )
    publish_service(store, partner_connector)

    return store


def prototype_deployment(base_url: str, sessions: AnonymousSessions | None = None) -> Deployment:
    """Describe the prototype server: its store, catalogues, tiers, data files and sessions.

    :param base_url: Public HTTPS origin of the server.
    :param sessions: The anonymous-session issuer; by default a new one with a
        random key. Tests pass their own, to issue tokens themselves.
    :return: The description to hand to ``serve`` or ``create_app``.
    """
    base_url = base_url.rstrip("/")

    # The Tier 1 catalogue: the datasets anyone can download (dataset1 and dataset2).
    tier1_catalogue = CatalogueDescription(
        catalog_id=f"{base_url}/catalogues/prototype-tier1",
        catalog_title="Materials Commons prototype Tier 1 catalogue",
        catalog_description=(
            "Two public files, catalogued by the Tier 1 catalogue endpoint of a Tier 2 DSP provider"
            " and published as a Tier 0 DCAT-AP catalogue."
        ),
        service_id=f"{base_url}/services/dsp-tier1",
        service_title="Materials Commons Tier 1 catalogue service",
    )

    # The Tier 2 provider's catalogue: every dataset in the store.
    tier2_catalogue = CatalogueDescription(
        catalog_id=f"{base_url}/catalogues/prototype",
        catalog_title="Materials Commons prototype catalogue",
        catalog_description=(
            "Two public files, one dataset obtained only through this provider's DSP connector and"
            " one held at a partner's DSP connector, catalogued by a Tier 2 DSP provider."
        ),
        service_id=f"{base_url}/services/dsp",
        service_title="Materials Commons Tier 2 DSP service",
    )

    # The public files, served under /files.
    files = {
        "/dataset1.csv": DATASET1,
        "/dataset2.json": DATASET2,
    }

    # The files served only to a started transfer, under /data, each with its dataset.
    data_plane_files = {
        "/dataset4.csv": (f"{base_url}/datasets/dataset4", DATASET4),
    }

    # Consumers authenticate with anonymous sessions: a client discovers the
    # token endpoint at /.well-known/mc-anonymous-session-version and gets a
    # token from /mc-anonymous-session. The same issuer checks the tokens for
    # the Tier 2 provider.
    if sessions is None:
        sessions = AnonymousSessions()
    session_app = create_anonymous_session_app(sessions)
    session_endpoints = [
        Endpoint(SESSION_DISCOVERY_PATH, session_app, error_response=session_error_response),
        Endpoint(SESSION_ENDPOINT_PATH, session_app, error_response=session_error_response),
    ]

    tier2 = Tier2Description(
        catalogue=tier2_catalogue,
        authenticator=sessions,
        data_plane_files=data_plane_files,
    )

    return Deployment(
        store=prototype_store(base_url),
        public_base_url=base_url,
        participant_id=f"{base_url}/participants/example",
        tiers={0, 1, 2},
        tier1=tier1_catalogue,
        tier2=tier2,
        files=files,
        endpoints=session_endpoints,
    )


def main() -> None:
    """Serve the prototype as configured by the environment."""
    base_url = os.environ.get("MC_SERVER_BASE_URL", "https://localhost:8000")
    host = os.environ.get("MC_DSP_HOST", "127.0.0.1")
    port = int(os.environ.get("MC_DSP_PORT", "8000"))

    deployment = prototype_deployment(base_url)
    serve(deployment, host=host, port=port)


if __name__ == "__main__":
    main()
