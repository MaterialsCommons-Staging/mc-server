"""Shared durable publication model for the Materials Commons tier implementations."""

from collections.abc import Mapping
from dataclasses import MISSING, dataclass, fields
from typing import Any, ClassVar, Protocol, Self
from urllib.parse import urlsplit

from httk.core import (
    Dataset,
    DatasetDistribution,
    DatasetRecord,
    Service,
    ServiceRecord,
    StorageInfo,
)
from httk.core.validation.iris import (
    has_valid_percent_escapes,
    is_absolute_iri,
    is_https_url,
)
from httk.store import Backend, EntryFamilyDeclaration, EntryRecordDeclaration, SqlStore


def nonempty(field_name: str, value: object) -> str:
    """Return ``value`` if it is a non-blank string.

    :param field_name: Field name used in the error message.
    :param value: Value to check.
    :return: The unchanged string.
    :raises ValueError: If ``value`` is not a non-blank string.
    """
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{field_name} must be a non-empty string")
    return value


def https_url(field_name: str, value: object, *, reject_query: bool = False) -> str:
    """Return ``value`` if it is an absolute HTTPS URL.

    :param field_name: Field name used in the error message.
    :param value: Value to check.
    :param reject_query: Whether a query component is rejected.
    :return: The unchanged URL.
    :raises ValueError: If ``value`` is not an absolute HTTPS URL.
    """
    text = nonempty(field_name, value)
    if not is_https_url(text, allow_query=not reject_query):
        raise ValueError(f"{field_name} must be an absolute HTTPS URL")
    return text


EU_FILE_TYPE_CSV = "http://publications.europa.eu/resource/authority/file-type/CSV"
EU_FILE_TYPE_JSON = "http://publications.europa.eu/resource/authority/file-type/JSON"
IANA_MEDIA_TYPE_CSV = "https://www.iana.org/assignments/media-types/text/csv"
IANA_MEDIA_TYPE_JSON = "https://www.iana.org/assignments/media-types/application/json"


def _absolute_iri(field_name: str, value: object) -> str:
    text = nonempty(field_name, value)
    if not is_absolute_iri(text):
        raise ValueError(f"{field_name} must be an absolute IRI")
    return text


def _publication_url(value: object) -> str:
    text = nonempty("access_url", value)
    if text.startswith("/"):
        parsed = urlsplit(text)
        if (
            parsed.scheme
            or parsed.netloc
            or parsed.fragment
            or text.startswith("//")
            or not has_valid_percent_escapes(text)
        ):
            raise ValueError("access_url must be root-relative or an absolute HTTPS URL")
        return text
    return https_url("access_url", text)


