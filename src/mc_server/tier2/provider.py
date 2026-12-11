"""Composition root wiring the Tier 1 catalogue and the DSP connector."""

from collections.abc import Iterable, Mapping
from datetime import timedelta
from uuid import uuid4

from httk.serve.http.webhook import WebhookSender
from httk.serve.jsondata import JsonValue
from httk.store import EntryStore

from mc_server.limits import Limits, resolve_limits
from mc_server.publications import MCDSPPublicationRecord
from mc_server.tier1 import CatalogService, Tier1Config

from .authentication import ConsumerAuthenticator
from .connector.service import (
    ConnectorService,
    UtcClock,
    UuidFactory,
)


class MCDSPProvider:
    """Compose a catalogue with the DSP connector into a Tier 2 provider.

    The provider is only a composition root. A
    [``CatalogService``][mc_server.tier1.catalogue.CatalogService] ([``catalog``][mc_server.tier2.provider.MCDSPProvider.catalog]) owns
    discovery: the catalogue, its datasets, and the DCAT-AP projection. A
    [``ConnectorService``][mc_server.tier2.connector.service.ConnectorService]
    ([``connector``][mc_server.tier2.provider.MCDSPProvider.connector]) owns the stateful contract-negotiation and
    transfer-process control plane and reads that catalogue snapshot as its
    one-way dependency.

    The catalogue is always split (Tier 1 Section 6): [``catalog``][mc_server.tier2.provider.MCDSPProvider.catalog] admits
    every dataset of the source, including datasets beyond Tier 1, and
    [``tier1_catalog``][mc_server.tier2.provider.MCDSPProvider.tier1_catalog] serves the Tier 1-conforming subset of the same source
    at its own root ``tier1_config.dsp_mount``, outside ``config.dsp_mount``,
    since Tier 1 makes no DSP conformance claim. The caller mounts the Tier 1
    catalogue there, for example with
    [``create_tier1_app``][mc_server.tier1.api.create_tier1_app], and lists both
    roots' version entries wherever it publishes them together. Either catalogue
    offers the profiled DCAT-AP representation when its own configuration
    enables it; in the provider's catalogue a distribution beyond Tier 1 has no
    download URL. The Tier 0 companion of the Tier 1 catalogue is not listed in
    the provider's catalogue, since it does not serve every dataset there.

    Every negotiation, agreement and transfer is bound to the consumer party that
    ``authenticator`` identifies from the request's ``Authorization`` header: an
    agreement's ``assignee`` is that party, and only that party can see, advance
    or transfer under its processes and agreements. The provider's own access
    service therefore carries the DSP specification IRI, and its version entry
    advertises the authenticator's ``auth`` object. The Tier 1 catalogue carries
    neither. Once a party's authentication expires, the provider terminates its
    open negotiations and transfers (see
    [``terminate_expired``][mc_server.tier2.connector.service.ConnectorService.terminate_expired]).

    All process state is in memory and is lost on restart; agreements are not
    durable either. Callback transitions are never committed until a peer
    acknowledges a 2xx response, except the termination of an expired
    consumer's process. The connector bounds what untrusted parties can make
    it store and send, by the process, pending-callback and retention limits,
    and evicts old records (see
    [``ConnectorService``][mc_server.tier2.connector.service.ConnectorService]).

    :param config: Validated configuration of the provider's catalogue.
    :param tier1_config: Configuration of the separate Tier 1 catalogue, mounted
        at its own root outside ``config.dsp_mount`` on the same origin, with its
        own service and catalogue identifiers.
    :param authenticator: Consumer authenticator binding requests to parties.
    :param store: Caller-owned entry store containing the DSP publication
        family. Exactly one of ``store`` and ``publications`` is required.
    :param publications: Inline dataset and service publication envelopes.
        Exactly one of ``publications`` and ``store`` is required.
    :param automatic_progression: Whether the connector advances negotiations
        and transfers through their provider transitions automatically.
    :param callback_sender: Optional asynchronous callback transport. Supplying
        one bypasses default network policy and is useful for deterministic
        tests; it is used as given, and only the connector's callback scheduler
        bounds what it is given to send. Without one, the connector builds a
        ``PinnedHttpsJsonPoster`` bounded by the ``callback_concurrency`` limit.
    :param uuid_factory: Optional source for provider and agreement identifiers.
    :param utc_clock: Optional UTC clock used for agreement timestamps, for the
        time a process becomes terminal, and to decide which parties have
        expired and which records are evicted.
    :param expiry_sweep_interval: Positive time between two runs, while the
        application runs, of the eviction of records the retention limits no
        longer keep and the termination of expired parties' processes.
    :param limits: Partial [``Limits``][mc_server.limits.Limits], or limits
        already resolved by [``resolve_limits``][mc_server.limits.resolve_limits]; omitted keys
        keep their [``DEFAULT_LIMITS``][mc_server.limits.DEFAULT_LIMITS] values.
        The resolved limits are [``limits``][mc_server.tier2.provider.MCDSPProvider.limits],
        which [``create_dsp_app``][mc_server.tier2.api.create_dsp_app] reads.
    :param allow_private_callback_addresses: Admit callback addresses whose
        host is a private, loopback or other rejected address literal,
        ``localhost`` or a numeric IPv4 shorthand, and let the default callback
        sender dial private addresses; for tests and closed networks only.
    :raises TypeError: If a configuration is not a ``Tier1Config``,
        ``authenticator`` lacks the authenticator interface,
        ``expiry_sweep_interval`` is not a timedelta, or a limit is not an ``int``.
    :raises ValueError: If ``tier1_config`` is not on the provider's origin, its
        mount is the provider's or lies below or above it, or it reuses the
        provider's service or catalogue identifier, ``expiry_sweep_interval``
        is not positive, or ``limits`` names an unknown limit or a non-positive value.
    """

    def __init__(
        self,
        config: Tier1Config,
        *,
        tier1_config: Tier1Config,
        authenticator: ConsumerAuthenticator,
        store: EntryStore | None = None,
        publications: Iterable[MCDSPPublicationRecord] | None = None,
        automatic_progression: bool = True,
        callback_sender: WebhookSender | None = None,
        uuid_factory: UuidFactory = uuid4,
        utc_clock: UtcClock | None = None,
        expiry_sweep_interval: timedelta = timedelta(minutes=1),
        limits: Limits | Mapping[str, int] | None = None,
        allow_private_callback_addresses: bool = False,
    ) -> None:
        resolved_limits = resolve_limits(limits)
        if not isinstance(config, Tier1Config):
            raise TypeError("config must be a Tier1Config")
        if not isinstance(tier1_config, Tier1Config):
            raise TypeError("tier1_config must be a Tier1Config")
        if not callable(getattr(authenticator, "authenticate", None)) or not isinstance(
            getattr(authenticator, "auth", None), Mapping
        ):
            raise TypeError("authenticator must provide an auth mapping and an authenticate method")
        if tier1_config.public_base_url != config.public_base_url:
            raise ValueError("tier1_config must share the provider's public_base_url")
        provider_mount, tier1_mount = f"{config.dsp_mount}/", f"{tier1_config.dsp_mount}/"
        if provider_mount.startswith(tier1_mount) or tier1_mount.startswith(provider_mount):
            raise ValueError("tier1_config.dsp_mount must lie outside the provider's dsp_mount")
        if tier1_config.service_id == config.service_id or tier1_config.catalog_id == config.catalog_id:
            raise ValueError("tier1_config must use its own service_id and catalog_id")
        if publications is not None:
            publications = tuple(publications)
        self.config = config
        self.authenticator = authenticator
        self._limits = resolved_limits
        self.catalog = CatalogService(
            config,
            store=store,
            publications=publications,
            beyond_tier1=True,
            dsp_conformant=True,
        )
        """The provider's catalogue: every dataset of the source, including those beyond Tier 1."""
        self.tier1_catalog = CatalogService(tier1_config, store=store, publications=publications)
        """The Tier 1 catalogue: the Tier 1-conforming subset of the same source."""
        self.connector = ConnectorService(
            self.catalog,
            automatic_progression=automatic_progression,
            callback_sender=callback_sender,
            uuid_factory=uuid_factory,
            utc_clock=utc_clock,
            expiry_sweep_interval=expiry_sweep_interval,
            limits=resolved_limits,
            allow_private_callback_addresses=allow_private_callback_addresses,
        )
        """The contract-negotiation and transfer-process control plane."""

    @property
    def limits(self) -> Mapping[str, int]:
        """Read-only resolved [``Limits``][mc_server.limits.Limits], every key present."""
        return self._limits

    def version_document(self) -> dict[str, JsonValue]:
        """Return the DSP version-discovery document at the provider's root.

        :return: The provider catalogue's entry, advertising the authenticator's
            ``auth`` object. The Tier 1 catalogue answers version discovery at
            its own root.
        """
        document = self.catalog.version_document()
        versions = document["protocolVersions"]
        assert isinstance(versions, list)
        own = versions[0]
        assert isinstance(own, dict)
        own["auth"] = dict(self.authenticator.auth)
        return document


__all__ = ["MCDSPProvider"]
