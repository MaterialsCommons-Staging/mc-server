"""Executable Materials Commons Tier 1 catalogue policy.

This module is the prototype's authoritative implementation of the decisions
described under ``docs/``. It reuses the package's DSP-invariant serialization
(from :mod:`mc_server.dsp_tier1.catalog.serializers`) and defines only the Tier 1
narrowings itself, so proposed requirements can evolve here without changing the
built-in minimal policy in :mod:`mc_server.dsp_tier1.catalog.policy`.
"""

from collections.abc import Mapping

from httk.core.validation.iris import is_https_url
from httk.serve.http.accept import (
    best_quality_ignoring_parameterised,
    parse_accept,
    split_http_list,
)
from httk.serve.jsondata import JsonValue
from httk.store import EntryFamilyDeclaration, EntryRecordDeclaration

from mc_server.dcat_ap_get_tier1 import DCAT_AP_MEDIA_TYPE

from ..errors import DspProtocolError
from .config import (
    DCAT_AP_3_0_1_PROFILE,
    DSP_2025_1_SPECIFICATION,
    EU_FILE_TYPE_CSV,
    EU_FILE_TYPE_JSON,
    HTTP_ENDPOINT_TYPE,
    IANA_MEDIA_TYPE_CSV,
    IANA_MEDIA_TYPE_JSON,
    MATERIALS_COMMONS_DCAT_AP_CONTENT_NEGOTIATION,
    MATERIALS_COMMONS_DCAT_AP_TIER1_PROFILE,
    MATERIALS_COMMONS_DSP_TIER1_PROFILE,
    MCDSPDatasetPublication,
    MCDSPProviderConfig,
    MCDSPPublicationEntry,
    MCDSPPublicationRecord,
)
from .models import (
    CatalogueProfile,
    DataServiceProfile,
    DatasetProfile,
    DcatDataServiceProfile,
    DistributionProfile,
    OfferProfile,
)
from .policy import DspCatalogueRepresentation
from .serializers import (
    offer_policy,
    serialize_dcat_catalogue,
    serialize_distribution,
    serialize_dsp_catalogue,
    serialize_dsp_dataset_document,
)

MCDSP_PUBLICATION_DECLARATION = EntryFamilyDeclaration(
    name="mc-dsp-publications",
    family=MCDSPPublicationEntry,
    records=(
        EntryRecordDeclaration(
            name="mc-dsp-publication",
            record=MCDSPPublicationRecord,
        ),
    ),
)
"""Application-local store declaration for the prototype publication envelope."""


def _https_service_url(value: str) -> str:
    if not is_https_url(value):
        raise ValueError("catalogue service endpoint_url must be an absolute HTTPS URL")
    return value


def _serialize_distribution(distribution: DistributionProfile) -> dict[str, JsonValue]:
    """Serialize a distribution and apply the single Tier 1 narrowing.

    The distribution body is a DSP-invariant projection produced by
    :func:`serialize_distribution`. Tier 1 additionally stamps the SPDX checksum
    algorithm node with its ``spdx:ChecksumAlgorithm`` ``@type`` so the emitted
    graph validates against the pinned DCAT-AP SHACL shapes (see
    ``docs/materials-commons-dcat-ap-get-protocol-tier-1.md`` section 10.3).
    That ``@type`` is a Tier 1 DCAT-AP conformance choice, not part of DSP.
    """
    document = serialize_distribution(distribution)
    checksum = document.get("http://spdx.org/rdf/terms#checksum")
    if isinstance(checksum, dict):
        algorithm = checksum["http://spdx.org/rdf/terms#algorithm"]
        if not isinstance(algorithm, dict):
            raise TypeError("serialized checksum algorithm node must be a JSON object")
        algorithm["@type"] = "http://spdx.org/rdf/terms#ChecksumAlgorithm"
    return document


