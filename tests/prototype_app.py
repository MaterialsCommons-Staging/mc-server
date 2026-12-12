"""Compose the prototype deployment for the tests, without serving it, and publish test catalogues."""

from typing import Any

from httk.core import Service
from httk.serve.http import ServeApp
from startup_prototype import prototype_app

from mc_server.catalogue import CatalogService
from mc_server.profiles import (
    DCAT_AP_3_0_1_PROFILE,
    DSP_SPECIFICATION_IRI,
    DSP_VERSION,
    MATERIALS_COMMONS_DCAT_AP_CONTENT_NEGOTIATION,
    MATERIALS_COMMONS_DSP_TIER1_PROFILE,
)
from mc_server.publications import MCDSPCataloguePublication, MCDSPPublicationRecord

TIER1 = (MATERIALS_COMMONS_DSP_TIER1_PROFILE,)
"""The claims of a Tier 1 catalogue's access service without DCAT-AP negotiation."""

TIER1_NEGOTIATING = (
    MATERIALS_COMMONS_DSP_TIER1_PROFILE,
    MATERIALS_COMMONS_DCAT_AP_CONTENT_NEGOTIATION,
    DCAT_AP_3_0_1_PROFILE,
)
"""The claims of a Tier 1 catalogue's access service offering DCAT-AP by ``Accept``."""

TIER2 = (DSP_SPECIFICATION_IRI,)
"""The claims of a Tier 2 provider's access service without DCAT-AP negotiation."""

TIER2_NEGOTIATING = (DSP_SPECIFICATION_IRI, MATERIALS_COMMONS_DCAT_AP_CONTENT_NEGOTIATION, DCAT_AP_3_0_1_PROFILE)
"""The claims of a Tier 2 provider's access service offering DCAT-AP by ``Accept``."""


def create_prototype_app(public_base_url: str = "https://localhost:8000", **options: Any) -> ServeApp:
    """Return the prototype's application, with test options such as ``limits`` and ``sessions``.

    The issuer is exposed as ``app.state.sessions`` so that tests can issue tokens.
    """
    return prototype_app(public_base_url, **options)


def tier1_catalogue(app: ServeApp) -> CatalogService:
    """Return the Tier 1 catalogue of a prototype application's store."""
    return CatalogService(app.state.store)


def catalogue_records(
    base_url: str,
    name: str,
    mount: str,
    conforms_to: tuple[str, ...],
    *,
    participant_id: str | None = None,
    service_id: str | None = None,
    title: str | None = None,
    description: str = "Test catalogue.",
) -> tuple[MCDSPPublicationRecord, MCDSPPublicationRecord]:
    """Return a catalogue publication and its access service, served at ``<base_url><mount>/2025-1``.

    The catalogue is ``<base_url>/catalogues/<name>``, its service by default
    ``<base_url>/services/<name>``.
    """
    service = Service(
        id=service_id or f"{base_url}/services/{name}",
        title=f"{name} service",
        endpoint_url=f"{base_url}{mount}/{DSP_VERSION}",
        conforms_to=conforms_to,
    )
    catalogue = MCDSPCataloguePublication(
        id=f"{base_url}/catalogues/{name}",
        title=title or f"{name} catalogue",
        description=description,
        participant_id=participant_id or f"{base_url}/participants/p",
        access_service_id=service.id,
    )
    return MCDSPPublicationRecord(service=service), MCDSPPublicationRecord(catalogue=catalogue)
