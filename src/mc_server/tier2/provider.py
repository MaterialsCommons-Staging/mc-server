"""Composition root wiring the Tier 1 catalogue and the DSP connector."""

from collections.abc import Iterable
from uuid import uuid4

from httk.serve.http.webhook import WebhookSender
from httk.store import EntryStore

from mc_server.publications import MCDSPPublicationRecord
from mc_server.tier1 import CatalogService, Tier1Config

from .connector.service import (
    ConnectorService,
    UtcClock,
    UuidFactory,
)


class MCDSPProvider:
    """Compose a Tier 1 catalogue with the DSP connector into a Tier 2 provider.

    The provider is only a composition root. A
    :class:`~mc_server.tier1.catalogue.CatalogService` (:attr:`catalog`) owns
    discovery: the version document, the catalogue, its datasets, and the
    DCAT-AP projection. A :class:`~mc_server.tier2.connector.service.ConnectorService`
    (:attr:`connector`) owns the stateful contract-negotiation and
    transfer-process control plane and reads the catalogue snapshot as its
    one-way dependency.

    The catalogue admits only Tier 1-conforming datasets, so the provider's
    single DSP version entry is also a Tier 1 entry. Datasets beyond Tier 1
    belong in a separate catalogue under an additional version entry.

    All process state is in memory and is lost on restart. Callback
    transitions are never committed until a peer acknowledges a 2xx response.

    :param config: Validated catalogue configuration.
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
    """

    def __init__(
        self,
        config: Tier1Config,
        *,
        store: EntryStore | None = None,
        publications: Iterable[MCDSPPublicationRecord] | None = None,
        automatic_progression: bool = True,
        callback_sender: WebhookSender | None = None,
        uuid_factory: UuidFactory = uuid4,
        utc_clock: UtcClock | None = None,
    ) -> None:
        if not isinstance(config, Tier1Config):
            raise TypeError("config must be a Tier1Config")
        self.config = config
        self.catalog = CatalogService(self.config, store=store, publications=publications)
        self.connector = ConnectorService(
            self.catalog,
            automatic_progression=automatic_progression,
            callback_sender=callback_sender,
            uuid_factory=uuid_factory,
            utc_clock=utc_clock,
        )


__all__ = ["MCDSPProvider"]
