"""Composition root wiring the DSP catalog and connector services."""

from collections.abc import Iterable
from uuid import uuid4

from httk.serve.http.webhook import WebhookSender
from httk.store import EntryStore

from mc_server.publications import MCDSPPublicationRecord

from .catalog.config import MCDSPProviderConfig
from .catalog.policy import DspCataloguePolicy
from .catalog.service import CatalogService
from .connector.service import (
    ConnectorService,
    UtcClock,
    UuidFactory,
)


class MCDSPProvider:
    """Compose the two cohesive services one DSP provider is built from.

    The provider is only a composition root. A
    :class:`~mc_server.tier2.catalog.service.CatalogService` (:attr:`catalog`) owns
    discovery: the version document, the catalogue, its datasets, and the
    DCAT-AP projection. A
    :class:`~mc_server.tier2.connector.service.ConnectorService` (:attr:`connector`)
    owns the stateful contract-negotiation and transfer-process control plane
    and reads the catalog's profiles as its one-way dependency. Callers reach
    every operation through :attr:`catalog` or :attr:`connector` directly; the
    provider adds no facade of its own.

    The services' business methods accept and return only ordinary JSON
    dictionaries; a thin HTTP adapter owns route and response-code presentation.
    All process state is in memory and is lost on restart. Callback transitions
    are never committed until a peer acknowledges a 2xx response.

    :param config: Validated fixed provider configuration.
    :param store: Caller-owned entry store containing the DSP publication
        family. Exactly one of ``store`` and ``publications`` is required.
    :param publications: Inline dataset and service publication envelopes.
        Exactly one of ``publications`` and ``store`` is required.
    :param catalogue_policy: Optional replaceable catalogue requirements and
        serialization policy. The built-in Tier 1 policy is used by default.
    :param callback_sender: Optional asynchronous callback transport. Supplying
        one bypasses default network policy and is useful for deterministic tests.
    :param uuid_factory: Optional source for provider and agreement identifiers.
    :param utc_clock: Optional UTC clock used for agreement timestamps.
    """

    def __init__(
        self,
        config: MCDSPProviderConfig,
        *,
        store: EntryStore | None = None,
        publications: Iterable[MCDSPPublicationRecord] | None = None,
        catalogue_policy: DspCataloguePolicy | None = None,
        callback_sender: WebhookSender | None = None,
        uuid_factory: UuidFactory = uuid4,
        utc_clock: UtcClock | None = None,
    ) -> None:
        if not isinstance(config, MCDSPProviderConfig):
            raise TypeError("config must be a MCDSPProviderConfig")
        if not callable(uuid_factory):
            raise TypeError("uuid_factory must be callable")
        if utc_clock is not None and not callable(utc_clock):
            raise TypeError("utc_clock must be callable")
        self.config = config
        self.catalog = CatalogService(
            config,
            store=store,
            publications=publications,
            catalogue_policy=catalogue_policy,
        )
        self.connector = ConnectorService(
            config,
            catalog=self.catalog,
            callback_sender=callback_sender,
            uuid_factory=uuid_factory,
            utc_clock=utc_clock,
        )


__all__ = ["MCDSPProvider", "UtcClock", "UuidFactory"]
