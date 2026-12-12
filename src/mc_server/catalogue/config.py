"""The validated configuration of one catalogue, read from the store."""

import re
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Self
from urllib.parse import urlsplit

from mc_server.dsp import DSP_SPECIFICATION_IRI, DSP_VERSION
from mc_server.publications import (
    DCAT_AP_3_0_1_PROFILE,
    MATERIALS_COMMONS_DCAT_AP_CONTENT_NEGOTIATION,
    MATERIALS_COMMONS_DCAT_AP_TIER0_PROFILE,
    MATERIALS_COMMONS_DSP_TIER1_PROFILE,
    MCDSPPublicationRecord,
    _absolute_iri,
    _publication_url,
    https_url,
    nonempty,
)

SPDX_SHA256 = "https://spdx.org/rdf/terms#checksumAlgorithm_sha256"
"""SPDX checksum-algorithm IRI of SHA-256."""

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
class CatalogueConfig:
    """Describe one served DSP catalogue and its own access service.

    Read from the store with
    [``from_publications``][mc_server.catalogue.config.CatalogueConfig.from_publications]:
    a catalogue publication and the service publication it is served through.
    The access service's ``conforms_to`` states what the catalogue is: one
    claiming the Tier 1 profile admits only the directly downloadable datasets
    and makes no DSP conformance claim (Tier 1 Section 8.6), one claiming the
    DSP specification admits every dataset and belongs to a provider that
    meets DSP in full. Claiming DCAT-AP content negotiation (with DCAT-AP
    3.0.1) offers the DCAT-AP representation by ``Accept`` profile.

    :param public_base_url: Public HTTPS origin of the deployment, in visible
        ASCII (an IDN host in its ``xn--`` form), since it reaches the ``Link``
        response header.
    :param service_id: Identifier of the DSP catalogue access service.
    :param service_title: Human-readable access-service title.
    :param service_conforms_to: What the access service conforms to, in order.
    :param participant_id: Provider participant identifier.
    :param catalog_id: Catalogue identifier.
    :param catalog_title: Human-readable catalogue title.
    :param catalog_description: Human-readable catalogue description.
    :param dsp_mount: Root-relative path at which the DSP root is mounted, in
        visible ASCII, since it reaches the ``Link`` response header.
    :param page_size: Maximum number of datasets on one catalogue page.
    :raises ValueError: If a value is malformed, or the access service claims
        both or neither of the Tier 1 profile and the DSP specification, the
        Tier 0 profile, or DCAT-AP content negotiation without DCAT-AP 3.0.1.
    :raises TypeError: If ``page_size`` is not an ``int``.
    """

    public_base_url: str
    service_id: str
    service_title: str
    service_conforms_to: tuple[str, ...]
    participant_id: str
    catalog_id: str
    catalog_title: str
    catalog_description: str
    dsp_mount: str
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
        conforms_to = tuple(self.service_conforms_to)
        object.__setattr__(self, "service_conforms_to", conforms_to)
        if (MATERIALS_COMMONS_DSP_TIER1_PROFILE in conforms_to) == (DSP_SPECIFICATION_IRI in conforms_to):
            raise ValueError("a catalogue's access service claims exactly one of the Tier 1 profile and DSP")
        if MATERIALS_COMMONS_DCAT_AP_TIER0_PROFILE in conforms_to:
            raise ValueError(
                "a catalogue's access service makes no Tier 0 claim; a Tier 0 companion is its own service"
            )
        if MATERIALS_COMMONS_DCAT_AP_CONTENT_NEGOTIATION in conforms_to and DCAT_AP_3_0_1_PROFILE not in conforms_to:
            raise ValueError("DCAT-AP content negotiation needs DCAT-AP 3.0.1 in the access service's conforms_to")
        if not isinstance(self.page_size, int) or isinstance(self.page_size, bool):
            raise TypeError("page_size must be an int")
        if self.page_size < 1:
            raise ValueError("page_size must be at least 1")

    @classmethod
    def from_publications(
        cls, publications: Iterable[MCDSPPublicationRecord], *, conforming_to: str, page_size: int = 100
    ) -> Self:
        """Read the one catalogue whose access service claims ``conforming_to``.

        The access service's ``endpoint_url`` is the versioned DSP endpoint,
        ``<public origin><dsp_mount>/2025-1``, which gives the origin and the
        mount. Its ``serves_dataset_ids`` and ``endpoint_description`` stay
        unset: the catalogue lists what it serves itself.

        :param publications: The publications of the store.
        :param conforming_to: [``MATERIALS_COMMONS_DSP_TIER1_PROFILE``][mc_server.publications.MATERIALS_COMMONS_DSP_TIER1_PROFILE]
            for the Tier 1 catalogue, [``DSP_SPECIFICATION_IRI``][mc_server.dsp.DSP_SPECIFICATION_IRI]
            for a Tier 2 provider's.
        :param page_size: Maximum number of datasets on one catalogue page.
        :return: The catalogue's configuration.
        :raises ValueError: If not exactly one catalogue's access service claims
            ``conforming_to``, two service publications share an identifier, a
            catalogue names no published service, or the access service is
            malformed.
        """
        records = tuple(publications)
        services = {item.service.id: item.service for item in records if item.service is not None}
        if len(services) != sum(item.service is not None for item in records):
            raise ValueError("catalogue service IDs must be unique")
        matching = []
        for item in records:
            catalogue = item.catalogue
            if catalogue is None:
                continue
            service = services.get(catalogue.access_service_id)
            if service is None:
                raise ValueError("a catalogue's access_service_id must name a service publication")
            if conforming_to in service.conforms_to:
                matching.append((catalogue, service))
        if len(matching) != 1:
            raise ValueError("the store must hold exactly one catalogue whose access service claims the profile")
        [(catalogue, service)] = matching
        if service.serves_dataset_ids is not None or service.endpoint_description is not None:
            raise ValueError("a catalogue's access service sets no serves_dataset_ids or endpoint_description")
        endpoint = urlsplit(service.endpoint_url)
        suffix = f"/{DSP_VERSION}"
        if endpoint.query or endpoint.fragment or not endpoint.path.endswith(suffix):
            raise ValueError("a catalogue's access service endpoint_url must be <origin><mount>/" + DSP_VERSION)
        return cls(
            public_base_url=f"{endpoint.scheme}://{endpoint.netloc}",
            service_id=service.id,
            service_title=service.title,
            service_conforms_to=service.conforms_to,
            participant_id=catalogue.participant_id,
            catalog_id=catalogue.id,
            catalog_title=catalogue.title,
            catalog_description=catalogue.description,
            dsp_mount=endpoint.path[: -len(suffix)],
            page_size=page_size,
        )

    @property
    def tier1(self) -> bool:
        """Whether this is a Tier 1 catalogue, of the directly downloadable datasets only."""
        return MATERIALS_COMMONS_DSP_TIER1_PROFILE in self.service_conforms_to

    @property
    def dcat_ap_content_negotiation(self) -> bool:
        """Whether the catalogue request offers the DCAT-AP representation through ``Accept`` profile selection."""
        return MATERIALS_COMMONS_DCAT_AP_CONTENT_NEGOTIATION in self.service_conforms_to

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


__all__ = ["SPDX_SHA256", "CatalogueConfig"]
