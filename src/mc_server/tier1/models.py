"""Immutable catalogue snapshot records projected from live publications."""

from dataclasses import dataclass

from httk.core import Dataset


@dataclass(frozen=True, slots=True)
class DataServiceProfile:
    """Describe the DSP access service embedded in every distribution.

    :param id: Stable data-service identifier.
    :param title: Human-readable service title.
    :param endpoint_url: Versioned HTTPS DSP endpoint.
    :param conforms_to: Standards the service claims conformance to.
    :param serves_dataset_ids: Catalogue dataset identifiers served by the service.
    """

    id: str
    title: str
    endpoint_url: str
    conforms_to: tuple[str, ...]
    serves_dataset_ids: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class DcatDataServiceProfile:
    """Describe a companion public API listed in the catalogue.

    :param id: Stable service identifier.
    :param title: Human-readable service title.
    :param endpoint_url: Public HTTPS API endpoint.
    :param conforms_to: Technical standards implemented by the service.
    :param serves_dataset_ids: Catalogue dataset identifiers served by the API.
    :param endpoint_description: Optional IRI describing the API interface.
    """

    id: str
    title: str
    endpoint_url: str
    conforms_to: tuple[str, ...]
    serves_dataset_ids: tuple[str, ...]
    endpoint_description: str | None


@dataclass(frozen=True, slots=True)
class DistributionProfile:
    """Describe the one pull distribution of a catalogue dataset.

    :param id: Stable distribution identifier.
    :param file_format: EU file-type IRI, also the DSP transfer ``format``.
    :param media_type: IANA media-type IRI.
    :param access_url: Absolute HTTPS URL from which the data are pulled.
    :param license: IRI of the published licence of the distribution.
    :param data_service: DSP access service embedded in the distribution.
    :param byte_size: Optional size of the file in bytes.
    :param sha256: Optional lowercase hexadecimal SHA-256 checksum.
    """

    id: str
    file_format: str
    media_type: str
    access_url: str
    license: str
    data_service: DataServiceProfile
    byte_size: int | None = None
    sha256: str | None = None


@dataclass(frozen=True, slots=True)
class DatasetProfile:
    """Group one dataset with its unconditional offer and its distribution.

    :param dataset: Protocol-neutral dataset metadata.
    :param offer_id: Identifier of the unconditional ODRL ``use`` offer; its
        target is the dataset identifier.
    :param distribution: Pull distribution advertised for this dataset.
    """

    dataset: Dataset
    offer_id: str
    distribution: DistributionProfile


@dataclass(frozen=True, slots=True)
class CatalogueProfile:
    """Describe one immutable snapshot of the multi-dataset catalogue.

    :param id: Stable catalogue identifier.
    :param title: Human-readable catalogue title.
    :param description: Human-readable catalogue description.
    :param participant_id: Provider participant identifier.
    :param data_service: DSP access service shared by every distribution.
    :param datasets: Dataset profiles in stable declaration order.
    :param dcat_data_services: Companion public APIs listed in the catalogue.
    """

    id: str
    title: str
    description: str
    participant_id: str
    data_service: DataServiceProfile
    datasets: tuple[DatasetProfile, ...]
    dcat_data_services: tuple[DcatDataServiceProfile, ...]


__all__ = [
    "CatalogueProfile",
    "DataServiceProfile",
    "DatasetProfile",
    "DcatDataServiceProfile",
    "DistributionProfile",
]
