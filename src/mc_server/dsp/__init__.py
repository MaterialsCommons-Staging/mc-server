"""Data Space Protocol message plumbing shared by the DSP tiers.

The error documents, route classification and common message checks of DSP
2025-1, used by the Tier 1 catalogue endpoint, the Tier 2 provider and the
catalogue they serve, and the identifiers of DSP itself.
"""

DSP_VERSION = "2025-1"
"""Implemented Data Space Protocol version."""

DSP_SPECIFICATION_IRI = "https://eclipse-dataspace-protocol-base.github.io/DataspaceProtocol/2025-1-err2/"
"""DSP specification IRI in the ``dct:conformsTo`` of a DSP connector ``DataService``."""

__all__ = ["DSP_SPECIFICATION_IRI", "DSP_VERSION"]