class MaterialsCommonsTier1CataloguePolicy:
    """Implement the proposed Materials Commons DSP and DCAT-AP Tier 1 requirements."""

    def build_profile(
        self,
        config: MCDSPProviderConfig,
        publications: tuple[MCDSPPublicationRecord, ...],
    ) -> CatalogueProfile:
        """Build and validate one Tier 1 catalogue snapshot."""
        if config.dsp_profile != MATERIALS_COMMONS_DSP_TIER1_PROFILE:
            raise ValueError("dsp_profile must identify Materials Commons DSP Tier 1")
        if config.dcat_ap_profile != MATERIALS_COMMONS_DCAT_AP_TIER1_PROFILE:
            raise ValueError("dcat_ap_profile must identify Materials Commons DCAT-AP GET Protocol Tier 1")
        if (
            config.dcat_ap_content_negotiation
            and config.dcat_ap_content_negotiation_profile != MATERIALS_COMMONS_DCAT_AP_CONTENT_NEGOTIATION
        ):
            raise ValueError("dcat_ap_content_negotiation_profile must identify the Tier 1 feature")

        declarations = tuple(item.dataset for item in publications if item.dataset is not None)
        services = tuple(item.service for item in publications if item.service is not None)
        if not declarations:
            raise ValueError("the Tier 1 publication source contains no dataset publications")
        first_publisher = (
            declarations[0].dataset.publisher_id,
            declarations[0].dataset.publisher_name,
        )
        if any(
            (publication.dataset.publisher_id, publication.dataset.publisher_name) != first_publisher
            for publication in declarations[1:]
        ):
            raise ValueError("all Tier 1 datasets must identify the same publisher")
        for attribute in ("id", "offer_id", "distribution_id"):
            values = [
                publication.dataset.id if attribute == "id" else getattr(publication, attribute)
                for publication in declarations
            ]
            if len(values) != len(set(values)):
                label = "dataset IDs" if attribute == "id" else attribute.replace("_", " ") + "s"
                raise ValueError(f"{label} must be unique within the Tier 1 catalogue")

        dataset_ids = tuple(publication.dataset.id for publication in declarations)
        service_conformance = [
            MATERIALS_COMMONS_DSP_TIER1_PROFILE,
            DSP_2025_1_SPECIFICATION,
        ]
        if config.dcat_ap_content_negotiation:
            service_conformance.extend((MATERIALS_COMMONS_DCAT_AP_CONTENT_NEGOTIATION, DCAT_AP_3_0_1_PROFILE))
        data_service = DataServiceProfile(
            config.service_id,
            config.service_title,
            config.service_endpoint_url,
            tuple(service_conformance),
            dataset_ids,
        )
        datasets: list[DatasetProfile] = []
        for publication in declarations:
            offer_id = publication.offer_id
            if offer_id is None:
                raise TypeError("dataset publication offer_id must be resolved before serialization")
            supported_media_types = {
                EU_FILE_TYPE_CSV: IANA_MEDIA_TYPE_CSV,
                EU_FILE_TYPE_JSON: IANA_MEDIA_TYPE_JSON,
            }
            expected_media_type = supported_media_types.get(publication.file_format)
            if expected_media_type is None:
                raise ValueError("this Tier 1 prototype supports only the pinned CSV and JSON file types")
            if publication.media_type != expected_media_type:
                raise ValueError("CSV and JSON file formats must use their matching IANA media-type IRI")
            access_url = config.resolve_access_url(publication.access_url)
            distribution = DistributionProfile(
                publication.distribution_id,
                publication.file_format,
                publication.file_format,
                publication.media_type,
                access_url,
                data_service,
                publication.byte_size,
                publication.sha256,
            )
            datasets.append(
                DatasetProfile(
                    publication.dataset,
                    OfferProfile(offer_id, publication.dataset.id),
                    distribution,
                    data_service,
                    {
                        "@type": "DataAddress",
                        "endpointType": HTTP_ENDPOINT_TYPE,
                        "endpoint": access_url,
                    },
                )
            )

        dataset_id_set = set(dataset_ids)
        service_ids = [service.id for service in services]
        if len(service_ids) != len(set(service_ids)):
            raise ValueError("catalogue service IDs must be unique")
        if config.service_id in service_ids:
            raise ValueError("a catalogue service must not reuse the DSP access-service ID")
        companion_services: list[DcatDataServiceProfile] = []
        qualifying_count = 0
        for service in services:
            endpoint_url = _https_service_url(service.endpoint_url)
            served_ids = dataset_ids if service.serves_dataset_ids is None else service.serves_dataset_ids
            unknown = sorted(set(served_ids).difference(dataset_id_set))
            if unknown:
                raise ValueError(f"catalogue service references unknown dataset IDs: {', '.join(unknown)}")
            if service.id == config.service_id:
                raise ValueError("catalogue and DSP access services must have distinct IDs")
            if (
                MATERIALS_COMMONS_DCAT_AP_TIER1_PROFILE in service.conforms_to
                and DCAT_AP_3_0_1_PROFILE in service.conforms_to
                and set(served_ids) == dataset_id_set
            ):
                qualifying_count += 1
            companion_services.append(
                DcatDataServiceProfile(
                    service.id,
                    service.title,
                    endpoint_url,
                    service.conforms_to,
                    served_ids,
                    service.endpoint_description,
                )
            )
        if qualifying_count > 1:
            raise ValueError("a Tier 1 catalogue may advertise at most one qualifying DCAT-AP companion service")
        if config.dcat_ap_content_negotiation and qualifying_count != 1:
            raise ValueError("Tier 1 content negotiation requires exactly one qualifying companion service")

        return CatalogueProfile(
            config.catalog_id,
            config.catalog_title,
            config.catalog_description,
            config.participant_id,
            MATERIALS_COMMONS_DCAT_AP_TIER1_PROFILE,
            tuple(datasets),
            tuple(companion_services),
        )

    def validate_catalogue_request(
        self,
        config: MCDSPProviderConfig,
        message: Mapping[str, object],
    ) -> None:
        """Require the complete unfiltered Tier 1 catalogue operation."""
        del config
        if message.get("filter") not in (None, [], ""):
            raise DspProtocolError(
                "catalog",
                400,
                "Tier 1 does not support catalogue filters",
                code="unsupported-filter",
            )

    def select_catalogue_representation(
        self,
        config: MCDSPProviderConfig,
        accept: str | None,
    ) -> DspCatalogueRepresentation:
        """Apply the optional Tier 1 exact JSON-LD negotiation rule."""
        vary = (("Vary", "Accept"),) if config.dcat_ap_content_negotiation else ()
        if accept is None or not accept.strip():
            return DspCatalogueRepresentation("application/json", headers=vary)
        split_ranges = split_http_list(accept, ",")
        raw_ranges = () if split_ranges is None else tuple(item for item in split_ranges if item.strip())
        ranges = parse_accept(accept)
        if len(raw_ranges) == 1 and len(ranges) == 1:
            explicit = ranges[0]
            if (
                explicit.major == "application"
                and explicit.minor == "ld+json"
                and explicit.quality == 1.0
                and dict(explicit.parameters) in ({}, {"profile": DCAT_AP_3_0_1_PROFILE})
            ):
                if config.dcat_ap_content_negotiation:
                    return DspCatalogueRepresentation(
                        DCAT_AP_MEDIA_TYPE,
                        alternate=True,
                        headers=(
                            ("Vary", "Accept"),
                            (
                                "Link",
                                f'<{MATERIALS_COMMONS_DCAT_AP_TIER1_PROFILE}>; rel="profile"',
                            ),
                        ),
                    )
                raise DspProtocolError(
                    "catalog",
                    406,
                    "the Tier 1 DCAT-AP representation is not available",
                    code="not-acceptable",
                )
        ordinary_quality = best_quality_ignoring_parameterised(ranges, "application", "json")
        if ordinary_quality is not None and ordinary_quality > 0:
            return DspCatalogueRepresentation("application/json", headers=vary)
        raise DspProtocolError(
            "catalog",
            406,
            "no acceptable Tier 1 representation is available",
            code="not-acceptable",
        )

    def serialize_catalogue(
        self,
        profile: CatalogueProfile,
        *,
        alternate: bool,
    ) -> dict[str, JsonValue]:
        """Serialize the common catalogue value under the requested context.

        The catalogue structure and its selected context are DSP-invariant and
        reused from :mod:`mc_server.dsp_tier1.catalog.serializers`; Tier 1 only re-applies
        its checksum-algorithm narrowing to each embedded distribution.
        """
        document = serialize_dcat_catalogue(profile) if alternate else serialize_dsp_catalogue(profile)
        datasets = document["dataset"]
        if not isinstance(datasets, list):
            raise TypeError("serialized catalogue dataset entry must be a JSON array")
        for entry, dataset_profile in zip(datasets, profile.datasets, strict=True):
            if not isinstance(entry, dict):
                raise TypeError("serialized catalogue dataset must be a JSON object")
            entry["distribution"] = [_serialize_distribution(dataset_profile.distribution)]
        return document

    def serialize_dataset(self, profile: DatasetProfile) -> dict[str, JsonValue]:
        """Serialize one DSP dataset root document with the Tier 1 distribution."""
        document = serialize_dsp_dataset_document(profile)
        document["distribution"] = [_serialize_distribution(profile.distribution)]
        return document

    def serialize_offer(self, offer: OfferProfile, *, include_target: bool) -> dict[str, JsonValue]:
        """Serialize the Tier 1 unconditional ODRL-use offer."""
        return offer_policy(offer, include_target=include_target)


__all__ = [
    "DCAT_AP_MEDIA_TYPE",
    "MATERIALS_COMMONS_DCAT_AP_CONTENT_NEGOTIATION",
    "MATERIALS_COMMONS_DCAT_AP_TIER1_PROFILE",
    "MATERIALS_COMMONS_DSP_TIER1_PROFILE",
    "MCDSP_PUBLICATION_DECLARATION",
    "MCDSPDatasetPublication",
    "MCDSPProviderConfig",
    "MCDSPPublicationEntry",
    "MCDSPPublicationRecord",
    "MaterialsCommonsTier1CataloguePolicy",
]
