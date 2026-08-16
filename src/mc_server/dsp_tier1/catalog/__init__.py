"""DSP Catalog protocol: discovery, catalogue, and dataset documents.

This subpackage owns the DSP discovery side (version document, catalog request,
dataset request) and its DCAT-AP projection. It depends only on
:mod:`mc_server.dsp_tier1.errors` and :mod:`mc_server.dsp_tier1.messages`; it never imports the
connector subpackage.
"""

from .service import CatalogService

__all__ = ["CatalogService"]
