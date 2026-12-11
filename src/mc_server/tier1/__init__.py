"""Materials Commons DSP Tier 1: the DSP catalogue endpoint only.

Tier 1 serves the catalogue request and the dataset request in the DSP
catalogue schema, with an optional DCAT-AP representation selected through
``Accept``. It has no negotiation or transfer, and makes no DSP conformance
claim, so it serves no DSP version discovery: the composing server publishes
its version document at ``/.well-known/mc-tier1``. Tier 2 composes this catalogue with its connector, so
it never depends on [``mc_server.tier2``][mc_server.tier2].
"""

from .api import (
    OwnProcess,
    adapt_protocol_error,
    catalogue_operations,
    create_tier1_app,
    install_route_error_handlers,
    request_error,
    route_error_document,
    unrouted_error,
)
from .catalogue import CatalogService, CatalogueRepresentation
from .config import (
    DSP_SPECIFICATION_IRI,
    DSP_VERSION,
    MATERIALS_COMMONS_DCAT_AP_CONTENT_NEGOTIATION,
    MATERIALS_COMMONS_DSP_TIER1_PROFILE,
    Tier1Config,
)
from .errors import DSP_CONTEXT

__all__ = [
    "DSP_CONTEXT",
    "DSP_SPECIFICATION_IRI",
    "DSP_VERSION",
    "MATERIALS_COMMONS_DCAT_AP_CONTENT_NEGOTIATION",
    "MATERIALS_COMMONS_DSP_TIER1_PROFILE",
    "CatalogService",
    "CatalogueRepresentation",
    "OwnProcess",
    "Tier1Config",
    "adapt_protocol_error",
    "catalogue_operations",
    "create_tier1_app",
    "install_route_error_handlers",
    "request_error",
    "route_error_document",
    "unrouted_error",
]
