"""Tier 1 catalogue service: live publication snapshots and DSP catalogue documents."""

import hashlib
import json
import re
from collections.abc import Iterable
from dataclasses import dataclass

from httk.core.validation.iris import is_https_url
from httk.serve.http.accept import (
    best_quality_ignoring_parameterised,
    parse_accept,
    split_http_list,
)
from httk.serve.jsondata import JsonValue
from httk.store import EntryStore

from mc_server.publications import (
    EU_FILE_TYPE_CSV,
    EU_FILE_TYPE_JSON,
    IANA_MEDIA_TYPE_CSV,
    IANA_MEDIA_TYPE_JSON,
    MCDSPDatasetPublication,
    MCDSPPublicationEntry,
    MCDSPPublicationRecord,
)
from mc_server.tier0 import (
    DCAT_AP_3_0_1_PROFILE,
    DCAT_AP_MEDIA_TYPE,
    MATERIALS_COMMONS_DCAT_AP_TIER0_PROFILE,
    DcatAPDiscoveryService,
)

from .config import (
    DSP_SPECIFICATION_IRI,
    MATERIALS_COMMONS_DCAT_AP_CONTENT_NEGOTIATION,
    MATERIALS_COMMONS_DSP_TIER1_PROFILE,
    Tier1Config,
)
from .errors import DspProtocolError
from .messages import message_object, validate_common_message
from .models import (
    CatalogueProfile,
    DataServiceProfile,
    DatasetProfile,
    DcatDataServiceProfile,
    DistributionProfile,
)
from .serializers import dcat_context, serialize_catalogue, serialize_dsp_dataset_document, version_document

_SUPPORTED_MEDIA_TYPES = {
    EU_FILE_TYPE_CSV: IANA_MEDIA_TYPE_CSV,
    EU_FILE_TYPE_JSON: IANA_MEDIA_TYPE_JSON,
}
"""IANA media-type IRI required for each supported EU file-type IRI."""


_PAGE_NUMBER = re.compile(r"0|[1-9][0-9]{0,17}")
"""Canonical non-negative decimal page number, bounded far above any real page count."""


@dataclass(frozen=True, slots=True)
class CatalogueRepresentation:
    """Describe the HTTP representation selected for one catalogue response.

    :param media_type: Response media type declared by the DSP OpenAPI contract.
    :param dcat: Whether to render the context-substituted DCAT-AP representation.
    """

    media_type: str
    dcat: bool = False


def catalogue_fingerprint(document: dict[str, JsonValue]) -> str:
    """Return the snapshot fingerprint of a complete DSP catalogue document.

    :param document: Complete, unpaginated DSP catalogue document.
    :return: First 32 hexadecimal digits of the SHA-256 of its canonical JSON.
    """
    canonical = json.dumps(document, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode()).hexdigest()[:32]


def _admitted_datasets(
    publications: tuple[MCDSPPublicationRecord, ...], beyond_tier1: bool
) -> tuple[MCDSPDatasetPublication, ...]:
    """Return the dataset publications a catalogue admits, in source order."""
    declarations = tuple(item.dataset for item in publications if item.dataset is not None)
    if beyond_tier1:
        return declarations
    return tuple(publication for publication in declarations if publication.access_service_id is None)


