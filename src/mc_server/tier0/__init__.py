"""Materials Commons DCAT-AP GET Protocol Tier 0 implementation.

Both operations, discovery and catalogue retrieval, are served from the
packaged OpenAPI contract ``openapi.yaml`` ([``tier0_contract``][mc_server.tier0.app.tier0_contract]),
whose ``profile/`` schemas include the DCAT-AP catalogue schemas that the Tier 1
and Tier 2 contracts also use.
"""

from .app import (
    DcatAPDiscoveryService,
    DcatAPDiscoveryServiceFactory,
    create_dcat_ap_get_app,
    create_discovery_app,
    create_tier0_app,
    create_tier0_discovery_app,
    tier0_contract,
)

__all__ = [
    "DcatAPDiscoveryService",
    "DcatAPDiscoveryServiceFactory",
    "create_dcat_ap_get_app",
    "create_discovery_app",
    "create_tier0_app",
    "create_tier0_discovery_app",
    "tier0_contract",
]
