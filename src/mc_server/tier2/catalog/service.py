"""Catalog service: live publication retrieval and DSP/DCAT discovery documents."""

from collections.abc import Iterable

from httk.serve.jsondata import JsonValue
from httk.store import EntryStore

from mc_server.publications import MCDSPPublicationEntry, MCDSPPublicationRecord

from ..errors import DspProtocolError
from ..messages import message_object, validate_common_message
from .config import MCDSPProviderConfig
from .models import CatalogueProfile, DatasetProfile
from .policy import DspCataloguePolicy, DspCatalogueRepresentation
from .serializers import version_document


class CatalogService:
    """Serve the live DSP catalogue, its datasets, and the DCAT-AP projection.

    The service owns live publication retrieval and catalogue serialization for
    one provider. The connector reads its :meth:`profile` and :meth:`dataset_maps`
    to validate message offers and resolve transfer data addresses; the catalog
    never depends on the connector.

    :param config: Validated fixed provider configuration.
    :param store: Caller-owned entry store containing the DSP publication
        family. Exactly one of ``store`` and ``publications`` is required.
    :param publications: Inline dataset and service publication envelopes.
        Exactly one of ``publications`` and ``store`` is required.
    :param catalogue_policy: Optional replaceable catalogue requirements and
        serialization policy. The built-in Tier 1 policy is used by default.
    """

    def __init__(
        self,
        config: MCDSPProviderConfig,
        *,
        store: EntryStore | None = None,
        publications: Iterable[MCDSPPublicationRecord] | None = None,
        catalogue_policy: DspCataloguePolicy | None = None,
    ) -> None:
        if catalogue_policy is not None and not isinstance(catalogue_policy, DspCataloguePolicy):
            raise TypeError("catalogue_policy must implement DspCataloguePolicy")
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
        if catalogue_policy is None:
            from .tier1 import MaterialsCommonsTier1CataloguePolicy

            catalogue_policy = MaterialsCommonsTier1CataloguePolicy()
        self.catalogue_policy = catalogue_policy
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
        return self.catalogue_policy.build_profile(self.config, self._publications())

    def dataset_maps(
        self,
    ) -> tuple[CatalogueProfile, dict[str, DatasetProfile], dict[str, DatasetProfile]]:
        """Return the current catalogue snapshot with dataset and offer lookups.

        The connector uses these lookups to validate message offers and resolve
        the pull data address of an authorized transfer.
        """
        profile = self.profile
        return (
            profile,
            {item.dataset.id: item for item in profile.datasets},
            {item.offer.id: item for item in profile.datasets},
        )

    def version_document(self) -> dict[str, JsonValue]:
        """Return the DSP 2025-1 HTTPS version-discovery document.

        :return: Plain DSP protocol-version document.
        """
        return version_document(self.config.service_id)

    def dsp_catalogue(self, request: dict[str, object]) -> dict[str, JsonValue]:
        """Return the DSP catalogue snapshot for an empty catalogue filter.

        :param request: Catalog request message JSON.
        :return: Plain DSP catalogue document.
        :raises DspProtocolError: If the request is malformed or filters are unsupported.
        """
        self.validate_catalogue_request(request)
        return self.catalogue_policy.serialize_catalogue(self.profile, alternate=False)

    def catalogue(
        self,
        request: dict[str, object],
        representation: DspCatalogueRepresentation,
    ) -> dict[str, JsonValue]:
        """Return a catalogue in a representation selected by the policy.

        :param request: Catalog request message JSON.
        :param representation: Value returned by :meth:`select_catalogue_representation`.
        :return: Plain catalogue document.
        """
        self.validate_catalogue_request(request)
        return self.catalogue_policy.serialize_catalogue(self.profile, alternate=representation.alternate)

    def select_catalogue_representation(self, accept: str | None) -> DspCatalogueRepresentation:
        """Select a catalogue response representation through the active policy.

        :param accept: Raw HTTP ``Accept`` field, or ``None`` when absent.
        :return: Selected representation metadata.
        """
        return self.catalogue_policy.select_catalogue_representation(self.config, accept)

    def validate_catalogue_request(self, request: dict[str, object]) -> None:
        """Validate the one unfiltered catalogue request supported by DSP minimal."""
        message = message_object(request, "catalog")
        validate_common_message(message, "CatalogRequestMessage", "catalog")
        self.catalogue_policy.validate_catalogue_request(self.config, message)

    def dsp_dataset(self, dataset_id: str) -> dict[str, JsonValue]:
        """Return one DSP dataset only when its ID exactly matches.

        :param dataset_id: Requested dataset identifier.
        :return: Plain DSP dataset document.
        :raises DspProtocolError: If the identifier is absent or unknown.
        """
        _profile, datasets_by_id, _datasets_by_offer = self.dataset_maps()
        if not isinstance(dataset_id, str) or dataset_id not in datasets_by_id:
            raise DspProtocolError("catalog", 404, "dataset was not found", code="not-found")
        return self.catalogue_policy.serialize_dataset(datasets_by_id[dataset_id])

    def dcat_catalogue(self) -> dict[str, JsonValue]:
        """Return the separate strict owned-context DCAT-AP projection.

        :return: Plain DCAT-AP-compatible JSON-LD catalogue document.
        """
        return self.catalogue_policy.serialize_catalogue(self.profile, alternate=True)


__all__ = ["CatalogService"]
