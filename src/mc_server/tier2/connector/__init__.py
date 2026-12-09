"""DSP Connector: contract-negotiation and transfer-process control plane.

This subpackage owns the stateful DSP control plane. It reads the Tier 1
catalogue snapshot (its one-way dependency on [``mc_server.tier1``][mc_server.tier1]) to validate
message offers and build transfer data addresses; the catalogue never imports
the connector.
"""

from .service import ConnectorService, UtcClock, UuidFactory

__all__ = ["ConnectorService", "UtcClock", "UuidFactory"]
