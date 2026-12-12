"""Start the Materials Commons tiers prototype.

The prototype serves four small example datasets at Tiers 0, 1 and 2. This file
holds everything that is specific to the prototype, in three steps:

1. ``prototype_store`` puts the example datasets, and the services they refer
   to, into an in-memory httk store.
2. ``prototype_app`` builds each tier as an application of its own, with
   separate calls into ``mc_server``, and mounts each at a path chosen here.
   Leave out a tier's applications and that tier is not served.
3. ``main`` runs the result with uvicorn.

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

import uvicorn
from httk.core import Dataset, DatasetDistribution, Service
from httk.serve import ASGIAppMount, compose_asgi_apps
from httk.serve.http import ServeApp, WebhookSender, create_file_map_app
from httk.store import EntryStore

from mc_server.anonymous_session import AnonymousSessions, create_anonymous_session_app
from mc_server.limits import Limits
from mc_server.origin import create_origin_app
from mc_server.publications import (
    EU_FILE_TYPE_CSV,
    IANA_MEDIA_TYPE_CSV,
    create_publication_store,
    publish_dataset,
    publish_service,
)
from mc_server.tier0 import (
    DCAT_AP_3_0_1_PROFILE,
    MATERIALS_COMMONS_DCAT_AP_TIER0_PROFILE,
    create_dcat_ap_get_app,
    create_discovery_app,
)
from mc_server.tier1 import (
    DSP_SPECIFICATION_IRI,
    CatalogService,
    Tier1Config,
    create_tier1_app,
    create_tier1_discovery_app,
)
from mc_server.tier2 import MCDSPProvider, create_data_plane_app, create_dsp_app, create_dsp_discovery_app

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

# Where each part of the server is mounted, below the public origin.
TIER0_PATH = "/mc-dcat-ap/prototype"
TIER1_PATH = "/mc-tier1"
TIER2_PATH = "/dsp"
FILES_PATH = "/files"
DATA_PLANE_PATH = "/data"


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
        distributions=(file_distribution(f"{FILES_PATH}/dataset1.csv", DATASET1),),
    )
    publish_dataset(store, dataset1, license=LICENSE)

    # dataset2: a public JSON file, which anyone can download from /files.
    dataset2 = Dataset(
        id=f"{base_url}/datasets/dataset2",
        title="JSON example",
        description="A small public JSON dataset.",
        publisher_id=participant_id,
        publisher_name=PUBLISHER_NAME,
        distributions=(file_distribution(f"{FILES_PATH}/dataset2.json", DATASET2),),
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
        distributions=(file_distribution(f"{DATA_PLANE_PATH}/dataset4.csv", DATASET4),),
    )
    publish_dataset(store, dataset4, license=LICENSE, access_service_id=f"{base_url}/services/dsp")

    # The Tier 0 DCAT-AP catalogue, which prototype_app mounts at TIER0_PATH.
    tier0_catalogue = Service(
        id=f"{base_url}/services/mc-dcat-ap",
        title="Materials Commons Tier 0 DCAT-AP catalogue",
        endpoint_url=f"{base_url}{TIER0_PATH}/",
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


def prototype_app(
    base_url: str,
    *,
    sessions: AnonymousSessions | None = None,
    limits: Limits | None = None,
    callback_sender: WebhookSender | None = None,
    allow_private_callback_addresses: bool = False,
) -> ServeApp:
    """Build the prototype server: every tier is a separate application, mounted at a path chosen here.

    :param base_url: Public HTTPS origin of the server.
    :param sessions: The anonymous-session issuer; by default a new one with a
        random key. Tests pass their own, to issue tokens themselves.
    :param limits: Partial request and resource limits (see ``mc_server.limits``);
        by default ``DEFAULT_LIMITS``.
    :param callback_sender: Optional transport of the provider's callbacks to
        consumers, for tests.
    :param allow_private_callback_addresses: Admit consumer callbacks to
        private addresses; for tests and closed networks only.
    :return: The server, ready to run with uvicorn.
    """
    base_url = base_url.rstrip("/")
    participant_id = f"{base_url}/participants/example"
    store = prototype_store(base_url)

    # Tier 1: the catalogue of the datasets anyone can download (dataset1 and
    # dataset2), mounted at TIER1_PATH.
    tier1_catalogue = CatalogService(
        Tier1Config(
            public_base_url=base_url,
            participant_id=participant_id,
            catalog_id=f"{base_url}/catalogues/prototype-tier1",
            catalog_title="Materials Commons prototype Tier 1 catalogue",
            catalog_description=(
                "Two public files, catalogued by a Tier 1 catalogue endpoint and published as a Tier 0"
                " DCAT-AP catalogue."
            ),
            service_id=f"{base_url}/services/dsp-tier1",
            service_title="Materials Commons Tier 1 catalogue service",
            dsp_mount=TIER1_PATH,
            dcat_ap_content_negotiation=True,
        ),
        store=store,
    )

    # Tier 2: the DSP provider, mounted at TIER2_PATH, whose catalogue holds
    # every dataset in the store. Consumers authenticate with anonymous
    # sessions, whose tokens the provider checks with the same issuer and clock.
    if sessions is None:
        sessions = AnonymousSessions()
    provider = MCDSPProvider(
        Tier1Config(
            public_base_url=base_url,
            participant_id=participant_id,
            catalog_id=f"{base_url}/catalogues/prototype",
            catalog_title="Materials Commons prototype catalogue",
            catalog_description=(
                "Two public files, one dataset obtained only through this provider's DSP connector and"
                " one held at a partner's DSP connector, catalogued by a Tier 2 DSP provider."
            ),
            service_id=f"{base_url}/services/dsp",
            service_title="Materials Commons Tier 2 DSP service",
            dsp_mount=TIER2_PATH,
            dcat_ap_content_negotiation=True,
        ),
        authenticator=sessions,
        store=store,
        utc_clock=sessions.clock,
        limits=limits,
        callback_sender=callback_sender,
        allow_private_callback_addresses=allow_private_callback_addresses,
    )

    # The files: public ones anyone can download, and dataset4, which the
    # provider's data plane serves only to a started transfer.
    public_files = {
        "/dataset1.csv": DATASET1,
        "/dataset2.json": DATASET2,
    }
    data_plane_files = {
        "/dataset4.csv": (f"{base_url}/datasets/dataset4", DATASET4),
    }

    # Each part is an application of its own, mounted at its path.
    mounts = [
        # Tier 0: the complete Tier 1 catalogue as DCAT-AP, where the store's Tier 0 service says it is.
        ASGIAppMount(TIER0_PATH, create_dcat_ap_get_app(tier1_catalogue.dcat_catalogue)),
        ASGIAppMount(TIER1_PATH, create_tier1_app(tier1_catalogue, limits=limits)),
        ASGIAppMount(TIER2_PATH, create_dsp_app(provider)),
        ASGIAppMount(DATA_PLANE_PATH, create_data_plane_app(provider, data_plane_files)),
        ASGIAppMount(FILES_PATH, create_file_map_app(public_files)),
    ]

    # The documents at fixed paths of the origin: how to discover each tier,
    # and the anonymous-session protocol.
    origin = create_origin_app(
        [
            create_discovery_app(tier1_catalogue.dcat_ap_discovery),  # Tier 0: /.well-known/mc-dcat-ap
            create_tier1_discovery_app(tier1_catalogue),  # Tier 1: /.well-known/mc-tier1
            create_dsp_discovery_app(provider),  # Tier 2: /.well-known/dspace-version
            # /.well-known/mc-anonymous-session-version, and the token endpoint /mc-anonymous-session
            create_anonymous_session_app(sessions, limits=limits),
        ]
    )

    app = compose_asgi_apps(mounts, root=ASGIAppMount("/", origin))

    # Handles on the parts, for tests and tools that drive them directly.
    app.state.store = store
    app.state.catalogue = tier1_catalogue
    app.state.provider = provider
    app.state.sessions = sessions
    return app


def main() -> None:
    """Serve the prototype as configured by the environment."""
    base_url = os.environ.get("MC_SERVER_BASE_URL", "https://localhost:8000")
    host = os.environ.get("MC_DSP_HOST", "127.0.0.1")
    port = int(os.environ.get("MC_DSP_PORT", "8000"))

    app = prototype_app(base_url)
    uvicorn.run(app, host=host, port=port)


if __name__ == "__main__":
    main()
