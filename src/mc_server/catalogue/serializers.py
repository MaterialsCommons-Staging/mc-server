"""JSON projections for the DSP/DCAT catalogue documents."""

from copy import deepcopy
from typing import Final

from httk.serve.jsondata import JsonValue

from mc_server.dsp import DSP_VERSION
from mc_server.dsp.messages import dsp_context
from mc_server.publications import DCAT_AP_3_0_1_PROFILE, MATERIALS_COMMONS_DCAT_AP_TIER0_PROFILE

from .config import SPDX_SHA256
from .models import (
    CatalogueProfile,
    DataServiceProfile,
    DatasetProfile,
    DcatDataServiceProfile,
    DistributionProfile,
)

_DCAT_CONTEXT: Final[dict[str, JsonValue]] = {
    "@version": 1.1,
    "@protected": True,
    "dcat": "http://www.w3.org/ns/dcat#",
    "dct": "http://purl.org/dc/terms/",
    "foaf": "http://xmlns.com/foaf/0.1/",
    "odrl": "http://www.w3.org/ns/odrl/2/",
    "spdx": "http://spdx.org/rdf/terms#",
    "xsd": "http://www.w3.org/2001/XMLSchema#",
    "dspace": "https://w3id.org/dspace/2025/1/",
    "Catalog": "dcat:Catalog",
    "Dataset": "dcat:Dataset",
    "Distribution": "dcat:Distribution",
    "DataService": "dcat:DataService",
    "Agent": "foaf:Agent",
    "Offer": "odrl:Offer",
    "participantId": {"@id": "dspace:participantId", "@type": "@id"},
    "dataset": {"@id": "dcat:dataset", "@container": "@set"},
    "distribution": {"@id": "dcat:distribution", "@container": "@set"},
    "service": {"@id": "dcat:service", "@container": "@set"},
    "hasPolicy": {"@id": "odrl:hasPolicy", "@container": "@set"},
    "accessService": {"@id": "dcat:accessService", "@type": "@id"},
    "endpointURL": {"@id": "dcat:endpointURL", "@type": "@id"},
    "endpointDescription": {"@id": "dcat:endpointDescription", "@type": "@id"},
    "servesDataset": {
        "@id": "dcat:servesDataset",
        "@type": "@id",
        "@container": "@set",
    },
    "conformsTo": {"@id": "dct:conformsTo", "@type": "@id", "@container": "@set"},
    "format": {"@id": "dct:format", "@type": "@id"},
    "permission": {"@id": "odrl:permission", "@container": "@set"},
    "action": {"@id": "odrl:action", "@type": "@vocab"},
    "use": "odrl:use",
}


def dcat_context() -> dict[str, JsonValue]:
    """Return a fresh owned DCAT-AP JSON-LD context that replaces the DSP context.

    :return: Context coercing every ``endpointURL`` to an RDF IRI.
    """
    return deepcopy(_DCAT_CONTEXT)


def offer_policy(profile: DatasetProfile) -> dict[str, JsonValue]:
    """Serialize a dataset's unconditional ODRL ``use`` offer as catalogued.

    The catalogue form carries no ``target``: the enclosing dataset is the target.

    :param profile: Dataset whose offer is serialized.
    :return: Fresh JSON policy object.
    """
    return {
        "@id": profile.offer_id,
        "@type": "Offer",
        "permission": [{"action": "use"}],
    }


def serialize_data_service(service: DataServiceProfile) -> dict[str, JsonValue]:
    """Serialize a DSP data service embedded in a distribution.

    :param service: Data-service profile to serialize.
    :return: Fresh DSP data-service object.
    """
    document: dict[str, JsonValue] = {
        "@id": service.id,
        "@type": "DataService",
        "dct:title": service.title,
        "endpointURL": service.endpoint_url,
    }
    if service.conforms_to:
        document["dct:conformsTo"] = [{"@id": standard, "@type": "dct:Standard"} for standard in service.conforms_to]
    document["dcat:servesDataset"] = [{"@id": dataset_id} for dataset_id in service.serves_dataset_ids]
    return document


