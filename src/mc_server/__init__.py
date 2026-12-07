"""Materials Commons prototype DSP server.

Runnable Materials Commons public-catalogue prototype composing the DSP Tier 2
and DCAT-AP GET Tier 0 protocols.
"""

from .server import create_app

__all__ = ["create_app"]
