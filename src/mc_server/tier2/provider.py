"""Composition root wiring a store's DSP provider catalogue and the DSP connector."""

from collections.abc import Iterable, Mapping
from datetime import timedelta
from uuid import uuid4

from httk.serve.http.webhook import WebhookSender
from httk.serve.jsondata import JsonValue
from httk.store import EntryStore

from mc_server.catalogue import CatalogService
from mc_server.limits import Limits, resolve_limits
from mc_server.profiles import DSP_SPECIFICATION_IRI
from mc_server.publications import MCDSPPublicationRecord

from .authentication import ConsumerAuthenticator
from .connector.service import (
    ConnectorService,
    UtcClock,
    UuidFactory,
)


class Tier2Provider:
    """Compose a catalogue with the DSP connector into a Tier 2 provider.

    The provider is only a composition root. A
    [``CatalogService``][mc_server.catalogue.service.CatalogService] ([``catalog``][mc_server.tier2.provider.Tier2Provider.catalog]) owns
    discovery: the catalogue, its datasets, and the DCAT-AP projection. A
    [``ConnectorService``][mc_server.tier2.connector.service.ConnectorService]
    ([``connector``][mc_server.tier2.provider.Tier2Provider.connector]) owns the stateful contract-negotiation and
    transfer-process control plane and reads that catalogue snapshot as its
    one-way dependency.

    The provider's [``catalog``][mc_server.tier2.provider.Tier2Provider.catalog]
    is the store's one catalogue publication whose access service claims the
    DSP specification IRI, read at construction; that service's endpoint URL
    is ``<origin><mount>/2025-1``, and the provider's application is mounted at
    that mount. The catalogue admits every dataset of the store, including
    datasets beyond Tier 1, in which a distribution beyond Tier 1 has no
    download URL. It makes no Tier 1 claim: Tier 1 Section 6 forbids ``auth``
    on a Tier 1 version entry, so a deployment that also serves Tier 1 publishes
    the Tier 1 catalogue as another catalogue publication of the same store,
    with its own service and catalogue identifiers and at its own root, outside
    the provider's. The catalogue offers the profiled DCAT-AP representation
    when its access service claims DCAT-AP content negotiation. A Tier 0 DCAT-AP companion service is not
    listed in the provider's catalogue, since it does not serve every dataset
    there.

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

    :param store: Caller-owned entry store containing the DSP publication
        family. Exactly one of ``store`` and ``publications`` is required.
    :param authenticator: Consumer authenticator binding requests to parties.
    :param publications: Inline publication envelopes, for tests. Exactly one
        of ``publications`` and ``store`` is required.
    :param page_size: Maximum number of datasets on one catalogue page.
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
        The resolved limits are [``limits``][mc_server.tier2.provider.Tier2Provider.limits],
        which [``create_tier2_app``][mc_server.tier2.api.create_tier2_app] reads.
    :param allow_private_callback_addresses: Admit callback addresses whose
        host is a private, loopback or other rejected address literal,
        ``localhost`` or a numeric IPv4 shorthand, and let the default callback
        sender dial private addresses; for tests and closed networks only.
    :raises TypeError: If ``store`` is not an entry store, ``authenticator``
        lacks the authenticator interface, ``expiry_sweep_interval`` is not a
        timedelta, or a limit is not an ``int``.
    :raises ValueError: If the store holds no single catalogue whose access
        service claims DSP, ``expiry_sweep_interval`` is not positive, or
        ``limits`` names an unknown limit or a non-positive value.
    """

    def __init__(
        self,
        store: EntryStore | None = None,
        *,
        authenticator: ConsumerAuthenticator,
        publications: Iterable[MCDSPPublicationRecord] | None = None,
        page_size: int = 100,
        automatic_progression: bool = True,
        callback_sender: WebhookSender | None = None,
        uuid_factory: UuidFactory = uuid4,
        utc_clock: UtcClock | None = None,
        expiry_sweep_interval: timedelta = timedelta(minutes=1),
        limits: Limits | Mapping[str, int] | None = None,
        allow_private_callback_addresses: bool = False,
    ) -> None:
        resolved_limits = resolve_limits(limits)
        if not callable(getattr(authenticator, "authenticate", None)) or not isinstance(
            getattr(authenticator, "auth", None), Mapping
        ):
            raise TypeError("authenticator must provide an auth mapping and an authenticate method")
        self.authenticator = authenticator
        self._limits = resolved_limits
        self.catalog = CatalogService(
            store, publications=publications, conforming_to=DSP_SPECIFICATION_IRI, page_size=page_size
        )
        """The provider's catalogue: every dataset of the store, including those beyond Tier 1."""
        self.config = self.catalog.config
        """The provider catalogue's configuration, read from the store."""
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

        :return: The provider catalogue's entry, its ``path`` relative to the
            provider's root, advertising the authenticator's ``auth`` object.
        """
        document = self.catalog.version_document()
        versions = document["protocolVersions"]
        assert isinstance(versions, list)
        own = versions[0]
        assert isinstance(own, dict)
        own["auth"] = dict(self.authenticator.auth)
        return document


__all__ = ["Tier2Provider"]