@dataclass(frozen=True, init=False)
class MCDSPDatasetPublication:
    """Attach the one DSP-specific offer identifier to a neutral dataset.

    The dataset owns its distribution metadata.  The minimal DSP profile
    accepts exactly one distribution, downloadable unless ``access_service_id``
    is set, and infers its CSV or JSON
    format/media-type IRIs only when either is absent.  Other representations
    must provide both IRIs in the neutral distribution.  No file is opened,
    measured, or hashed by this envelope.

    :param dataset: Neutral dataset (or record) to publish.
    :param offer_id: Optional absolute IRI of the offer; defaults to ``<dataset id>#offer``.
    :param license: IRI of the distribution's licence; required for Tier 1 catalogue
        publication, where it is serialized as the distribution's ``dct:license``.
    :param access_service_id: Optional absolute IRI of a DSP connector ``DataService``
        through which the distribution is obtained by contract negotiation and
        transfer: either the catalogue's own access service, or another
        connector published as a service record in the same source. Such a
        distribution has no direct download: ``access_url`` is serialized only as
        ``dcat:accessURL``, never as ``dcat:downloadURL``, which places the
        dataset beyond Tier 1. For another connector it is typically that
        connector's endpoint; for the own one it is the URL the own data plane
        serves to a started transfer's credential.
    """

    __httk_storage__: ClassVar[StorageInfo] = StorageInfo(
        storage_name="mc_dsp_dataset_publication",
        identity_name="mc_dsp_dataset_publication",
    )

    dataset: DatasetRecord
    offer_id: str | None = None
    license: str | None = None
    access_service_id: str | None = None

    def __init__(
        self,
        dataset: Dataset | DatasetRecord,
        offer_id: str | None = None,
        *,
        license: str | None = None,
        access_service_id: str | None = None,
    ) -> None:
        object.__setattr__(self, "dataset", DatasetRecord.from_obj(dataset))
        object.__setattr__(self, "offer_id", offer_id)
        object.__setattr__(self, "license", license)
        object.__setattr__(self, "access_service_id", access_service_id)
        self.__post_init__()

    def __post_init__(self) -> None:
        object.__setattr__(self, "dataset", DatasetRecord.from_obj(self.dataset))
        if len(self.dataset.distributions) != 1:
            raise ValueError("DSP minimal publications must contain exactly one dataset distribution")
        distribution = self.dataset.distributions[0]
        if distribution.access_url is None:
            raise ValueError("DSP minimal dataset distributions require an access_url")
        _publication_url(distribution.access_url)
        suffix = urlsplit(distribution.access_url).path.lower()
        inferred = (
            (EU_FILE_TYPE_CSV, IANA_MEDIA_TYPE_CSV)
            if suffix.endswith(".csv")
            else (EU_FILE_TYPE_JSON, IANA_MEDIA_TYPE_JSON)
            if suffix.endswith(".json")
            else None
        )
        if inferred is None and (distribution.format_iri is None or distribution.media_type_iri is None):
            raise ValueError("non-CSV/JSON distributions require explicit format_iri and media_type_iri")
        object.__setattr__(
            self,
            "offer_id",
            _absolute_iri("offer_id", self.offer_id or f"{self.dataset.id}#offer"),
        )
        if self.license is not None:
            object.__setattr__(self, "license", _absolute_iri("license", self.license))
        if self.access_service_id is not None:
            object.__setattr__(self, "access_service_id", _absolute_iri("access_service_id", self.access_service_id))

    @property
    def distribution(self) -> DatasetDistribution:
        """Return the sole neutral distribution accepted by this profile."""

        return self.dataset.distributions[0]

    @property
    def distribution_id(self) -> str:
        """Return the declared distribution IRI or the profile default."""

        return self.distribution.id or f"{self.dataset.id}#distribution"

    @property
    def file_format(self) -> str:
        """Return the explicit or CSV/JSON-inferred EU file-type IRI."""

        if self.distribution.format_iri is not None:
            return self.distribution.format_iri
        return EU_FILE_TYPE_CSV if urlsplit(self.access_url).path.lower().endswith(".csv") else EU_FILE_TYPE_JSON

    @property
    def media_type(self) -> str:
        """Return the explicit or CSV/JSON-inferred IANA media-type IRI."""

        if self.distribution.media_type_iri is not None:
            return self.distribution.media_type_iri
        return IANA_MEDIA_TYPE_CSV if urlsplit(self.access_url).path.lower().endswith(".csv") else IANA_MEDIA_TYPE_JSON

    @property
    def access_url(self) -> str:
        """Return the sole distribution's validated HTTPS access URL."""

        assert self.distribution.access_url is not None
        return self.distribution.access_url

    @property
    def byte_size(self) -> int | None:
        """Return publisher-supplied size metadata from the distribution."""

        return self.distribution.byte_size

    @property
    def sha256(self) -> str | None:
        """Return publisher-supplied checksum metadata from the distribution."""

        return self.distribution.sha256

    @classmethod
    def create(cls, obj: Self | Mapping[str, Any]) -> Self:
        if isinstance(obj, cls):
            return obj
        if not isinstance(obj, Mapping):
            raise TypeError(f"expected {cls.__name__} or a mapping")
        if any(not isinstance(name, str) for name in obj):
            raise ValueError("publication mapping keys must be strings")
        names = {field.name for field in fields(cls)}
        required = {
            field.name for field in fields(cls) if field.default is MISSING and field.default_factory is MISSING
        }
        missing = required.difference(obj)
        unknown = set(obj).difference(names)
        if missing or unknown:
            details = []
            if missing:
                details.append(f"missing fields: {', '.join(sorted(missing))}")
            if unknown:
                details.append(f"unknown fields: {', '.join(sorted(unknown))}")
            raise ValueError("; ".join(details))
        return cls(**{name: obj[name] for name in names if name in obj})


