"""Validated Tier 1 catalogue configuration and DSP catalogue constants."""

import re
from dataclasses import dataclass
from urllib.parse import urlsplit

from mc_server.publications import _absolute_iri, _publication_url, https_url, nonempty

DSP_VERSION = "2025-1"
"""Implemented Data Space Protocol version."""

DSP_SPECIFICATION_IRI = "https://eclipse-dataspace-protocol-base.github.io/DataspaceProtocol/2025-1-err2/"
"""DSP specification IRI in the ``dct:conformsTo`` of a DSP connector ``DataService``."""

# Provisional prototype identifiers: RFC 4151 tag URIs, pending the DSP/DCAT-AP
# working-group decision; see the mc-dsp-tiers specs (materials-commons-dsp-tier1.md).
MATERIALS_COMMONS_DSP_TIER1_PROFILE = "tag:materialscommons.eu,2026:dsp/prototype-tier-1"
MATERIALS_COMMONS_DCAT_AP_CONTENT_NEGOTIATION = f"{MATERIALS_COMMONS_DSP_TIER1_PROFILE}#dcat-ap-content-negotiation"

SPDX_SHA256 = "https://spdx.org/rdf/terms#checksumAlgorithm_sha256"

_VISIBLE_ASCII = re.compile(r"[\x21-\x7e]+")
"""Visible ASCII, ``!`` through ``~``: what an operator setting that reaches a response header may hold."""


def _visible_ascii(text: str) -> bool:
    return text.isascii() and _VISIBLE_ASCII.fullmatch(text) is not None


def _https_origin(field_name: str, value: object) -> str:
    text = https_url(field_name, value, reject_query=True)
    if urlsplit(text).path not in {"", "/"} or not _visible_ascii(text):
        raise ValueError(f"{field_name} must be an absolute HTTPS origin of visible ASCII characters")
    return text.rstrip("/")


def _mount_path(value: object) -> str:
    text = nonempty("dsp_mount", value)
    if (
        not _visible_ascii(text)
        or not text.startswith("/")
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
class Tier1Config:
    """Configure the DSP catalogue service and catalogue metadata.

    :param public_base_url: Public HTTPS origin of the deployment, in visible
        ASCII (an IDN host in its ``xn--`` form), since it reaches the ``Link``
        response header.
    :param service_id: Identifier of the DSP catalogue access service.
    :param service_title: Human-readable access-service title.
    :param participant_id: Provider participant identifier.
    :param catalog_id: Catalogue identifier.
    :param catalog_title: Human-readable catalogue title.
    :param catalog_description: Human-readable catalogue description.
    :param dsp_mount: Root-relative path at which the DSP root is mounted, in
        visible ASCII, since it reaches the ``Link`` response header.
    :param dcat_ap_content_negotiation: Whether the catalogue request offers the
        DCAT-AP representation through ``Accept`` profile selection.
    :param page_size: Maximum number of datasets on one catalogue page.
    """

    public_base_url: str
    service_id: str
    service_title: str
    participant_id: str
    catalog_id: str
    catalog_title: str
    catalog_description: str
    dsp_mount: str = "/dsp"
    dcat_ap_content_negotiation: bool = False
    page_size: int = 100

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
        if not isinstance(self.dcat_ap_content_negotiation, bool):
            raise TypeError("dcat_ap_content_negotiation must be a bool")
        if not isinstance(self.page_size, int) or isinstance(self.page_size, bool):
            raise TypeError("page_size must be an int")
        if self.page_size < 1:
            raise ValueError("page_size must be at least 1")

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
    "DSP_SPECIFICATION_IRI",
    "DSP_VERSION",
    "MATERIALS_COMMONS_DCAT_AP_CONTENT_NEGOTIATION",
    "MATERIALS_COMMONS_DSP_TIER1_PROFILE",
    "SPDX_SHA256",
    "Tier1Config",
]