def build_catalogue(
    config: Tier1Config,
    publications: tuple[MCDSPPublicationRecord, ...],
    *,
    beyond_tier1: bool = False,
    dsp_conformant: bool = False,
) -> CatalogueProfile:
    """Build and validate one catalogue snapshot.

    By default the snapshot is the Tier 1 catalogue: the Tier 1-conforming
    subset of the source, skipping datasets obtained only through a DSP
    connector (``access_service_id``). With ``beyond_tier1`` every dataset is
    admitted, such a dataset's distribution names that connector as its access
    service and has no download URL, and neither the own access service nor the
    catalogue makes a Tier 1 or Tier 0 conformance claim; a Tier 0 companion
    service is then listed only if it serves every dataset of the catalogue, as
    Tier 1 Section 9.2 requires, since otherwise it is the companion of another
    catalogue. An ``access_service_id`` equal to ``config.service_id`` names the
    catalogue's own access service: the dataset is obtained only through this
    connector, which lists it in its ``dcat:servesDataset``. A service
    publication without explicit ``serves_dataset_ids`` serves the directly
    downloadable datasets, those without ``access_service_id``. With
    ``dsp_conformant`` the own access service's ``dct:conformsTo`` starts with the
    DSP specification IRI, a claim Tier 1 Section 8.6 permits only to a provider
    that also implements negotiation and transfer and meets DSP in full.

    :param config: Catalogue configuration.
    :param publications: Current dataset and service publications.
    :param beyond_tier1: Whether datasets beyond Tier 1 are admitted.
    :param dsp_conformant: Whether the own access service claims DSP conformance.
    :return: Validated immutable catalogue snapshot.
    :raises ValueError: If the publications violate a catalogue requirement,
        including a dataset publication without a licence or with an access
        service that is not a listed DSP connector explicitly serving it.
    :raises TypeError: If a dataset publication has no resolved offer identifier.
    """
    all_declarations = _admitted_datasets(publications, True)
    services = tuple(item.service for item in publications if item.service is not None)
    declarations = _admitted_datasets(publications, beyond_tier1)
    if not declarations:
        raise ValueError("the catalogue publication source contains no dataset publications")
    first_publisher = (
        declarations[0].dataset.publisher_id,
        declarations[0].dataset.publisher_name,
    )
    if any(
        (publication.dataset.publisher_id, publication.dataset.publisher_name) != first_publisher
        for publication in declarations[1:]
    ):
        raise ValueError("all catalogue datasets must identify the same publisher")
    for attribute in ("id", "offer_id", "distribution_id"):
        values = [
            publication.dataset.id if attribute == "id" else getattr(publication, attribute)
            for publication in declarations
        ]
        if len(values) != len(set(values)):
            label = "dataset IDs" if attribute == "id" else attribute.replace("_", " ") + "s"
            raise ValueError(f"{label} must be unique within the catalogue")

    dataset_ids = tuple(publication.dataset.id for publication in declarations)
    dataset_id_set = set(dataset_ids)
    downloadable_ids = tuple(
        publication.dataset.id for publication in declarations if publication.access_service_id is None
    )
    own_dataset_ids = tuple(
        publication.dataset.id
        for publication in declarations
        if publication.access_service_id in (None, config.service_id)
    )
    source_dataset_ids = {publication.dataset.id for publication in all_declarations}
    service_ids = [service.id for service in services]
    if len(service_ids) != len(set(service_ids)):
        raise ValueError("catalogue service IDs must be unique")
    if config.service_id in service_ids:
        raise ValueError("a catalogue service must not reuse the DSP access-service ID")
    companion_services: list[DcatDataServiceProfile] = []
    qualifying_count = 0
    for service in services:
        if not is_https_url(service.endpoint_url):
            raise ValueError("catalogue service endpoint_url must be an absolute HTTPS URL")
        if service.serves_dataset_ids is None:
            served_ids = downloadable_ids
        else:
            unknown = sorted(set(service.serves_dataset_ids).difference(source_dataset_ids))
            if unknown:
                raise ValueError(f"catalogue service references unknown dataset IDs: {', '.join(unknown)}")
            served_ids = tuple(item for item in service.serves_dataset_ids if item in dataset_id_set)
            if not served_ids:
                continue
        if (
            MATERIALS_COMMONS_DCAT_AP_TIER0_PROFILE in service.conforms_to
            and DCAT_AP_3_0_1_PROFILE in service.conforms_to
        ):
            if set(served_ids) == dataset_id_set:
                qualifying_count += 1
            elif beyond_tier1:
                continue
        companion_services.append(
            DcatDataServiceProfile(
                service.id,
                service.title,
                service.endpoint_url,
                service.conforms_to,
                served_ids,
                service.endpoint_description,
            )
        )
    if qualifying_count > 1:
        raise ValueError("a catalogue may advertise at most one qualifying DCAT-AP companion service")

    service_conformance = [DSP_SPECIFICATION_IRI] if dsp_conformant else []
    if not beyond_tier1:
        service_conformance.append(MATERIALS_COMMONS_DSP_TIER1_PROFILE)
    if config.dcat_ap_content_negotiation:
        service_conformance.extend((MATERIALS_COMMONS_DCAT_AP_CONTENT_NEGOTIATION, DCAT_AP_3_0_1_PROFILE))
    data_service = DataServiceProfile(
        config.service_id,
        config.service_title,
        config.service_endpoint_url,
        tuple(service_conformance),
        own_dataset_ids,
    )
    listed_services = {service.id: service for service in companion_services}
    datasets: list[DatasetProfile] = []
    for publication in declarations:
        offer_id = publication.offer_id
        if offer_id is None:
            raise TypeError("dataset publication offer_id must be resolved before serialization")
        expected_media_type = _SUPPORTED_MEDIA_TYPES.get(publication.file_format)
        if expected_media_type is None:
            raise ValueError("this prototype supports only the pinned CSV and JSON file types")
        if publication.media_type != expected_media_type:
            raise ValueError("CSV and JSON file formats must use their matching IANA media-type IRI")
        if publication.license is None:
            raise ValueError("every catalogue dataset publication must state a licence")
        access_url = config.resolve_access_url(publication.access_url)
        access_service: DataServiceProfile | DcatDataServiceProfile = data_service
        download_url: str | None = access_url
        if publication.access_service_id == config.service_id:
            download_url = None
        elif publication.access_service_id is not None:
            connector = next((item for item in services if item.id == publication.access_service_id), None)
            if connector is None:
                raise ValueError("a dataset access_service_id must name a catalogue service publication")
            if DSP_SPECIFICATION_IRI not in connector.conforms_to:
                raise ValueError("a dataset access service must conform to the DSP specification")
            if connector.serves_dataset_ids is None or publication.dataset.id not in connector.serves_dataset_ids:
                raise ValueError("a dataset access service must explicitly serve that dataset")
            access_service = listed_services[connector.id]
            download_url = None
        distribution = DistributionProfile(
            publication.distribution_id,
            publication.file_format,
            publication.media_type,
            access_url,
            publication.license,
            access_service,
            publication.byte_size,
            publication.sha256,
            download_url,
        )
        datasets.append(DatasetProfile(publication.dataset, offer_id, distribution))

    return CatalogueProfile(
        config.catalog_id,
        config.catalog_title,
        config.catalog_description,
        config.participant_id,
        data_service,
        tuple(datasets),
        tuple(companion_services),
        beyond_tier1,
    )