@dataclass(frozen=True)
class MCDSPCataloguePublication:
    """Publish a catalogue served by this deployment: its identity and the service it is served through.

    The access service is a service publication in the same store whose
    ``endpoint_url`` is the catalogue's versioned DSP endpoint, such as
    ``https://data.example.org/mc-tier1/2025-1``, and whose ``conforms_to``
    states what the catalogue is: the Tier 1 profile for a Tier 1 catalogue of
    the directly downloadable datasets, the DSP specification IRI for a Tier 2
    provider's catalogue of every dataset (see [``mc_server.profiles``][mc_server.profiles]).
    The datasets are not named here: each catalogue admits the datasets of
    the store that its tier admits.

    :param id: Absolute IRI of the catalogue.
    :param title: Human-readable catalogue title.
    :param description: Human-readable catalogue description.
    :param participant_id: Absolute IRI of the providing participant.
    :param access_service_id: Absolute IRI of the service publication through
        which the catalogue is served.
    :raises ValueError: If a field is blank or an identifier is not an absolute IRI.
    """

    __httk_storage__: ClassVar[StorageInfo] = StorageInfo(
        storage_name="mc_dsp_catalogue_publication",
        identity_name="mc_dsp_catalogue_publication",
    )

    id: str
    title: str
    description: str
    participant_id: str
    access_service_id: str

    def __post_init__(self) -> None:
        for name in ("id", "participant_id", "access_service_id"):
            _absolute_iri(name, getattr(self, name))
        for name in ("title", "description"):
            nonempty(name, getattr(self, name))

    @classmethod
    def create(cls, obj: Self | Mapping[str, Any]) -> Self:
        if isinstance(obj, cls):
            return obj
        if not isinstance(obj, Mapping):
            raise TypeError(f"expected {cls.__name__} or a mapping")
        names = {field.name for field in fields(cls)}
        if set(obj) != names:
            raise ValueError("a catalogue publication mapping needs exactly its fields")
        return cls(**{name: obj[name] for name in names})


@dataclass(frozen=True, init=False)
class MCDSPPublicationRecord:
    """Store exactly one dataset, service or catalogue publication."""

    __httk_storage__: ClassVar[StorageInfo] = StorageInfo(
        storage_name="mc_dsp_publication_envelope",
        identity_name="mc_dsp_publication_envelope",
    )

    dataset: MCDSPDatasetPublication | None = None
    service: ServiceRecord | None = None
    catalogue: MCDSPCataloguePublication | None = None

    def __init__(
        self,
        dataset: MCDSPDatasetPublication | None = None,
        service: Service | ServiceRecord | None = None,
        catalogue: MCDSPCataloguePublication | None = None,
    ) -> None:
        object.__setattr__(self, "dataset", dataset)
        object.__setattr__(self, "service", service)
        object.__setattr__(self, "catalogue", catalogue)
        self.__post_init__()

    def __post_init__(self) -> None:
        if [self.dataset, self.service, self.catalogue].count(None) != 2:
            raise ValueError("MCDSPPublicationRecord must contain exactly one of dataset, service or catalogue")
        if self.dataset is not None:
            object.__setattr__(self, "dataset", MCDSPDatasetPublication.create(self.dataset))
        if self.service is not None:
            object.__setattr__(self, "service", ServiceRecord.from_obj(self.service))
        if self.catalogue is not None:
            object.__setattr__(self, "catalogue", MCDSPCataloguePublication.create(self.catalogue))

    @classmethod
    def create(cls, obj: Self | Mapping[str, Any]) -> Self:
        if isinstance(obj, cls):
            return obj
        if not isinstance(obj, Mapping):
            raise TypeError(f"expected {cls.__name__} or a mapping")
        if any(not isinstance(name, str) for name in obj):
            raise ValueError("publication envelope mapping keys must be strings")
        names = {field.name for field in fields(cls)}
        unknown = set(obj).difference(names)
        if unknown:
            raise ValueError(f"unknown fields: {', '.join(sorted(unknown))}")
        return cls(**{name: obj[name] for name in names if name in obj})


