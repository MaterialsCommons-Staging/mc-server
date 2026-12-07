"""Validated configuration and durable publication records for DSP serving."""

from dataclasses import dataclass
from urllib.parse import urlsplit

from mc_server.publications import (
    EU_FILE_TYPE_CSV,
    EU_FILE_TYPE_JSON,
    IANA_MEDIA_TYPE_CSV,
    IANA_MEDIA_TYPE_JSON,
    _absolute_iri,
    _publication_url,
    https_url,
    nonempty,
)
from mc_server.tier0 import (
    DCAT_AP_3_0_1_PROFILE,
    MATERIALS_COMMONS_DCAT_AP_TIER0_PROFILE,
)

DSP_VERSION = "2025-1"
"""Implemented Data Space Protocol version."""

HTTP_ENDPOINT_TYPE = "https://w3id.org/idsa/v4.1/HTTP"
"""Official DSP endpoint type used by HTTPS-pull data addresses."""

DSP_2025_1_SPECIFICATION = "https://eclipse-dataspace-protocol-base.github.io/DataspaceProtocol/2025-1-err1/"
# Provisional prototype identifiers: RFC 4151 tag URIs, pending the DSP/DCAT-AP
# working-group decision; see the mc-dsp-tiers specs (materials-commons-dsp-tier1.md).
MATERIALS_COMMONS_DSP_TIER1_PROFILE = "tag:materialscommons.eu,2026:dsp/prototype-tier-1"
MATERIALS_COMMONS_DCAT_AP_CONTENT_NEGOTIATION = f"{MATERIALS_COMMONS_DSP_TIER1_PROFILE}#dcat-ap-content-negotiation"

SPDX_SHA256 = "https://spdx.org/rdf/terms#checksumAlgorithm_sha256"


def _https_origin(field_name: str, value: object) -> str:
    text = https_url(field_name, value, reject_query=True)
    if urlsplit(text).path not in {"", "/"}:
        raise ValueError(f"{field_name} must be an absolute HTTPS origin")
    return text.rstrip("/")


def _mount_path(value: object) -> str:
    text = nonempty("dsp_mount", value)
    if (
        not text.startswith("/")
        or text == "/"
        or text.endswith("/")
        or "//" in text
        or "?" in text
        or "#" in text
        or "%" in text
        or any(part in {"", ".", ".."} for part in text[1:].split("/"))
    ):
        raise ValueError("dsp_mount must be a canonical root-relative mount path")
    return text


@dataclass(frozen=True, slots=True)
class MCDSPProviderConfig:
    """Configure global DSP minimal service and catalogue metadata."""

    public_base_url: str
    service_id: str
    service_title: str
    participant_id: str
    catalog_id: str
    catalog_title: str
    catalog_description: str
    dsp_mount: str = "/dsp"
    automatic_progression: bool = True
    dcat_ap_content_negotiation: bool = False
    dsp_profile: str = MATERIALS_COMMONS_DSP_TIER1_PROFILE
    dcat_ap_profile: str = MATERIALS_COMMONS_DCAT_AP_TIER0_PROFILE
    dcat_ap_content_negotiation_profile: str = MATERIALS_COMMONS_DCAT_AP_CONTENT_NEGOTIATION

    def __post_init__(self) -> None:
        object.__setattr__(
            self,
            "public_base_url",
            _https_origin("public_base_url", self.public_base_url),
        )
        object.__setattr__(self, "dsp_mount", _mount_path(self.dsp_mount))
        for name in ("service_id", "participant_id", "catalog_id"):
            object.__setattr__(self, name, _absolute_iri(name, getattr(self, name)))
        for name in ("service_title", "catalog_title", "catalog_description"):
            object.__setattr__(self, name, nonempty(name, getattr(self, name)))
        for name in (
            "dsp_profile",
            "dcat_ap_profile",
            "dcat_ap_content_negotiation_profile",
        ):
            object.__setattr__(self, name, _absolute_iri(name, getattr(self, name)))
        if not isinstance(self.automatic_progression, bool):
            raise TypeError("automatic_progression must be a bool")
        if not isinstance(self.dcat_ap_content_negotiation, bool):
            raise TypeError("dcat_ap_content_negotiation must be a bool")

    @property
    def connector_root_url(self) -> str:
        """Return the externally visible DSP connector root."""
        return f"{self.public_base_url}{self.dsp_mount}"

    @property
    def service_endpoint_url(self) -> str:
        """Return the externally visible versioned DSP endpoint."""
        return f"{self.connector_root_url}/{DSP_VERSION}"

    def resolve_access_url(self, access_url: str) -> str:
        """Resolve one validated publication URL against the public origin."""
        value = _publication_url(access_url)
        return f"{self.public_base_url}{value}" if value.startswith("/") else value


__all__ = [
    "DCAT_AP_3_0_1_PROFILE",
    "DSP_2025_1_SPECIFICATION",
    "DSP_VERSION",
    "EU_FILE_TYPE_CSV",
    "EU_FILE_TYPE_JSON",
    "HTTP_ENDPOINT_TYPE",
    "IANA_MEDIA_TYPE_CSV",
    "IANA_MEDIA_TYPE_JSON",
    "MATERIALS_COMMONS_DCAT_AP_CONTENT_NEGOTIATION",
    "MATERIALS_COMMONS_DCAT_AP_TIER0_PROFILE",
    "MATERIALS_COMMONS_DSP_TIER1_PROFILE",
    "SPDX_SHA256",
    "MCDSPProviderConfig",
]
