"""DSP Connector: contract-negotiation and transfer-process control plane.

This subpackage owns the stateful DSP control plane. It reads the catalog's
offer and dataset profiles (its one-way dependency on
:mod:`mc_server.dsp_tier1.catalog`) to validate message offers and resolve transfer data
addresses; the catalog never imports the connector.
"""

from .service import ConnectorService, UtcClock, UuidFactory

__all__ = ["ConnectorService", "UtcClock", "UuidFactory"]
