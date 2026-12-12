"""The conformance IRIs that publications, catalogues and tiers share.

A service publication's ``conforms_to`` names what it is: the access service of
a Tier 1 catalogue claims [``MATERIALS_COMMONS_DSP_TIER1_PROFILE``][mc_server.profiles.MATERIALS_COMMONS_DSP_TIER1_PROFILE],
that of a Tier 2 DSP provider [``DSP_SPECIFICATION_IRI``][mc_server.profiles.DSP_SPECIFICATION_IRI],
and a Tier 0 DCAT-AP companion catalogue both
[``MATERIALS_COMMONS_DCAT_AP_TIER0_PROFILE``][mc_server.profiles.MATERIALS_COMMONS_DCAT_AP_TIER0_PROFILE]
and [``DCAT_AP_3_0_1_PROFILE``][mc_server.profiles.DCAT_AP_3_0_1_PROFILE]. Each
tier finds its own publications by these claims.
"""

DSP_VERSION = "2025-1"
"""Implemented Data Space Protocol version."""

DSP_SPECIFICATION_IRI = "https://eclipse-dataspace-protocol-base.github.io/DataspaceProtocol/2025-1-err2/"
"""DSP specification IRI in the ``dct:conformsTo`` of a DSP connector ``DataService``."""

# Provisional prototype identifiers: RFC 4151 tag URIs, pending the DSP/DCAT-AP
# working-group decision; see the mc-dsp-tiers specs (materials-commons-dsp-tier1.md and
# materials-commons-dcat-ap-get-protocol-tier-0.md).
MATERIALS_COMMONS_DSP_TIER1_PROFILE = "tag:materialscommons.eu,2026:dsp/prototype-tier-1"
"""The Tier 1 profile, claimed by the access service of a Tier 1 catalogue."""

MATERIALS_COMMONS_DCAT_AP_CONTENT_NEGOTIATION = f"{MATERIALS_COMMONS_DSP_TIER1_PROFILE}#dcat-ap-content-negotiation"
"""Claimed by a DSP catalogue access service that offers DCAT-AP through ``Accept`` profile selection."""

MATERIALS_COMMONS_DCAT_AP_TIER0_PROFILE = "tag:materialscommons.eu,2026:mc-dcat-ap/prototype-tier-0"
"""The Tier 0 profile, claimed by a Tier 0 DCAT-AP companion catalogue."""

DCAT_AP_3_0_1_PROFILE = "https://semiceu.github.io/DCAT-AP/releases/3.0.1/"
"""DCAT-AP 3.0.1."""

DCAT_AP_MEDIA_TYPE = f'application/ld+json; profile="{DCAT_AP_3_0_1_PROFILE}"'
"""The media type of a DCAT-AP 3.0.1 JSON-LD representation."""

__all__ = [
    "DCAT_AP_3_0_1_PROFILE",
    "DCAT_AP_MEDIA_TYPE",
    "DSP_SPECIFICATION_IRI",
    "DSP_VERSION",
    "MATERIALS_COMMONS_DCAT_AP_CONTENT_NEGOTIATION",
    "MATERIALS_COMMONS_DCAT_AP_TIER0_PROFILE",
    "MATERIALS_COMMONS_DSP_TIER1_PROFILE",
]
