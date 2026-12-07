"""Immutable catalogue profile records projected from live publications."""

from collections.abc import Mapping
from dataclasses import dataclass

from httk.core import Dataset
from httk.serve.jsondata import FrozenJsonValue


@dataclass(frozen=True, slots=True)
class OfferProfile:
    """Describe the one static, unconditional offer exposed by the provider.

    :param id: Stable offer identifier.
    :param target: Dataset identifier to which a message offer must refer.
    """

    id: str
    target: str


@dataclass(frozen=True, slots=True)
class DataServiceProfile:
    """Describe the single service through which the dataset is delivered.

    :param id: Stable data-service identifier.
    :param title: Human-readable service title.
    :param endpoint_url: HTTPS endpoint used for data delivery.
    """

    id: str
    title: str
    endpoint_url: str
    conforms_to: tuple[str, ...]
    serves_dataset_ids: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class DcatDataServiceProfile:
    """Describe a public API included only in the owned DCAT projection.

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
    """Describe the one pull distribution for the provider dataset.

    :param id: Stable distribution identifier.
    :param format: DSP transfer format advertised for the distribution.
    :param access_url: HTTPS URL from which data are pulled.
    :param data_service: Embedded service description for DSP catalogue output.
    """

    id: str
    format: str
    file_format: str
    media_type: str
    access_url: str
    data_service: DataServiceProfile
    byte_size: int | None = None
    sha256: str | None = None


@dataclass(frozen=True, slots=True)
class DatasetProfile:
    """Group one dataset with its DSP offer, distribution, and data address.

    :param dataset: Protocol-neutral dataset metadata.
    :param offer: Unconditional ODRL use offer for this dataset.
    :param distribution: Pull distribution advertised for this dataset.
    :param data_service: Service embedded in the distribution.
    :param data_address: Immutable pull address returned for authorized transfers.
    """

    dataset: Dataset
    offer: OfferProfile
    distribution: DistributionProfile
    data_service: DataServiceProfile
    data_address: Mapping[str, FrozenJsonValue]


@dataclass(frozen=True, slots=True)
class CatalogueProfile:
    """Describe the immutable multi-dataset catalogue served by this provider.

    :param id: Stable catalogue identifier.
    :param title: Human-readable catalogue title.
    :param description: Human-readable catalogue description.
    :param participant_id: Provider participant identifier.
    :param dcat_ap_profile: Configured minimal DCAT-AP profile IRI.
    :param datasets: Dataset publication profiles in stable declaration order.
    :param dcat_data_services: Additional public APIs for the DCAT projection.
    """

    id: str
    title: str
    description: str
    participant_id: str
    dcat_ap_profile: str
    datasets: tuple[DatasetProfile, ...]
    dcat_data_services: tuple[DcatDataServiceProfile, ...]


__all__ = [
    "CatalogueProfile",
    "DataServiceProfile",
    "DatasetProfile",
    "DcatDataServiceProfile",
    "DistributionProfile",
    "OfferProfile",
]
