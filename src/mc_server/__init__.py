"""Materials Commons tiers prototype server.

The tiers are separate packages: :mod:`mc_server.tier0` (static-capable DCAT-AP
``GET`` catalogue and well-known discovery), :mod:`mc_server.tier1` (the DSP
catalogue endpoint) and :mod:`mc_server.tier2` (the DSP provider: the Tier 1
catalogue plus contract negotiation and transfer). :func:`create_app` composes
the files, Tier 0, and a Tier 2 provider at ``/dsp``.
"""

from .server import create_app

__all__ = ["create_app"]
