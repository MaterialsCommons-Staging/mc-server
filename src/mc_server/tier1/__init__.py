"""Materials Commons DSP Tier 1: the DSP catalogue endpoint only.

Tier 1 serves the catalogue request and the dataset request in the DSP
catalogue schema, with an optional DCAT-AP representation selected through
``Accept``. It has no negotiation or transfer, and makes no DSP conformance
claim, so it serves no DSP version discovery: [``create_tier1_discovery_app``][mc_server.tier1.api.create_tier1_discovery_app]
publishes its version document at ``/.well-known/mc-tier1-version``. Both read the
store's Tier 1 catalogue through [``mc_server.catalogue``][mc_server.catalogue].
Tier 2 reuses this request handling for its own catalogue, so Tier 1 never
depends on [``mc_server.tier2``][mc_server.tier2].
"""

from .api import (
    TIER1_DISCOVERY_PATH,
    OwnProcess,
    adapt_protocol_error,
    boundary_error_response,
    catalogue_operations,
    create_tier1_app,
    create_tier1_discovery_app,
    install_route_error_handlers,
    origin_version_document,
    request_error,
    route_error_document,
    unrouted_error,
)

__all__ = [
    "TIER1_DISCOVERY_PATH",
    "OwnProcess",
    "adapt_protocol_error",
    "boundary_error_response",
    "catalogue_operations",
    "create_tier1_app",
    "create_tier1_discovery_app",
    "install_route_error_handlers",
    "origin_version_document",
    "request_error",
    "route_error_document",
    "unrouted_error",
]