class MCDSPPublicationEntry:
    """Non-OPTIMADE logical family for durable DSP publication records."""

    type = "dsp-publications"
    definition_id = None

    def __new__(cls, *args: Any, **kwargs: Any) -> Self:
        raise TypeError("MCDSPPublicationEntry is a logical entry family; store MCDSPPublicationRecord directly")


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


class PublicationStore(Protocol):
    """A store that publications can be saved in, such as an httk ``SqlStore`` or ``MongoStore``."""

    def save(self, obj: Any) -> int:
        """Store ``obj`` and return its integer sid.

        :param obj: Record to store.
        :return: The stored record's sid.
        """
        ...


def create_publication_store() -> SqlStore:
    """Create an empty in-memory store for dataset and service publications.

    The store lives in an in-memory SQLite database configured with
    [``MCDSP_PUBLICATION_DECLARATION``][mc_server.publications.MCDSP_PUBLICATION_DECLARATION];
    add publications with [``publish_dataset``][mc_server.publications.publish_dataset],
    [``publish_service``][mc_server.publications.publish_service] and
    [``publish_catalogue``][mc_server.publications.publish_catalogue]. Any other
    store configured with that declaration may be served as well.

    :return: The empty store.
    """
    return SqlStore(Backend.sqlite(), entry_families=(MCDSP_PUBLICATION_DECLARATION,))


def publish_dataset(
    store: PublicationStore,
    dataset: Dataset,
    *,
    license: str,
    access_service_id: str | None = None,
    offer_id: str | None = None,
) -> None:
    """Add a dataset publication to a publication store.

    :param store: Store configured with the publication declaration.
    :param dataset: The dataset, with exactly one distribution.
    :param license: IRI of the distribution's licence.
    :param access_service_id: IRI of the DSP connector ``DataService`` through
        which the dataset is obtained by negotiation and transfer, for a
        dataset without a direct download (see
        [``MCDSPDatasetPublication``][mc_server.publications.MCDSPDatasetPublication]).
    :param offer_id: IRI of the dataset's offer; by default ``<dataset id>#offer``.
    """
    publication = MCDSPDatasetPublication(
        dataset, offer_id=offer_id, license=license, access_service_id=access_service_id
    )
    store.save(MCDSPPublicationRecord(dataset=publication))


def publish_service(store: PublicationStore, service: Service) -> None:
    """Add a service publication: a catalogue's own access service, a DCAT-AP companion catalogue or another connector.

    A service that is a catalogue's access service (see
    [``publish_catalogue``][mc_server.publications.publish_catalogue]) describes
    that catalogue; any other is listed in the catalogues as a service of the
    datasets it serves.

    :param store: Store configured with the publication declaration.
    :param service: The service.
    """
    store.save(MCDSPPublicationRecord(service=service))


def publish_catalogue(
    store: PublicationStore,
    *,
    id: str,
    title: str,
    description: str,
    participant_id: str,
    access_service_id: str,
) -> None:
    """Add a catalogue publication: a catalogue this deployment serves (see [``MCDSPCataloguePublication``][mc_server.publications.MCDSPCataloguePublication]).

    :param store: Store configured with the publication declaration.
    :param id: Absolute IRI of the catalogue.
    :param title: Human-readable catalogue title.
    :param description: Human-readable catalogue description.
    :param participant_id: Absolute IRI of the providing participant.
    :param access_service_id: Absolute IRI of the service publication through
        which the catalogue is served.
    """
    catalogue = MCDSPCataloguePublication(id, title, description, participant_id, access_service_id)
    store.save(MCDSPPublicationRecord(catalogue=catalogue))


__all__ = [
    "EU_FILE_TYPE_CSV",
    "EU_FILE_TYPE_JSON",
    "IANA_MEDIA_TYPE_CSV",
    "IANA_MEDIA_TYPE_JSON",
    "MCDSP_PUBLICATION_DECLARATION",
    "MCDSPCataloguePublication",
    "MCDSPDatasetPublication",
    "MCDSPPublicationEntry",
    "MCDSPPublicationRecord",
    "PublicationStore",
    "create_publication_store",
    "https_url",
    "nonempty",
    "publish_catalogue",
    "publish_dataset",
    "publish_service",
]