def serialize_distribution(distribution: DistributionProfile) -> dict[str, JsonValue]:
    """Serialize the DSP distribution with its embedded service and access URL.

    A service listed in the catalogue's ``service`` array is embedded with the
    same serializer, so both copies are identical.

    The SPDX checksum algorithm node carries its ``spdx:ChecksumAlgorithm``
    ``@type`` so the graph validates against the pinned DCAT-AP SHACL shapes;
    that is a DCAT-AP conformance choice, not part of DSP.

    :param distribution: Distribution profile to serialize.
    :return: Fresh DSP distribution object.
    """
    document: dict[str, JsonValue] = {
        "@id": distribution.id,
        "@type": "Distribution",
        "format": distribution.file_format,
        "dct:format": {
            "@id": distribution.file_format,
            "@type": "dct:MediaTypeOrExtent",
        },
        "dcat:accessURL": {"@id": distribution.access_url},
    }
    if distribution.download_url is not None:
        document["dcat:downloadURL"] = {"@id": distribution.download_url}
    document["dcat:mediaType"] = {"@id": distribution.media_type, "@type": "dct:MediaType"}
    document["dct:license"] = {"@id": distribution.license, "@type": "dct:LicenseDocument"}
    service = distribution.data_service
    document["accessService"] = (
        serialize_data_service(service)
        if isinstance(service, DataServiceProfile)
        else _serialize_companion_service(service)
    )
    if distribution.byte_size is not None:
        document["dcat:byteSize"] = {
            "@value": str(distribution.byte_size),
            "@type": "http://www.w3.org/2001/XMLSchema#nonNegativeInteger",
        }
    if distribution.sha256 is not None:
        document["http://spdx.org/rdf/terms#checksum"] = {
            "@type": "http://spdx.org/rdf/terms#Checksum",
            "http://spdx.org/rdf/terms#algorithm": {
                "@id": SPDX_SHA256,
                "@type": "http://spdx.org/rdf/terms#ChecksumAlgorithm",
            },
            "http://spdx.org/rdf/terms#checksumValue": {
                "@value": distribution.sha256,
                "@type": "http://www.w3.org/2001/XMLSchema#hexBinary",
            },
        }
    return document


def serialize_dsp_dataset(profile: DatasetProfile) -> dict[str, JsonValue]:
    """Serialize one dataset in its DSP catalogue projection.

    :param profile: Dataset profile.
    :return: Fresh DSP dataset object.
    """
    dataset = profile.dataset
    return {
        "@id": dataset.id,
        "@type": "Dataset",
        "dct:title": dataset.title,
        "dct:description": dataset.description,
        "dct:publisher": {
            "@id": dataset.publisher_id,
            "@type": "http://xmlns.com/foaf/0.1/Agent",
            "http://xmlns.com/foaf/0.1/name": dataset.publisher_name,
        },
        "hasPolicy": [offer_policy(profile)],
        "distribution": [serialize_distribution(profile.distribution)],
    }


def serialize_catalogue(profile: CatalogueProfile) -> dict[str, JsonValue]:
    """Serialize the complete catalogue under the official DSP context.

    The DCAT-AP representation carries the same value with only the top-level
    context replaced by [``dcat_context``][mc_server.catalogue.serializers.dcat_context].

    :param profile: Catalogue snapshot.
    :return: Fresh complete DSP catalogue document.
    """
    first = profile.datasets[0].dataset
    services: list[JsonValue] = [serialize_data_service(profile.data_service)]
    services.extend(_serialize_companion_service(service) for service in profile.dcat_data_services)
    return {
        "@context": dsp_context(),
        "@id": profile.id,
        "@type": "Catalog",
        "participantId": profile.participant_id,
        "dct:title": profile.title,
        "dct:description": profile.description,
        "dct:conformsTo": [
            {"@id": standard, "@type": "dct:Standard"}
            for standard in (
                (DCAT_AP_3_0_1_PROFILE,)
                if profile.beyond_tier1
                else (MATERIALS_COMMONS_DCAT_AP_TIER0_PROFILE, DCAT_AP_3_0_1_PROFILE)
            )
        ],
        "dct:publisher": {
            "@id": first.publisher_id,
            "@type": "http://xmlns.com/foaf/0.1/Agent",
            "http://xmlns.com/foaf/0.1/name": first.publisher_name,
        },
        "dataset": [serialize_dsp_dataset(dataset) for dataset in profile.datasets],
        "service": services,
    }


def serialize_dsp_dataset_document(profile: DatasetProfile) -> dict[str, JsonValue]:
    """Serialize one dataset as a DSP root response document.

    :param profile: Dataset profile.
    :return: Fresh DSP dataset document.
    """
    document = serialize_dsp_dataset(profile)
    document["@context"] = dsp_context()
    return document


def _serialize_companion_service(service: DcatDataServiceProfile) -> dict[str, JsonValue]:
    """Serialize one companion public API listed in the catalogue."""
    document: dict[str, JsonValue] = {
        "@id": service.id,
        "@type": "DataService",
        "dct:title": service.title,
        "endpointURL": service.endpoint_url,
        "dcat:servesDataset": [{"@id": dataset_id} for dataset_id in service.serves_dataset_ids],
        "dct:conformsTo": [{"@id": standard, "@type": "dct:Standard"} for standard in service.conforms_to],
    }
    if service.endpoint_description is not None:
        document["endpointDescription"] = {"@id": service.endpoint_description}
    return document


def version_document(service_id: str) -> dict[str, JsonValue]:
    """Serialize the DSP HTTPS version-discovery response.

    :param service_id: Configured service identifier.
    :return: Fresh protocol version document.
    """
    return {
        "protocolVersions": [
            {
                "version": DSP_VERSION,
                "path": "/2025-1",
                "binding": "HTTPS",
                "serviceId": service_id,
            }
        ]
    }


__all__ = [
    "dcat_context",
    "offer_policy",
    "serialize_catalogue",
    "serialize_data_service",
    "serialize_distribution",
    "serialize_dsp_dataset",
    "serialize_dsp_dataset_document",
    "version_document",
]
