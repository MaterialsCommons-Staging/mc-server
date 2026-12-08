"""Composition root wiring the Tier 1 catalogue and the DSP connector."""

from collections.abc import Iterable
from uuid import uuid4

from httk.serve.http.webhook import WebhookSender
from httk.serve.jsondata import JsonValue
from httk.store import EntryStore

from mc_server.publications import MCDSPPublicationRecord
from mc_server.tier1 import DSP_VERSION, CatalogService, Tier1Config

from .connector.service import (
    ConnectorService,
    UtcClock,
    UuidFactory,
)


class MCDSPProvider:
    """Compose a catalogue with the DSP connector into a Tier 2 provider.

    The provider is only a composition root. A
    :class:`~mc_server.tier1.catalogue.CatalogService` (:attr:`catalog`) owns
    discovery: the catalogue, its datasets, and the DCAT-AP projection. A
    :class:`~mc_server.tier2.connector.service.ConnectorService`
    (:attr:`connector`) owns the stateful contract-negotiation and
    transfer-process control plane and reads that catalogue snapshot as its
    one-way dependency.

    Without ``tier1_config`` the catalogue admits only Tier 1-conforming
    datasets, so the provider's single DSP version entry is also a Tier 1 entry
    and :attr:`tier1_catalog` is :attr:`catalog`; datasets beyond Tier 1 in the
    source are not published. With ``tier1_config`` the
    catalogue is split (Tier 1 Section 6): :attr:`catalog` admits every dataset
    of the source, including datasets beyond Tier 1, and :attr:`tier1_catalog`
    serves the Tier 1-conforming subset of the same source under a second
    version entry whose path is ``tier1_config.dsp_mount`` below ``config.dsp_mount``.
    The caller mounts the Tier 1 catalogue there, for example with
    :func:`~mc_server.tier1.api.create_tier1_app`. Either catalogue offers the
    profiled DCAT-AP representation when its own configuration enables it; in the
    provider's catalogue a distribution beyond Tier 1 has no download URL. The
    Tier 0 companion of the Tier 1 catalogue is not listed in the provider's
    catalogue, since it does not serve every dataset there.

    The provider's access service does not carry the DSP specification IRI: with
    no consumer identity, an agreement's ``assignee`` names the consumer's process
    rather than the party, and a transfer is not bound to the agreement's
    consumer, so DSP is not met in full.

    All process state is in memory and is lost on restart. Callback
    transitions are never committed until a peer acknowledges a 2xx response.

    :param config: Validated configuration of the provider's catalogue.
    :param tier1_config: Optional configuration of a separate Tier 1 catalogue,
        mounted below ``config.dsp_mount`` on the same origin with its own service
        and catalogue identifiers.
    :param store: Caller-owned entry store containing the DSP publication
        family. Exactly one of ``store`` and ``publications`` is required.
    :param publications: Inline dataset and service publication envelopes.
        Exactly one of ``publications`` and ``store`` is required.
    :param automatic_progression: Whether the connector advances negotiations
        and transfers through their provider transitions automatically.
    :param callback_sender: Optional asynchronous callback transport. Supplying
        one bypasses default network policy and is useful for deterministic tests.
    :param uuid_factory: Optional source for provider and agreement identifiers.
    :param utc_clock: Optional UTC clock used for agreement timestamps.
    :raises ValueError: If ``tier1_config`` is not mounted below ``config`` on the
        same origin, its mount collides with the provider's own routes, or it reuses
        the provider's service or catalogue identifier.
    """

    def __init__(
        self,
        config: Tier1Config,
        *,
        tier1_config: Tier1Config | None = None,
        store: EntryStore | None = None,
        publications: Iterable[MCDSPPublicationRecord] | None = None,
        automatic_progression: bool = True,
        callback_sender: WebhookSender | None = None,
        uuid_factory: UuidFactory = uuid4,
        utc_clock: UtcClock | None = None,
    ) -> None:
        if not isinstance(config, Tier1Config):
            raise TypeError("config must be a Tier1Config")
        if tier1_config is not None:
            if not isinstance(tier1_config, Tier1Config):
                raise TypeError("tier1_config must be a Tier1Config")
            if tier1_config.public_base_url != config.public_base_url:
                raise ValueError("tier1_config must share the provider's public_base_url")
            if not tier1_config.dsp_mount.startswith(config.dsp_mount + "/"):
                raise ValueError("tier1_config.dsp_mount must lie below the provider's dsp_mount")
            if tier1_config.dsp_mount.removeprefix(config.dsp_mount + "/").split("/")[0] in {
                DSP_VERSION,
                ".well-known",
            }:
                raise ValueError("tier1_config.dsp_mount must not lie below the provider's own DSP routes")
            if tier1_config.service_id == config.service_id or tier1_config.catalog_id == config.catalog_id:
                raise ValueError("tier1_config must use its own service_id and catalog_id")
            if publications is not None:
                publications = tuple(publications)
        self.config = config
        self.catalog = CatalogService(
            config, store=store, publications=publications, beyond_tier1=tier1_config is not None
        )
        self.tier1_catalog = (
            self.catalog
            if tier1_config is None
            else CatalogService(tier1_config, store=store, publications=publications)
        )
        self.connector = ConnectorService(
            self.catalog,
            automatic_progression=automatic_progression,
            callback_sender=callback_sender,
            uuid_factory=uuid_factory,
            utc_clock=utc_clock,
        )

    def version_document(self) -> dict[str, JsonValue]:
        """Return the DSP version-discovery document at the provider's root.

        :return: The provider catalogue's entry, followed by the separate Tier 1
            catalogue's entry when the catalogue is split.
        """
        document = self.catalog.version_document()
        if self.tier1_catalog is not self.catalog:
            versions = document["protocolVersions"]
            assert isinstance(versions, list)
            tier1 = self.tier1_catalog.config
            versions.append(
                {
                    "version": DSP_VERSION,
                    "path": f"{tier1.dsp_mount.removeprefix(self.config.dsp_mount)}/{DSP_VERSION}",
                    "binding": "HTTPS",
                    "serviceId": tier1.service_id,
                }
            )
        return document


__all__ = ["MCDSPProvider"]
