"""Start the Materials Commons tiers prototype.

The prototype serves four small example datasets at Tiers 0, 1 and 2. This file
holds everything that is specific to the prototype, in three steps:

1. ``prototype_store`` puts the example datasets, the catalogues and the
   services into an in-memory httk store. A dataset with no access service is
   public; the store says where each catalogue and service is served.
2. ``prototype_app`` hands the store to a separate call into ``mc_server`` for
   each tier, which reads what it serves from the store, and mounts each
   application at the path the store publishes for it: both use the same
   path constants, ``TIER0_PATH`` and the others. Leave out a tier's
   applications and that tier is not served.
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
from httk.store import Backend, EntryStore, SqlStore

from mc_server.anonymous_session import (
    AnonymousSessions,
    create_anonymous_session_app,
    create_anonymous_session_discovery_app,
)
from mc_server.limits import Limits
from mc_server.profiles import (
    DCAT_AP_3_0_1_PROFILE,
    DSP_SPECIFICATION_IRI,
    DSP_VERSION,
    MATERIALS_COMMONS_DCAT_AP_CONTENT_NEGOTIATION,
    MATERIALS_COMMONS_DCAT_AP_TIER0_PROFILE,
    MATERIALS_COMMONS_DSP_TIER1_PROFILE,
)
from mc_server.publications import (
    EU_FILE_TYPE_CSV,
    IANA_MEDIA_TYPE_CSV,
    MCDSP_PUBLICATION_DECLARATION,
    MCDSPCataloguePublication,
    MCDSPDatasetPublication,
    MCDSPPublicationRecord,
)
from mc_server.tier0 import create_tier0_app, create_tier0_discovery_app
from mc_server.tier1 import create_tier1_app, create_tier1_discovery_app
from mc_server.tier2 import Tier2Provider, create_tier2_app, create_tier2_discovery_app
from mc_server.tier2.data_plane import DATA_PLANE_PATH
from mc_server.well_known import create_well_known_app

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
SESSION_PATH = "/mc-anonymous-session"
WELL_KNOWN_PATH = "/.well-known"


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
    """Build an in-memory store holding the prototype's datasets, catalogues and services.

    :param base_url: Public HTTPS origin under which the identifiers are minted.
    :return: The populated store.
    """
    participant_id = f"{base_url}/participants/example"
    store = SqlStore(Backend.sqlite(), entry_families=(MCDSP_PUBLICATION_DECLARATION,))

    # dataset1: a public CSV file, which anyone can download from /files. Having
    # no access service, it is in the Tier 1 catalogue.
    dataset1 = Dataset(
        id=f"{base_url}/datasets/dataset1",
        title="Tabular example",
        description="A small public CSV dataset.",
        publisher_id=participant_id,
        publisher_name=PUBLISHER_NAME,
        distributions=(file_distribution(f"{FILES_PATH}/dataset1.csv", DATASET1),),
    )
    store.save(MCDSPPublicationRecord(dataset=MCDSPDatasetPublication(dataset1, license=LICENSE)))

    # dataset2: a public JSON file, which anyone can download from /files.
    dataset2 = Dataset(
        id=f"{base_url}/datasets/dataset2",
        title="JSON example",
        description="A small public JSON dataset.",
        publisher_id=participant_id,
        publisher_name=PUBLISHER_NAME,
        distributions=(file_distribution(f"{FILES_PATH}/dataset2.json", DATASET2),),
    )
    store.save(MCDSPPublicationRecord(dataset=MCDSPDatasetPublication(dataset2, license=LICENSE)))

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
    store.save(
        MCDSPPublicationRecord(
            dataset=MCDSPDatasetPublication(dataset3, license=LICENSE, access_service_id=PARTNER_SERVICE)
        )
    )

    # dataset4: obtained only through this provider's own DSP connector. After
    # a transfer starts, the provider's data plane serves the file, below the
    # provider's mount at TIER2_PATH.
    dataset4 = Dataset(
        id=f"{base_url}/datasets/dataset4",
        title="Negotiated-access example",
        description=(
            "A small CSV dataset with no download URL, obtained only through contract negotiation and"
            " transfer at this provider, whose data plane serves it to a started transfer's credential."
        ),
        publisher_id=participant_id,
        publisher_name=PUBLISHER_NAME,
        distributions=(file_distribution(f"{TIER2_PATH}{DATA_PLANE_PATH}/dataset4.csv", DATASET4),),
    )
    store.save(
        MCDSPPublicationRecord(
            dataset=MCDSPDatasetPublication(dataset4, license=LICENSE, access_service_id=f"{base_url}/services/dsp")
        )
    )

    # The Tier 1 catalogue: the datasets anyone can download (dataset1 and
    # dataset2), served by Tier 1 DSP catalogue requests at TIER1_PATH, its
    # access service's endpoint. Both catalogues also offer DCAT-AP by Accept.
    tier1_service = Service(
        id=f"{base_url}/services/dsp-tier1",
        title="Materials Commons Tier 1 catalogue service",
        endpoint_url=f"{base_url}{TIER1_PATH}/{DSP_VERSION}",
        conforms_to=(
            MATERIALS_COMMONS_DSP_TIER1_PROFILE,
            MATERIALS_COMMONS_DCAT_AP_CONTENT_NEGOTIATION,
            DCAT_AP_3_0_1_PROFILE,
        ),
    )
    store.save(MCDSPPublicationRecord(service=tier1_service))
    store.save(
        MCDSPPublicationRecord(
            catalogue=MCDSPCataloguePublication(
                id=f"{base_url}/catalogues/prototype-tier1",
                title="Materials Commons prototype Tier 1 catalogue",
                description=(
                    "Two public files, catalogued by a Tier 1 catalogue endpoint and published as a Tier 0 DCAT-AP catalogue."
                ),
                participant_id=participant_id,
                access_service_id=tier1_service.id,
            )
        )
    )

    # The Tier 2 catalogue: every dataset in the store, served by the DSP
    # provider at TIER2_PATH. It is a second catalogue, since Tier 1 forbids
    # the authentication that the provider requires.
    tier2_service = Service(
        id=f"{base_url}/services/dsp",
        title="Materials Commons Tier 2 DSP service",
        endpoint_url=f"{base_url}{TIER2_PATH}/{DSP_VERSION}",
        conforms_to=(DSP_SPECIFICATION_IRI, MATERIALS_COMMONS_DCAT_AP_CONTENT_NEGOTIATION, DCAT_AP_3_0_1_PROFILE),
    )
    store.save(MCDSPPublicationRecord(service=tier2_service))
    store.save(
        MCDSPPublicationRecord(
            catalogue=MCDSPCataloguePublication(
                id=f"{base_url}/catalogues/prototype",
                title="Materials Commons prototype catalogue",
                description=(
                    "Two public files, one dataset obtained only through this provider's DSP connector and"
                    " one held at a partner's DSP connector, catalogued by a Tier 2 DSP provider."
                ),
                participant_id=participant_id,
                access_service_id=tier2_service.id,
            )
        )
    )

    # Tier 0: the Tier 1 catalogue as DCAT-AP, served at TIER0_PATH.
    tier0_catalogue = Service(
        id=f"{base_url}/services/mc-dcat-ap",
        title="Materials Commons Tier 0 DCAT-AP catalogue",
        endpoint_url=f"{base_url}{TIER0_PATH}/",
        conforms_to=(MATERIALS_COMMONS_DCAT_AP_TIER0_PROFILE, DCAT_AP_3_0_1_PROFILE),
    )
    store.save(MCDSPPublicationRecord(service=tier0_catalogue))

    # The partner's DSP connector, which serves dataset3.
    partner_connector = Service(
        id=PARTNER_SERVICE,
        title="Partner DSP connector (illustrative)",
        endpoint_url=PARTNER_ENDPOINT,
        conforms_to=(DSP_SPECIFICATION_IRI,),
        serves_dataset_ids=(f"{base_url}/datasets/dataset3",),
    )
    store.save(MCDSPPublicationRecord(service=partner_connector))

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
    store = prototype_store(base_url)

    # Tier 2 consumers authenticate with anonymous sessions, whose tokens the
    # provider checks with the same issuer and clock.
    if sessions is None:
        sessions = AnonymousSessions()
    provider = Tier2Provider(
        store,
        authenticator=sessions,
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

    # Each part is an application of its own, mounted at the path published for it in the store.
    mounts = [
        ASGIAppMount(TIER0_PATH, create_tier0_app(store)),
        ASGIAppMount(TIER1_PATH, create_tier1_app(store, limits=limits)),
        ASGIAppMount(TIER2_PATH, create_tier2_app(provider, data_files=data_plane_files)),
        ASGIAppMount(FILES_PATH, create_file_map_app(public_files)),
        ASGIAppMount(SESSION_PATH, create_anonymous_session_app(sessions, limits=limits)),
        # The well-known documents: how to discover each tier and the anonymous-session protocol.
        ASGIAppMount(
            WELL_KNOWN_PATH,
            create_well_known_app(
                [
                    create_tier0_discovery_app(store),  # Tier 0: /.well-known/mc-dcat-ap-version
                    create_tier1_discovery_app(store),  # Tier 1: /.well-known/mc-tier1-version
                    create_tier2_discovery_app(provider),  # Tier 2: /.well-known/dspace-version
                    # /.well-known/mc-anonymous-session-version
                    create_anonymous_session_discovery_app(f"{SESSION_PATH}/"),
                ]
            ),
        ),
    ]
    app = compose_asgi_apps(mounts)

    # Handles on the parts, for tests and tools that drive them directly.
    app.state.store = store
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