class CatalogService:
    """Serve a live DSP catalogue (by default the Tier 1 catalogue), its datasets, and the DCAT-AP projection.

    Every call reads the publication source afresh and builds a validated
    snapshot. A DSP connector may read [``profile``][mc_server.tier1.catalogue.CatalogService.profile] and [``dataset_maps``][mc_server.tier1.catalogue.CatalogService.dataset_maps]
    to validate offers and resolve distributions; the catalogue never depends
    on a connector.

    :param config: Validated catalogue configuration.
    :param store: Caller-owned entry store containing the DSP publication
        family. Exactly one of ``store`` and ``publications`` is required.
    :param publications: Inline dataset and service publication envelopes.
        Exactly one of ``publications`` and ``store`` is required.
    :param beyond_tier1: Whether the catalogue also admits datasets beyond Tier 1
        (see [``build_catalogue``][mc_server.tier1.catalogue.build_catalogue]); such a catalogue is not a Tier 1 catalogue.
    :param dsp_conformant: Whether the catalogue's own access service claims DSP
        conformance; only a provider that meets DSP in full may set it.
    """

    def __init__(
        self,
        config: Tier1Config,
        *,
        store: EntryStore | None = None,
        publications: Iterable[MCDSPPublicationRecord] | None = None,
        beyond_tier1: bool = False,
        dsp_conformant: bool = False,
    ) -> None:
        if not isinstance(config, Tier1Config):
            raise TypeError("config must be a Tier1Config")
        if (store is None) == (publications is None):
            raise ValueError("configure exactly one publication source: store or publications")
        if store is not None:
            if not isinstance(store, EntryStore):
                raise TypeError("store must implement EntryStore")
            layout = next(
                (item for item in store.entry_layout if item.family is MCDSPPublicationEntry),
                None,
            )
            if layout is None:
                raise ValueError("store is not configured with MCDSPPublicationEntry")
            if layout.records != (MCDSPPublicationRecord,):
                raise ValueError("MCDSPPublicationEntry must be mapped solely to MCDSPPublicationRecord in this store")
        if publications is not None:
            try:
                inline = tuple(MCDSPPublicationRecord.create(item) for item in publications)
            except TypeError as error:
                raise TypeError("publications must be an iterable of MCDSPPublicationRecord values") from error
        else:
            inline = None
        self.config = config
        self.beyond_tier1 = beyond_tier1
        self.dsp_conformant = dsp_conformant
        self._store = store
        self._inline_publications = inline

    def _publications(self) -> tuple[MCDSPPublicationRecord, ...]:
        """Read the current publication source without taking ownership of it."""
        if self._inline_publications is not None:
            return self._inline_publications
        assert self._store is not None
        searcher = self._store.searcher()
        publication = searcher.variable(MCDSPPublicationRecord)
        return tuple(
            MCDSPPublicationRecord.create(row.publication) for row in searcher.results(publication=publication)
        )

    @property
    def profile(self) -> CatalogueProfile:
        """Return a freshly validated catalogue snapshot."""
        return build_catalogue(
            self.config,
            self._publications(),
            beyond_tier1=self.beyond_tier1,
            dsp_conformant=self.dsp_conformant,
        )

    def dataset_maps(
        self,
    ) -> tuple[CatalogueProfile, dict[str, DatasetProfile], dict[str, DatasetProfile]]:
        """Return the current catalogue snapshot with dataset and offer lookups.

        :return: The snapshot, its datasets keyed by dataset id, and its
            datasets keyed by offer id.
        """
        profile = self.profile
        return (
            profile,
            {item.dataset.id: item for item in profile.datasets},
            {item.offer_id: item for item in profile.datasets},
        )

    def version_document(self) -> dict[str, JsonValue]:
        """Return the version-discovery document, in the DSP protocol-version shape.

        Its ``path`` is relative to the catalogue's mount. A Tier 1 catalogue
        serves no DSP version discovery itself; [``create_tier1_discovery_app``][mc_server.tier1.api.create_tier1_discovery_app]
        publishes this document at ``/.well-known/mc-tier1``, and a Tier 2
        provider builds its own from it.

        :return: Protocol-version document with the catalogue's single entry.
        """
        return version_document(self.config.service_id)

    def select_catalogue_representation(self, accept: str | None) -> CatalogueRepresentation:
        """Select the catalogue representation for an HTTP ``Accept`` field (Tier 1 section 9.4).

        DCAT-AP is selected only when profile selection is enabled and ``Accept``
        holds exactly one media range, ``application/ld+json`` with no quality
        other than 1 and exactly one ``profile`` parameter naming the DCAT-AP
        3.0.1 profile. Otherwise the DSP ``application/json`` representation is
        served when acceptable.

        :param accept: Raw HTTP ``Accept`` field, or ``None`` when absent.
        :return: Selected representation.
        :raises DspProtocolError: If no available representation is acceptable.
        """
        if accept is None or not accept.strip():
            return CatalogueRepresentation("application/json")
        split_ranges = split_http_list(accept, ",")
        raw_ranges = () if split_ranges is None else tuple(item for item in split_ranges if item.strip())
        ranges = parse_accept(accept)
        if (
            self.config.dcat_ap_content_negotiation
            and len(raw_ranges) == 1
            and len(ranges) == 1
            and (ranges[0].major, ranges[0].minor, ranges[0].quality) == ("application", "ld+json", 1.0)
            and dict(ranges[0].parameters) == {"profile": DCAT_AP_3_0_1_PROFILE}
        ):
            return CatalogueRepresentation(DCAT_AP_MEDIA_TYPE, dcat=True)
        ordinary_quality = best_quality_ignoring_parameterised(ranges, "application", "json")
        if ordinary_quality is not None and ordinary_quality > 0:
            return CatalogueRepresentation("application/json")
        raise DspProtocolError(
            "catalog",
            406,
            "no acceptable catalogue representation is available",
            code="not-acceptable",
        )

    def catalogue(
        self,
        request: dict[str, object],
        representation: CatalogueRepresentation,
        *,
        page: str | None = None,
        snapshot: str | None = None,
    ) -> tuple[dict[str, JsonValue], dict[str, str]]:
        """Return one page of the current catalogue snapshot with its response headers.

        Without ``page`` and ``snapshot`` the first page of the current snapshot
        is returned. A page reference names a page number and the snapshot
        fingerprint; it is honoured only while the snapshot is unchanged. Only
        the top-level ``dataset`` array differs between pages. ``Link`` carries
        absolute ``next``/``previous`` page references and, for DCAT-AP, the
        profile; ``ETag`` carries the snapshot fingerprint as a weak validator, shared
        by the semantically equivalent DSP and DCAT-AP representations.

        :param request: Catalog request message JSON.
        :param representation: Value returned by [``select_catalogue_representation``][mc_server.tier1.catalogue.CatalogService.select_catalogue_representation].
        :param page: Opaque page number from a page link, if any.
        :param snapshot: Opaque snapshot fingerprint from a page link, if any.
        :return: The page document and its response headers.
        :raises DspProtocolError: If the request is malformed, carries a non-empty
            filter, or names an unknown or expired page.
        """
        message = message_object(request, "catalog")
        validate_common_message(message, "CatalogRequestMessage", "catalog")
        if "filter" in message and message["filter"] != []:
            raise DspProtocolError(
                "catalog",
                400,
                "catalogue filters are not supported",
                code="unsupported-filter",
            )
        # ponytail: every page rebuilds and hashes the complete snapshot (O(N) per page);
        # cache by fingerprint or page from a store cursor when catalogues grow large.
        document = serialize_catalogue(self.profile)
        fingerprint = catalogue_fingerprint(document)
        datasets = document["dataset"]
        assert isinstance(datasets, list)
        size = self.config.page_size
        if page is None and snapshot is None:
            number = 0
        elif (
            page is None
            or snapshot != fingerprint
            or _PAGE_NUMBER.fullmatch(page) is None
            or int(page) * size >= len(datasets)
        ):
            raise DspProtocolError(
                "catalog",
                404,
                "catalogue page reference is unknown or expired",
                code="not-found",
            )
        else:
            number = int(page)
        document["dataset"] = datasets[number * size : (number + 1) * size]
        links = []
        url = f"{self.config.service_endpoint_url}/catalog/request"
        if (number + 1) * size < len(datasets):
            links.append(f'<{url}?page={number + 1}&snapshot={fingerprint}>; rel="next"')
        if number > 0:
            links.append(f'<{url}?page={number - 1}&snapshot={fingerprint}>; rel="previous"')
        headers = {"ETag": f'W/"{fingerprint}"'}
        if representation.dcat:
            document["@context"] = dcat_context()
            links.append(f'<{DCAT_AP_3_0_1_PROFILE}>; rel="profile"')
        if links:
            headers["Link"] = ", ".join(links)
        if self.config.dcat_ap_content_negotiation:
            headers["Vary"] = "Accept"
        return document, headers

    def datasets_by_id(self) -> dict[str, DatasetProfile]:
        """Return the datasets of the current catalogue snapshot keyed by dataset id.

        Unlike [``profile``][mc_server.tier1.catalogue.CatalogService.profile], a publication source that admits no dataset is
        not an error here: the result is then empty.

        :return: The snapshot's datasets keyed by dataset id.
        :raises ValueError: If the publications violate any other catalogue
            requirement (see [``build_catalogue``][mc_server.tier1.catalogue.build_catalogue]).
        """
        publications = self._publications()
        if not _admitted_datasets(publications, self.beyond_tier1):
            return {}
        profile = build_catalogue(
            self.config,
            publications,
            beyond_tier1=self.beyond_tier1,
            dsp_conformant=self.dsp_conformant,
        )
        return {item.dataset.id: item for item in profile.datasets}

    def dsp_dataset(self, dataset_id: str) -> dict[str, JsonValue]:
        """Return one DSP dataset only when its ID exactly matches.

        :param dataset_id: Requested dataset identifier.
        :return: Plain DSP dataset document.
        :raises DspProtocolError: If the identifier is absent or unknown.
        """
        _profile, datasets_by_id, _datasets_by_offer = self.dataset_maps()
        if not isinstance(dataset_id, str) or dataset_id not in datasets_by_id:
            raise DspProtocolError("catalog", 404, "dataset was not found", code="not-found")
        return serialize_dsp_dataset_document(datasets_by_id[dataset_id])

    def dcat_ap_discovery(self) -> DcatAPDiscoveryService:
        """Declare this catalogue's Tier 0 DCAT-AP companion for Tier 0 discovery.

        The companion is the one service of the catalogue that conforms to both
        the Materials Commons Tier 0 profile and DCAT-AP 3.0.1. Its endpoint URL
        is where the Tier 0 catalogue must be served. The declaration carries
        no ``dspVersionDiscovery``: Tier 0 requires that URL to be a DSP
        ``/.well-known/dspace-version``, and a Tier 1 catalogue, which makes no
        DSP conformance claim, is discovered at ``/.well-known/mc-tier1``
        instead.

        :return: The companion's discovery declaration.
        :raises ValueError: If the catalogue lists no companion, or more than one.
        """
        profile = self.profile
        matching = [
            service
            for service in profile.dcat_data_services
            if MATERIALS_COMMONS_DCAT_AP_TIER0_PROFILE in service.conforms_to
            and DCAT_AP_3_0_1_PROFILE in service.conforms_to
        ]
        if len(matching) != 1:
            raise ValueError("the catalogue must list exactly one DCAT-AP companion service")
        [service] = matching
        return DcatAPDiscoveryService(endpoint=service.endpoint_url, catalogue_id=profile.id, service_id=service.id)

    def dcat_catalogue(self) -> dict[str, JsonValue]:
        """Return the complete, unpaginated catalogue under the DCAT-AP context.

        :return: Plain DCAT-AP JSON-LD catalogue document.
        """
        document = serialize_catalogue(self.profile)
        document["@context"] = dcat_context()
        return document


__all__ = ["CatalogService", "CatalogueRepresentation", "build_catalogue", "catalogue_fingerprint"]
