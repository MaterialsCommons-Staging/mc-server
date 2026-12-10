"""Stateful DSP connector: contract negotiation and transfer-process control plane."""

import asyncio
import hashlib
import logging
import secrets
from collections.abc import Awaitable, Callable, Mapping
from contextlib import nullcontext
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from functools import partial
from urllib.parse import quote
from uuid import UUID, uuid4

from httk.serve.http.identifiers import urn_uuid, xsd_utc_timestamp
from httk.serve.http.webhook import (
    PinnedHttpsJsonPoster,
    WebhookSender,
    WebhookTransportError,
    deliver_with_retries,
    join_url_path,
)
from httk.serve.jsondata import (
    FrozenJsonValue,
    JsonValue,
    freeze_json,
    thaw_json,
)

from mc_server.limits import Limits, resolve_limits
from mc_server.publications import https_url
from mc_server.tier1.catalogue import CatalogService
from mc_server.tier1.errors import DSP_CONTEXT, DspProtocolError, ErrorKind, ProcessKind, process_not_found
from mc_server.tier1.messages import is_visible_ascii_identifier, message_object, validate_common_message
from mc_server.tier1.models import DatasetProfile
from mc_server.tier1.serializers import offer_policy

from .callback_policy import CallbackAddressRejected, check_callback_url
from .models import AgreementRecord, NegotiationRecord, TransferRecord
from .serializers import (
    serialize_agreement,
    serialize_negotiation,
    serialize_transfer,
)
from .state import DspState, TransitionRejected

type UuidFactory = Callable[[], UUID | str]
type UtcClock = Callable[[], datetime]
type AutomaticCallback = Callable[[], Awaitable[None]]

_CALLBACK_ATTEMPTS = 2
"""Maximum provider callback delivery attempts, also recorded on a failed callback."""

_EXPIRED_CODE = "authorization-expired"
_EXPIRY_DELIVERIES = 4
"""Most termination callbacks to expired consumers in flight at once, well below the default poster's cap."""
_EXPIRED_REASON = "the consumer's authorization expired"

HTTP_ENDPOINT_TYPE = "https://w3id.org/idsa/v4.1/HTTP"
"""Official DSP endpoint type used by HTTPS-pull data addresses."""

_LOGGER = logging.getLogger(__name__)


class DspTransitionSuperseded(RuntimeError):
    """Report that a callback was delivered but a concurrent transition won the commit.

    This is not a protocol error: by the time it is raised the peer callback has
    already been delivered successfully, and only the local commit lost a race
    with a concurrent state transition. There is nothing to report on the wire
    and no HTTP status to carry, so it deliberately does not subclass
    [``DspProtocolError``][mc_server.tier1.errors.DspProtocolError].
    """


@dataclass(slots=True)
class AutomaticBatch:
    """Hold callback actions reserved for one response's post-send hook."""

    actions: list[AutomaticCallback] = field(default_factory=list)


_CALLBACK_REASON = "callbackAddress must be an admissible HTTPS URL of bounded length"


def _required_identifier(message: Mapping[str, object], name: str, kind: ErrorKind, max_length: int) -> str:
    """Read one consumer-supplied identifier field or raise a fixed-text ``invalid-message`` error.

    The reason names the field, a server constant, never its value.
    """
    value = message.get(name)
    if not is_visible_ascii_identifier(value, max_length):
        raise DspProtocolError(
            kind,
            400,
            f"{name} must be a non-empty visible-ASCII identifier of bounded length",
            code="invalid-message",
        )
    return value


def _party(consumer: object) -> str:
    """Require an authenticated party identifier supplied by the caller."""
    if not isinstance(consumer, str) or consumer == "":
        raise TypeError("consumer must be a non-empty string")
    return consumer


def _expiry(value: object) -> datetime | None:
    """Require ``None`` or an aware datetime for a party's authentication expiry."""
    if value is not None and (not isinstance(value, datetime) or value.utcoffset() is None):
        raise TypeError("consumer_expires_at must be None or an aware datetime")
    return value


def _https_callback(value: object, kind: ErrorKind, *, max_length: int, allow_private_addresses: bool) -> str:
    """Admit the HTTPS callback base URL supplied by a consumer, without resolving its host.

    In order: at most ``max_length`` characters; an absolute HTTPS URL; and
    [``check_callback_url``][mc_server.tier2.connector.callback_policy.check_callback_url],
    which also refuses, unless ``allow_private_addresses``, rejected host
    literals, local host names and numeric IPv4 shorthands. A host name that
    resolves to a rejected address is refused only when a callback is sent.
    Every refusal carries the same fixed reason.
    """
    if not isinstance(value, str) or not 0 < len(value) <= max_length:
        raise DspProtocolError(kind, 400, _CALLBACK_REASON, code="invalid-callback")
    try:
        callback = https_url("callbackAddress", value, reject_query=True)
        check_callback_url(callback, allow_private_addresses=allow_private_addresses)
    except (ValueError, CallbackAddressRejected):
        raise DspProtocolError(kind, 400, _CALLBACK_REASON, code="invalid-callback") from None
    return callback


def _path_segment(text: str) -> bool:
    """Return whether a provider process identifier routes as one request path segment."""
    return "/" not in text and not any(ord(character) < 0x20 or ord(character) == 0x7F for character in text)


class ConnectorService:
    """Manage non-durable DSP contract negotiations and transfer processes.

    Business methods accept and return only ordinary JSON dictionaries; a thin
    HTTP adapter is responsible for route and response-code presentation. Every
    consumer-facing method takes the authenticated party identifier ``consumer``.
    A process belongs to the party that created it, and an agreement to the party
    that negotiated it (its ``assignee``); for any other party a process or
    agreement does not exist, and the same uniform not-found error
    ([``process_not_found``][mc_server.tier1.errors.process_not_found]) answers both cases. All
    process state is in memory and is lost on restart. Callback transitions are
    never committed until a peer acknowledges a 2xx response, except the
    termination of an expired consumer's process. The connector
    reads the catalogue snapshot (its one-way dependency) to validate message
    offers and to build the pull data address of an authorized transfer.

    A process created with ``consumer_expires_at`` belongs to a party that can no
    longer authenticate from that time on, and so can no longer reach it.
    [``terminate_expired``][mc_server.tier2.connector.service.ConnectorService.terminate_expired] then terminates it as the provider: it stops the
    process at once and sends the consumer the termination message, and when
    that callback fails or is cancelled, the process is terminated locally all
    the same and recorded as out of sync. Finalized negotiations and their
    agreements stay, but their party can no longer use them.
    [``sweep_expired``][mc_server.tier2.connector.service.ConnectorService.sweep_expired] runs it periodically.

    :param catalog: Tier 1 catalogue service providing the dataset snapshot.
    :param automatic_progression: Whether provider transitions run
        automatically after each accepted request. The public
        [``automatic_progression``][mc_server.tier2.connector.service.ConnectorService.automatic_progression] attribute may be changed between requests.
    :param callback_sender: Optional asynchronous callback transport. Supplying
        one bypasses default network policy and is useful for deterministic
        tests; it is used as given, and no limit is applied to it. Without one,
        the connector builds a ``PinnedHttpsJsonPoster`` with
        ``max_concurrency`` set to the ``callback_concurrency`` limit.
    :param uuid_factory: Optional source for provider and agreement identifiers.
        A provider process identifier it yields must be usable as one request
        path segment; otherwise the request that needs it fails with
        ``RuntimeError`` before anything is stored.
    :param utc_clock: Optional UTC clock used for agreement timestamps and to
        decide which consumers have expired.
    :param expiry_sweep_interval: Positive time between two runs of
        [``terminate_expired``][mc_server.tier2.connector.service.ConnectorService.terminate_expired] in [``sweep_expired``][mc_server.tier2.connector.service.ConnectorService.sweep_expired].
    :param limits: Partial [``Limits``][mc_server.limits.Limits], or limits
        already resolved by [``resolve_limits``][mc_server.limits.resolve_limits]; omitted keys
        keep their [``DEFAULT_LIMITS``][mc_server.limits.DEFAULT_LIMITS] values.
        The connector enforces ``identifier_length``, ``url_length`` and
        ``callback_concurrency``.
    :param allow_private_callback_addresses: Admit callback addresses whose
        host is a private, loopback or other rejected address literal,
        ``localhost`` or a numeric IPv4 shorthand, and let the default callback
        sender dial private addresses; for tests and closed networks only.
    :raises TypeError: If an argument has the wrong type, or a limit is not an ``int``.
    :raises ValueError: If ``expiry_sweep_interval`` is not positive, or
        ``limits`` names an unknown limit or a non-positive value.
    """

    def __init__(
        self,
        catalog: CatalogService,
        *,
        automatic_progression: bool = True,
        callback_sender: WebhookSender | None = None,
        uuid_factory: UuidFactory = uuid4,
        utc_clock: UtcClock | None = None,
        expiry_sweep_interval: timedelta = timedelta(minutes=1),
        limits: Limits | Mapping[str, int] | None = None,
        allow_private_callback_addresses: bool = False,
    ) -> None:
        resolved_limits = resolve_limits(limits)
        if not isinstance(allow_private_callback_addresses, bool):
            raise TypeError("allow_private_callback_addresses must be a bool")
        if not isinstance(automatic_progression, bool):
            raise TypeError("automatic_progression must be a bool")
        if not callable(uuid_factory):
            raise TypeError("uuid_factory must be callable")
        if utc_clock is not None and not callable(utc_clock):
            raise TypeError("utc_clock must be callable")
        if not isinstance(expiry_sweep_interval, timedelta):
            raise TypeError("expiry_sweep_interval must be a timedelta")
        if expiry_sweep_interval <= timedelta(0):
            raise ValueError("expiry_sweep_interval must be positive")
        self.automatic_progression = automatic_progression
        """Whether provider transitions run automatically after each accepted request."""
        self._catalog = catalog
        self._state = DspState()
        self._limits = resolved_limits
        self._allow_private_callback_addresses = allow_private_callback_addresses
        self._sender = (
            callback_sender
            if callback_sender is not None
            else PinnedHttpsJsonPoster(
                max_concurrency=resolved_limits["callback_concurrency"],
                allow_private_addresses=allow_private_callback_addresses,
            )
        )
        self._uuid_factory = uuid_factory
        self._utc_clock = utc_clock if utc_clock is not None else lambda: datetime.now(UTC)
        self._automatic_tasks: set[asyncio.Task[None]] = set()
        self._expiry_sweep_seconds = expiry_sweep_interval.total_seconds()
        self._expiry_slots = asyncio.Semaphore(_EXPIRY_DELIVERIES)

    @property
    def limits(self) -> Mapping[str, int]:
        """Read-only resolved [``Limits``][mc_server.limits.Limits], every key present."""
        return self._limits

    def _identifier(self, message: Mapping[str, object], name: str, kind: ErrorKind) -> str:
        """Read one consumer-supplied identifier field within the ``identifier_length`` limit."""
        return _required_identifier(message, name, kind, self._limits["identifier_length"])

    def _callback_address(self, value: object, kind: ErrorKind) -> str:
        """Admit a consumer-supplied callback address within the ``url_length`` limit."""
        return _https_callback(
            value,
            kind,
            max_length=self._limits["url_length"],
            allow_private_addresses=self._allow_private_callback_addresses,
        )

    def _new_provider_pid(self) -> str:
        """Allocate a provider process identifier that routes as one path segment."""
        provider_pid = urn_uuid(self._uuid_factory())
        if not _path_segment(provider_pid):
            raise RuntimeError("provider process identifiers must be a single path segment without control characters")
        return provider_pid

    def _served_dataset(self, dataset_id: str) -> DatasetProfile | None:
        """Return the live dataset this connector serves under ``dataset_id``, if any.

        The dataset must be in the live catalogue and its distribution's access
        service must be this connector. A publication source without any dataset
        serves none; other publication failures propagate.
        """
        profile = self._catalog.datasets_by_id().get(dataset_id)
        if profile is None or profile.distribution.data_service.id != self._catalog.config.service_id:
            return None
        return profile

    async def authorize_data_access(self, credential: str, dataset_id: str | None) -> DatasetProfile | None:
        """Return the dataset a data credential currently grants, if it is ``dataset_id``.

        The credential is the one most recently sent in a start of a transfer of
        a dataset served only through this connector. It is accepted while all
        of these hold: the transfer is ``STARTED``, or the start carrying it is
        still being delivered; the consumer's authentication has not expired by
        the connector's clock; the transfer is not out of sync after an
        undelivered callback; and the agreement's target is ``dataset_id``,
        still served here in the transfer's format and still without a download
        URL. Nothing is revoked explicitly: suspension, completion, termination,
        expiry, a callback that could not be delivered and withdrawal from the
        catalogue end the access as they happen, and a consumer resume after a
        suspension restores it.

        :param credential: Credential as presented.
        :param dataset_id: Dataset the request addresses, or ``None`` for an unknown resource.
        :return: The live dataset profile, or ``None`` when the credential grants nothing here.
        :raises TypeError: If the connector's clock does not return an aware datetime.
        """
        digest = hashlib.sha256(credential.encode("utf-8", "surrogatepass")).hexdigest()
        transfer = await self._state.data_credential_transfer(digest)
        now = self._utc_clock()
        if not isinstance(now, datetime) or now.utcoffset() is None:
            raise TypeError("utc_clock must return an aware datetime")
        if transfer is None or dataset_id is None:
            return None
        starting = (
            transfer.pending_transition is not None
            and transfer.pending_transition == transfer.data_credential_reservation
        )
        if (transfer.state != "STARTED" and not starting) or transfer.delivery.out_of_sync:
            return None
        if transfer.consumer_expires_at is not None and not now < transfer.consumer_expires_at:
            return None
        agreement_with_state = await self._state.agreement(transfer.consumer, transfer.agreement_id)
        if agreement_with_state is None or agreement_with_state[1] != "FINALIZED":
            return None
        agreement = agreement_with_state[0]
        if agreement.target != dataset_id:
            return None
        publication = self._served_dataset(dataset_id)
        if (
            publication is None
            or publication.distribution.file_format != transfer.format
            or publication.distribution.download_url is not None
        ):
            return None
        return publication

    def automatic_batch(self) -> AutomaticBatch:
        """Create a response-local holder for automatic callback actions.

        The HTTP adapter uses the returned holder to release callbacks only
        from that response's background hook.  Ordinary callers do not
        need this seam: their automatic callbacks are managed immediately after
        the business method returns.

        :return: An empty response-local automatic callback holder.
        """
        return AutomaticBatch()

    def has_automatic_actions(self, batch: AutomaticBatch) -> bool:
        """Report whether a response-local holder has callbacks to release.

        :param batch: Holder returned by [``automatic_batch``][mc_server.tier2.connector.service.ConnectorService.automatic_batch].
        :return: Whether the holder contains at least one action.
        """
        return bool(batch.actions)

    async def release_automatic(self, batch: AutomaticBatch) -> None:
        """Start one response's automatic callbacks after its body was sent.

        :param batch: Holder returned by [``automatic_batch``][mc_server.tier2.connector.service.ConnectorService.automatic_batch].
        """
        actions = tuple(batch.actions)
        batch.actions.clear()
        for action in actions:
            self._start_automatic(action)

    async def drain_automatic(self) -> None:
        """Wait until all provider-managed automatic callback tasks settle."""
        while self._automatic_tasks:
            await asyncio.gather(*tuple(self._automatic_tasks), return_exceptions=True)

    async def cancel_automatic(self) -> None:
        """Cancel and drain provider-managed automatic callbacks at shutdown."""
        tasks = tuple(self._automatic_tasks)
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)

    async def terminate_expired(self) -> None:
        """Start terminating, as the provider, every open process of a consumer that has expired.

        A consumer has expired once the connector's clock reaches its
        ``consumer_expires_at``. Each such process that is not terminal and has no
        callback in flight is stopped at once: it can make no other transition.
        Its termination, with code ``authorization-expired``, is then sent as a
        background callback, at most four of them at a time so that callbacks of
        live processes keep their capacity. When that callback fails, or is
        cancelled at shutdown, the process is terminated locally all the same and
        its delivery is recorded as out of sync. A process skipped for a callback
        in flight is handled by a later run. Callback failures are logged;
        [``drain_automatic``][mc_server.tier2.connector.service.ConnectorService.drain_automatic] waits for the started terminations.

        :raises TypeError: If the connector's clock does not return an aware datetime.
        """
        now = self._utc_clock()
        if not isinstance(now, datetime) or now.utcoffset() is None:
            raise TypeError("utc_clock must return an aware datetime")
        negotiations, transfers = await self._state.expired(now)
        for provider_pid in transfers:
            self._start_automatic(
                partial(
                    self._terminate_transfer, provider_pid, code=_EXPIRED_CODE, reason=_EXPIRED_REASON, abandon=True
                )
            )
        for provider_pid in negotiations:
            self._start_automatic(
                partial(
                    self._terminate_negotiation, provider_pid, code=_EXPIRED_CODE, reason=_EXPIRED_REASON, abandon=True
                )
            )

    async def sweep_expired(self) -> None:
        """Run [``terminate_expired``][mc_server.tier2.connector.service.ConnectorService.terminate_expired] once every sweep interval until cancelled."""
        while True:
            await asyncio.sleep(self._expiry_sweep_seconds)
            try:
                await self.terminate_expired()
            except Exception:
                _LOGGER.exception("terminating the processes of expired consumers failed")

    async def owns(self, kind: ProcessKind, provider_pid: str, consumer: str) -> bool:
        """Report whether a party owns one negotiation or transfer process.

        :param kind: Process area of ``provider_pid``.
        :param provider_pid: Provider process identifier.
        :param consumer: Authenticated party identifier.
        :return: Whether the process exists and was created by ``consumer``.
        """
        return await self.owned_pids(kind, provider_pid, consumer) is not None

    async def owned_pids(self, kind: ProcessKind, provider_pid: str, consumer: str) -> tuple[str, str] | None:
        """Return the stored ``providerPid`` and ``consumerPid`` of a process ``consumer`` owns, if it does.

        :param kind: Process area of ``provider_pid``.
        :param provider_pid: Provider process identifier.
        :param consumer: Authenticated party identifier.
        :return: The process's stored identifiers, or ``None`` when it does not
            exist or belongs to another party.
        """
        try:
            if kind == "negotiation":
                record: NegotiationRecord | TransferRecord = await self._state.negotiation(provider_pid)
            else:
                record = await self._state.transfer(provider_pid)
        except KeyError:
            return None
        if record.consumer != consumer:
            return None
        return record.provider_pid, record.consumer_pid

    async def get_negotiation(self, provider_pid: str, *, consumer: str) -> dict[str, JsonValue]:
        """Return one acknowledged negotiation process.

        :param provider_pid: Provider negotiation process identifier.
        :param consumer: Authenticated party identifier.
        :return: Plain DSP negotiation document.
        :raises DspProtocolError: If the party owns no such process.
        """
        return serialize_negotiation(await self._owned_negotiation(provider_pid, consumer))

    async def request_negotiation(
        self,
        message: dict[str, object],
        *,
        consumer: str,
        consumer_expires_at: datetime | None = None,
        _automatic_batch: AutomaticBatch | None = None,
    ) -> dict[str, JsonValue]:
        """Accept an initial consumer contract request.

        The initial request must omit ``providerPid``, identify the configured
        offer and dataset exactly, and provide an HTTPS callback. The new process
        belongs to ``consumer``, which becomes the ``assignee`` of its agreement.
        With automatic progression enabled, the agreement callback is scheduled
        only after the returned process snapshot has been acknowledged to the caller.

        :param message: Contract request message JSON.
        :param consumer: Authenticated party identifier.
        :param consumer_expires_at: Aware time from which ``consumer`` can no
            longer authenticate, or ``None`` if it never expires.
        :param _automatic_batch: Optional response-local holder used by the HTTP adapter.
        :return: Newly created DSP negotiation document.
        :raises DspProtocolError: If message validation fails.
        :raises TypeError: If ``consumer`` or ``consumer_expires_at`` is malformed.
        """
        consumer = _party(consumer)
        consumer_expires_at = _expiry(consumer_expires_at)
        request = message_object(message, "negotiation")
        validate_common_message(request, "ContractRequestMessage", "negotiation")
        if "providerPid" in request:
            raise DspProtocolError(
                "negotiation",
                400,
                "initial requests must omit providerPid",
                code="invalid-pid",
            )
        consumer_pid = self._identifier(request, "consumerPid", "negotiation")
        callback = self._callback_address(request.get("callbackAddress"), "negotiation")
        policy = self._validate_offer(request.get("offer"), "negotiation")
        record = NegotiationRecord(
            provider_pid=self._new_provider_pid(),
            consumer_pid=consumer_pid,
            consumer=consumer,
            callback_address=callback,
            state="REQUESTED",
            policy=policy,
            consumer_expires_at=consumer_expires_at,
        )
        try:
            await self._state.create_negotiation(record)
        except ValueError as error:
            raise DspProtocolError(
                "negotiation", 400, "the process identifier is already in use", code="duplicate-process"
            ) from error
        if self.automatic_progression:
            self._queue_automatic(_automatic_batch, lambda: self.send_agreement(record.provider_pid))
        return serialize_negotiation(record)

    async def counter_request(self, provider_pid: str, message: dict[str, object], *, consumer: str) -> None:
        """Receive a consumer counter-request after a provider offer.

        :param provider_pid: Provider negotiation process identifier from the route.
        :param message: Consumer contract request message JSON.
        :param consumer: Authenticated party identifier.
        :raises DspProtocolError: If the party owns no such process, or PIDs,
            policy, or the transition are invalid.
        """
        record = await self._owned_negotiation(provider_pid, consumer)
        request = message_object(message, "negotiation")
        validate_common_message(request, "ContractRequestMessage", "negotiation")
        self._assert_process_pids(
            record.provider_pid,
            record.consumer_pid,
            provider_pid,
            request,
            "negotiation",
        )
        policy = self._validate_offer(request.get("offer"), "negotiation")
        if policy != record.policy:
            raise DspProtocolError(
                "negotiation",
                400,
                "counter-request offer must match the negotiation's selected offer",
                code="invalid-offer",
            )
        await self._receive_negotiation(provider_pid, frozenset({"OFFERED"}), "REQUESTED")

    async def negotiation_event(self, provider_pid: str, message: dict[str, object], *, consumer: str) -> None:
        """Receive the only permitted consumer negotiation event, ``ACCEPTED``.

        :param provider_pid: Provider negotiation process identifier from the route.
        :param message: Contract-negotiation event message JSON.
        :param consumer: Authenticated party identifier.
        :raises DspProtocolError: If the party owns no such process, or PIDs,
            event, or transition are invalid.
        """
        record = await self._owned_negotiation(provider_pid, consumer)
        event = message_object(message, "negotiation")
        validate_common_message(event, "ContractNegotiationEventMessage", "negotiation")
        self._assert_process_pids(record.provider_pid, record.consumer_pid, provider_pid, event, "negotiation")
        if event.get("eventType") != "ACCEPTED":
            raise DspProtocolError(
                "negotiation",
                400,
                "only consumer ACCEPTED events are accepted",
                code="invalid-event",
            )
        await self._receive_negotiation(provider_pid, frozenset({"OFFERED"}), "ACCEPTED")

    async def verify_agreement(
        self,
        provider_pid: str,
        message: dict[str, object],
        *,
        consumer: str,
        _automatic_batch: AutomaticBatch | None = None,
    ) -> None:
        """Receive consumer verification of an acknowledged agreement.

        Once the transition from ``AGREED`` is known to be valid, the agreement is
        validated before the process moves to ``VERIFIED``: its target must be a
        dataset that the live catalogue still offers at this connector (its
        ``assignee`` is ``consumer``, the process owner, by construction).
        Otherwise, including when the publication source holds no dataset at all,
        the process is left unchanged, no finalization is scheduled and the error
        is ``invalid-agreement``.

        :param provider_pid: Provider negotiation process identifier from the route.
        :param message: Agreement-verification message JSON.
        :param consumer: Authenticated party identifier.
        :param _automatic_batch: Optional response-local holder used by the HTTP adapter.
        :raises DspProtocolError: If the party owns no such process, or PIDs,
            state, the agreement, or finalization delivery are invalid.
        """
        record = await self._owned_negotiation(provider_pid, consumer)
        verification = message_object(message, "negotiation")
        validate_common_message(verification, "ContractAgreementVerificationMessage", "negotiation")
        self._assert_process_pids(
            record.provider_pid,
            record.consumer_pid,
            provider_pid,
            verification,
            "negotiation",
        )

        def valid_agreement(snapshot: NegotiationRecord) -> None:
            # Runs under the state lock once the transition is known to be valid, so
            # a wrong-state verification is an invalid transition whatever the
            # catalogue holds. Only AGREED is accepted, which always carries the
            # agreement this party negotiated; the ``None`` test only narrows the type.
            agreement = snapshot.agreement
            if agreement is None or self._served_dataset(agreement.target) is None:
                raise DspProtocolError(
                    "negotiation",
                    400,
                    "the agreement cannot be validated",
                    code="invalid-agreement",
                    provider_pid=snapshot.provider_pid,
                    consumer_pid=snapshot.consumer_pid,
                )

        await self._receive_negotiation(provider_pid, frozenset({"AGREED"}), "VERIFIED", check=valid_agreement)
        if self.automatic_progression:
            self._queue_automatic(_automatic_batch, lambda: self.finalize_negotiation(provider_pid))

    async def receive_negotiation_termination(
        self, provider_pid: str, message: dict[str, object], *, consumer: str
    ) -> None:
        """Receive consumer termination of a nonterminal negotiation.

        :param provider_pid: Provider negotiation process identifier from the route.
        :param message: Negotiation-termination message JSON.
        :param consumer: Authenticated party identifier.
        :raises DspProtocolError: If the party owns no such process, or PIDs or
            the transition are invalid.
        """
        record = await self._owned_negotiation(provider_pid, consumer)
        termination = message_object(message, "negotiation")
        validate_common_message(termination, "ContractNegotiationTerminationMessage", "negotiation")
        self._assert_process_pids(
            record.provider_pid,
            record.consumer_pid,
            provider_pid,
            termination,
            "negotiation",
        )
        await self._receive_negotiation(
            provider_pid,
            frozenset({"REQUESTED", "OFFERED", "ACCEPTED", "AGREED", "VERIFIED"}),
            "TERMINATED",
        )

    async def get_transfer(self, provider_pid: str, *, consumer: str) -> dict[str, JsonValue]:
        """Return one acknowledged transfer process.

        :param provider_pid: Provider transfer-process identifier.
        :param consumer: Authenticated party identifier.
        :return: Plain DSP transfer-process document.
        :raises DspProtocolError: If the party owns no such process.
        """
        return serialize_transfer(await self._owned_transfer(provider_pid, consumer))

    async def request_transfer(
        self,
        message: dict[str, object],
        *,
        consumer: str,
        consumer_expires_at: datetime | None = None,
        _automatic_batch: AutomaticBatch | None = None,
    ) -> dict[str, JsonValue]:
        """Accept a consumer pull transfer request under a finalized agreement.

        Only the party that negotiated the agreement may request a transfer
        under it; for any other party the agreement does not exist. The agreement
        is resolved right after the message passes schema validation, before any
        other check. Identical repeated requests by the same party with the same
        consumer process ID return the original transfer even if the catalogue
        has changed since; a reuse with different agreement, callback, or format
        is rejected; recovering a transfer starts nothing by itself. Only a new
        transfer is checked against the live catalogue: the agreement's target
        must be a dataset this connector serves, in the requested format. Other
        parties' consumer process IDs are never considered.

        :param message: Transfer request message JSON.
        :param consumer: Authenticated party identifier.
        :param consumer_expires_at: Aware time from which ``consumer`` can no
            longer authenticate, or ``None`` if it never expires; recorded on a
            new transfer only.
        :param _automatic_batch: Optional response-local holder used by the HTTP adapter.
        :return: Newly created or idempotently recovered transfer-process document.
        :raises DspProtocolError: If the party has no such agreement, or request
            validation or callback delivery fails.
        :raises TypeError: If ``consumer`` or ``consumer_expires_at`` is malformed.
        """
        consumer = _party(consumer)
        consumer_expires_at = _expiry(consumer_expires_at)
        request = message_object(message, "transfer")
        validate_common_message(request, "TransferRequestMessage", "transfer")
        agreement_id = self._identifier(request, "agreementId", "transfer")
        agreement_with_state = await self._state.agreement(consumer, agreement_id)
        if agreement_with_state is None:
            raise process_not_found("transfer")
        agreement, agreement_state = agreement_with_state
        consumer_pid = self._identifier(request, "consumerPid", "transfer")
        callback = self._callback_address(request.get("callbackAddress"), "transfer")
        if "dataAddress" in request:
            raise DspProtocolError(
                "transfer",
                400,
                "consumer dataAddress is not accepted for HttpData-PULL",
                code="invalid-data-address",
            )
        requested_format = request.get("format")
        stored = await self._state.transfer_for_consumer(consumer, consumer_pid)
        if stored is None:
            publication = self._served_dataset(agreement.target)
            if agreement_state != "FINALIZED" or publication is None:
                raise DspProtocolError(
                    "transfer",
                    400,
                    "a finalized agreement for a catalogue dataset is required",
                    code="invalid-agreement",
                )
            distribution = publication.distribution
            if requested_format != distribution.file_format:
                raise DspProtocolError(
                    "transfer",
                    400,
                    "transfer format is not supported",
                    code="unsupported-format",
                )
            try:
                stored, created = await self._state.get_or_create_transfer_for_consumer(
                    consumer,
                    consumer_pid,
                    lambda: TransferRecord(
                        provider_pid=self._new_provider_pid(),
                        consumer_pid=consumer_pid,
                        consumer=consumer,
                        callback_address=callback,
                        agreement_id=agreement_id,
                        format=distribution.file_format,
                        state="REQUESTED",
                        consumer_expires_at=consumer_expires_at,
                    ),
                )
            except ValueError as error:
                raise DspProtocolError(
                    "transfer", 400, "the process identifier is already in use", code="duplicate-process"
                ) from error
        else:
            created = False
        if not created:
            if (
                stored.callback_address != callback
                or stored.agreement_id != agreement_id
                or stored.format != requested_format
            ):
                raise DspProtocolError(
                    "transfer",
                    400,
                    "consumerPid is already used by a conflicting transfer",
                    code="duplicate-process",
                )
            if self.automatic_progression and stored.state == "REQUESTED" and not stored.delivery.out_of_sync:
                self._queue_automatic(_automatic_batch, lambda: self.start_transfer(stored.provider_pid))
            return serialize_transfer(stored)
        if self.automatic_progression:
            self._queue_automatic(_automatic_batch, lambda: self.start_transfer(stored.provider_pid))
        return serialize_transfer(stored)

    async def resume_transfer(self, provider_pid: str, message: dict[str, object], *, consumer: str) -> None:
        """Receive a consumer start message that resumes a suspended transfer.

        :param provider_pid: Provider transfer-process identifier from the route.
        :param message: Transfer-start message JSON.
        :param consumer: Authenticated party identifier.
        :raises DspProtocolError: If the party owns no such process, or PIDs or
            the transition are invalid.
        """
        record = await self._owned_transfer(provider_pid, consumer)
        start = message_object(message, "transfer")
        validate_common_message(start, "TransferStartMessage", "transfer")
        self._assert_process_pids(record.provider_pid, record.consumer_pid, provider_pid, start, "transfer")
        if "dataAddress" in start:
            raise DspProtocolError(
                "transfer",
                400,
                "consumer dataAddress is not accepted for HttpData-PULL",
                code="invalid-data-address",
            )
        await self._receive_transfer(provider_pid, frozenset({"SUSPENDED"}), "STARTED")

    async def receive_transfer_suspension(
        self, provider_pid: str, message: dict[str, object], *, consumer: str
    ) -> None:
        """Receive consumer suspension of a started transfer.

        :param provider_pid: Provider transfer-process identifier from the route.
        :param message: Transfer-suspension message JSON.
        :param consumer: Authenticated party identifier.
        :raises DspProtocolError: If the party owns no such process, or PIDs or
            the transition are invalid.
        """
        record = await self._owned_transfer(provider_pid, consumer)
        suspension = message_object(message, "transfer")
        validate_common_message(suspension, "TransferSuspensionMessage", "transfer")
        self._assert_process_pids(
            record.provider_pid,
            record.consumer_pid,
            provider_pid,
            suspension,
            "transfer",
        )
        await self._receive_transfer(provider_pid, frozenset({"STARTED"}), "SUSPENDED")

    async def receive_transfer_completion(
        self, provider_pid: str, message: dict[str, object], *, consumer: str
    ) -> None:
        """Receive consumer completion of a started transfer.

        :param provider_pid: Provider transfer-process identifier from the route.
        :param message: Transfer-completion message JSON.
        :param consumer: Authenticated party identifier.
        :raises DspProtocolError: If the party owns no such process, or PIDs or
            the transition are invalid.
        """
        record = await self._owned_transfer(provider_pid, consumer)
        completion = message_object(message, "transfer")
        validate_common_message(completion, "TransferCompletionMessage", "transfer")
        self._assert_process_pids(
            record.provider_pid,
            record.consumer_pid,
            provider_pid,
            completion,
            "transfer",
        )
        await self._receive_transfer(provider_pid, frozenset({"STARTED"}), "COMPLETED")

    async def receive_transfer_termination(
        self, provider_pid: str, message: dict[str, object], *, consumer: str
    ) -> None:
        """Receive consumer termination of a nonterminal transfer.

        :param provider_pid: Provider transfer-process identifier from the route.
        :param message: Transfer-termination message JSON.
        :param consumer: Authenticated party identifier.
        :raises DspProtocolError: If the party owns no such process, or PIDs or
            the transition are invalid.
        """
        record = await self._owned_transfer(provider_pid, consumer)
        termination = message_object(message, "transfer")
        validate_common_message(termination, "TransferTerminationMessage", "transfer")
        self._assert_process_pids(
            record.provider_pid,
            record.consumer_pid,
            provider_pid,
            termination,
            "transfer",
        )
        await self._receive_transfer(provider_pid, frozenset({"REQUESTED", "STARTED", "SUSPENDED"}), "TERMINATED")

    async def send_offer(self, provider_pid: str) -> None:
        """Send a provider contract offer and acknowledge ``REQUESTED`` to ``OFFERED``.

        :param provider_pid: Provider negotiation process identifier.
        :raises DspProtocolError: If state or callback delivery is invalid.
        :raises DspTransitionSuperseded: If a concurrent transition won the callback commit.
        """
        await self._send_negotiation(
            provider_pid,
            expected_states=frozenset({"REQUESTED"}),
            target_state="OFFERED",
            path_part="offers",
            transition="offer",
            build=lambda record: {
                "@context": [DSP_CONTEXT],
                "@type": "ContractOfferMessage",
                "providerPid": record.provider_pid,
                "consumerPid": record.consumer_pid,
                "offer": thaw_json(record.policy),
            },
        )

    async def send_agreement(self, provider_pid: str) -> None:
        """Send a provider agreement from ``REQUESTED`` or ``ACCEPTED``.

        When the offered dataset is no longer served at this connector, the
        provider terminates the negotiation instead (code ``invalid-offer``).

        :param provider_pid: Provider negotiation process identifier.
        :raises DspProtocolError: If the offered dataset is no longer served, or
            state or callback delivery is invalid.
        :raises DspTransitionSuperseded: If a concurrent transition won the callback commit.
        """
        record = await self._negotiation(provider_pid)
        target = record.policy.get("target")
        if record.state in {"REQUESTED", "ACCEPTED"} and (
            not isinstance(target, str) or self._served_dataset(target) is None
        ):
            reason = "the offered dataset is no longer offered at this connector"
            try:
                await self.terminate_negotiation(provider_pid, code="invalid-offer", reason=reason)
            except (DspProtocolError, DspTransitionSuperseded):
                pass
            raise DspProtocolError(
                "negotiation",
                400,
                reason,
                code="invalid-offer",
                provider_pid=record.provider_pid,
                consumer_pid=record.consumer_pid,
            )
        agreement = self._new_agreement(record)
        await self._send_negotiation(
            provider_pid,
            expected_states=frozenset({"REQUESTED", "ACCEPTED"}),
            target_state="AGREED",
            path_part="agreement",
            transition="agreement",
            agreement=agreement,
            build=lambda snapshot: {
                "@context": [DSP_CONTEXT],
                "@type": "ContractAgreementMessage",
                "providerPid": snapshot.provider_pid,
                "consumerPid": snapshot.consumer_pid,
                "agreement": serialize_agreement(agreement),
            },
        )

    async def finalize_negotiation(self, provider_pid: str) -> None:
        """Send provider finalization after consumer agreement verification.

        :param provider_pid: Provider negotiation process identifier.
        :raises DspProtocolError: If state or callback delivery is invalid.
        :raises DspTransitionSuperseded: If a concurrent transition won the callback commit.
        """
        await self._send_negotiation(
            provider_pid,
            expected_states=frozenset({"VERIFIED"}),
            target_state="FINALIZED",
            path_part="events",
            transition="finalized",
            build=lambda record: {
                "@context": [DSP_CONTEXT],
                "@type": "ContractNegotiationEventMessage",
                "providerPid": record.provider_pid,
                "consumerPid": record.consumer_pid,
                "eventType": "FINALIZED",
            },
        )

    async def terminate_negotiation(
        self,
        provider_pid: str,
        *,
        code: str = "terminated",
        reason: str = "negotiation terminated by provider",
    ) -> None:
        """Send provider termination for any nonterminal negotiation state.

        :param provider_pid: Provider negotiation process identifier.
        :param code: Machine-readable termination code.
        :param reason: Human-readable termination reason.
        :raises DspProtocolError: If state or callback delivery is invalid.
        :raises DspTransitionSuperseded: If a concurrent transition won the callback commit.
        """
        await self._terminate_negotiation(provider_pid, code=code, reason=reason, abandon=False)

    async def _terminate_negotiation(self, provider_pid: str, *, code: str, reason: str, abandon: bool) -> None:
        """Send provider termination; with ``abandon``, terminate locally when delivery fails."""
        await self._send_negotiation(
            provider_pid,
            expected_states=frozenset({"REQUESTED", "OFFERED", "ACCEPTED", "AGREED", "VERIFIED"}),
            target_state="TERMINATED",
            path_part="termination",
            transition="termination",
            build=lambda record: {
                "@context": [DSP_CONTEXT],
                "@type": "ContractNegotiationTerminationMessage",
                "providerPid": record.provider_pid,
                "consumerPid": record.consumer_pid,
                "code": code,
                "reason": [reason],
            },
            termination=True,
            abandon=abandon,
        )

    async def start_transfer(self, provider_pid: str) -> None:
        """Send provider transfer start, or resume, with the live pull data address.

        The agreement's target must still be a dataset this connector serves, and
        its distribution must still have the transfer's format; the data address
        carries that distribution's access URL (Tier 1 Section 12.3). Otherwise
        nothing is sent and the error is ``invalid-agreement``.

        A distribution with no download URL is served only through this
        connector's own data plane. Each such start, including a provider
        resume, mints a new data credential and sends it as the data address's
        ``authorization`` endpoint property with ``authType`` ``bearer`` (DSP
        2025-1). The credential replaces the transfer's previous one when the
        start is reserved; see [``authorize_data_access``][mc_server.tier2.connector.service.ConnectorService.authorize_data_access] for when it is accepted.

        :param provider_pid: Provider transfer-process identifier.
        :raises DspProtocolError: If the agreement or its dataset no longer
            authorize the transfer, or state or callback delivery is invalid.
        :raises DspTransitionSuperseded: If a concurrent transition won the callback commit.
        """
        transfer = await self._transfer(provider_pid)
        agreement_with_state = await self._state.agreement(transfer.consumer, transfer.agreement_id)
        if agreement_with_state is None:
            raise process_not_found("transfer")
        agreement, agreement_state = agreement_with_state
        publication = self._served_dataset(agreement.target)
        if (
            agreement_state != "FINALIZED"
            or publication is None
            or publication.distribution.file_format != transfer.format
        ):
            raise DspProtocolError(
                "transfer",
                400,
                "a finalized agreement for a dataset served here in the transfer's format is required",
                code="invalid-agreement",
                provider_pid=transfer.provider_pid,
                consumer_pid=transfer.consumer_pid,
            )
        data_address: dict[str, JsonValue] = {
            "@type": "DataAddress",
            "endpointType": HTTP_ENDPOINT_TYPE,
            "endpoint": publication.distribution.access_url,
        }
        credential_sha256: str | None = None
        if publication.distribution.download_url is None:
            credential = secrets.token_urlsafe(32)
            credential_sha256 = hashlib.sha256(credential.encode("ascii")).hexdigest()
            data_address["endpointProperties"] = [
                {"@type": "EndpointProperty", "name": "authorization", "value": credential},
                {"@type": "EndpointProperty", "name": "authType", "value": "bearer"},
            ]
        await self._send_transfer(
            provider_pid,
            expected_states=frozenset({"REQUESTED", "SUSPENDED"}),
            target_state="STARTED",
            path_part="start",
            transition="start",
            data_credential_sha256=credential_sha256,
            build=lambda record: {
                "@context": [DSP_CONTEXT],
                "@type": "TransferStartMessage",
                "providerPid": record.provider_pid,
                "consumerPid": record.consumer_pid,
                "dataAddress": data_address,
            },
        )

    async def suspend_transfer(
        self,
        provider_pid: str,
        *,
        code: str = "suspended",
        reason: str = "transfer suspended by provider",
    ) -> None:
        """Send provider suspension for a started transfer.

        :param provider_pid: Provider transfer-process identifier.
        :param code: Machine-readable suspension code.
        :param reason: Human-readable suspension reason.
        :raises DspProtocolError: If state or callback delivery is invalid.
        :raises DspTransitionSuperseded: If a concurrent transition won the callback commit.
        """
        await self._send_transfer(
            provider_pid,
            expected_states=frozenset({"STARTED"}),
            target_state="SUSPENDED",
            path_part="suspension",
            transition="suspension",
            build=lambda record: {
                "@context": [DSP_CONTEXT],
                "@type": "TransferSuspensionMessage",
                "providerPid": record.provider_pid,
                "consumerPid": record.consumer_pid,
                "code": code,
                "reason": [reason],
            },
        )

    async def complete_transfer(self, provider_pid: str) -> None:
        """Send provider completion for a started transfer.

        :param provider_pid: Provider transfer-process identifier.
        :raises DspProtocolError: If state or callback delivery is invalid.
        :raises DspTransitionSuperseded: If a concurrent transition won the callback commit.
        """
        await self._send_transfer(
            provider_pid,
            expected_states=frozenset({"STARTED"}),
            target_state="COMPLETED",
            path_part="completion",
            transition="completion",
            build=lambda record: {
                "@context": [DSP_CONTEXT],
                "@type": "TransferCompletionMessage",
                "providerPid": record.provider_pid,
                "consumerPid": record.consumer_pid,
            },
        )

    async def terminate_transfer(
        self,
        provider_pid: str,
        *,
        code: str = "terminated",
        reason: str = "transfer terminated by provider",
    ) -> None:
        """Send provider termination for any nonterminal transfer state.

        :param provider_pid: Provider transfer-process identifier.
        :param code: Machine-readable termination code.
        :param reason: Human-readable termination reason.
        :raises DspProtocolError: If state or callback delivery is invalid.
        :raises DspTransitionSuperseded: If a concurrent transition won the callback commit.
        """
        await self._terminate_transfer(provider_pid, code=code, reason=reason, abandon=False)

    async def _terminate_transfer(self, provider_pid: str, *, code: str, reason: str, abandon: bool) -> None:
        """Send provider termination; with ``abandon``, terminate locally when delivery fails."""
        await self._send_transfer(
            provider_pid,
            expected_states=frozenset({"REQUESTED", "STARTED", "SUSPENDED"}),
            target_state="TERMINATED",
            path_part="termination",
            transition="termination",
            build=lambda record: {
                "@context": [DSP_CONTEXT],
                "@type": "TransferTerminationMessage",
                "providerPid": record.provider_pid,
                "consumerPid": record.consumer_pid,
                "code": code,
                "reason": [reason],
            },
            termination=True,
            abandon=abandon,
        )

    async def _send_negotiation(
        self,
        provider_pid: str,
        *,
        expected_states: frozenset[str],
        target_state: str,
        path_part: str,
        transition: str,
        build: Callable[[NegotiationRecord], dict[str, JsonValue]],
        agreement: AgreementRecord | None = None,
        termination: bool = False,
        abandon: bool = False,
    ) -> None:
        """Reserve, deliver, and conditionally commit one negotiation callback.

        With ``abandon``, delivery waits for one of the expiry slots, and a failed
        delivery still enters ``target_state``, out of sync. A cancelled delivery
        is recorded as failed, so that the reservation never outlives it.
        """
        try:
            record, token = await self._state.reserve_negotiation(
                provider_pid,
                expected_states=expected_states,
                transition=transition,
            )
        except KeyError as error:
            raise process_not_found("negotiation") from error
        except TransitionRejected as error:
            raise self._transition_error("negotiation", provider_pid, error) from error
        try:
            async with self._expiry_slots if abandon else nullcontext():
                await deliver_with_retries(
                    self._sender,
                    join_url_path(
                        record.callback_address,
                        f"/negotiations/{quote(record.consumer_pid, safe='')}/{path_part}",
                    ),
                    build(record),
                    attempts=_CALLBACK_ATTEMPTS,
                )
        except asyncio.CancelledError:
            await self._state.fail_negotiation(
                provider_pid,
                token,
                detail="callback delivery was cancelled",
                retries=0,
                state=target_state if abandon else None,
            )
            raise
        except WebhookTransportError as error:
            await self._state.fail_negotiation(
                provider_pid,
                token,
                detail=error.detail,
                retries=_CALLBACK_ATTEMPTS,
                state=target_state if abandon else None,
            )
            if not termination:
                try:
                    await self.terminate_negotiation(provider_pid, code="callback-failed", reason=error.detail)
                except (DspProtocolError, DspTransitionSuperseded):
                    pass
            raise DspProtocolError(
                "negotiation",
                502,
                "callback delivery failed",
                code="callback-failed",
                provider_pid=record.provider_pid,
                consumer_pid=record.consumer_pid,
            ) from error
        if not await self._state.commit_negotiation(provider_pid, token, state=target_state, agreement=agreement):
            raise DspTransitionSuperseded("callback transition was superseded")

    async def _send_transfer(
        self,
        provider_pid: str,
        *,
        expected_states: frozenset[str],
        target_state: str,
        path_part: str,
        transition: str,
        build: Callable[[TransferRecord], dict[str, JsonValue]],
        termination: bool = False,
        abandon: bool = False,
        data_credential_sha256: str | None = None,
    ) -> None:
        """Reserve, deliver, and conditionally commit one transfer callback.

        With ``abandon``, delivery waits for one of the expiry slots, and a failed
        delivery still enters ``target_state``, out of sync. A cancelled delivery
        is recorded as failed, so that the reservation never outlives it.
        """
        try:
            record, token = await self._state.reserve_transfer(
                provider_pid,
                expected_states=expected_states,
                transition=transition,
                data_credential_sha256=data_credential_sha256,
            )
        except KeyError as error:
            raise process_not_found("transfer") from error
        except TransitionRejected as error:
            raise self._transition_error("transfer", provider_pid, error) from error
        try:
            async with self._expiry_slots if abandon else nullcontext():
                await deliver_with_retries(
                    self._sender,
                    join_url_path(
                        record.callback_address,
                        f"/transfers/{quote(record.consumer_pid, safe='')}/{path_part}",
                    ),
                    build(record),
                    attempts=_CALLBACK_ATTEMPTS,
                )
        except asyncio.CancelledError:
            await self._state.fail_transfer(
                provider_pid,
                token,
                detail="callback delivery was cancelled",
                retries=0,
                state=target_state if abandon else None,
            )
            raise
        except WebhookTransportError as error:
            await self._state.fail_transfer(
                provider_pid,
                token,
                detail=error.detail,
                retries=_CALLBACK_ATTEMPTS,
                state=target_state if abandon else None,
            )
            if not termination:
                try:
                    await self.terminate_transfer(provider_pid, code="callback-failed", reason=error.detail)
                except (DspProtocolError, DspTransitionSuperseded):
                    pass
            raise DspProtocolError(
                "transfer",
                502,
                "callback delivery failed",
                code="callback-failed",
                provider_pid=record.provider_pid,
                consumer_pid=record.consumer_pid,
            ) from error
        if not await self._state.commit_transfer(provider_pid, token, state=target_state):
            raise DspTransitionSuperseded("callback transition was superseded")

    def _queue_automatic(self, batch: AutomaticBatch | None, action: AutomaticCallback) -> None:
        """Queue an automatic callback for one response or manage it directly."""
        if batch is None:
            self._start_automatic(action)
        else:
            batch.actions.append(action)

    def _start_automatic(self, action: AutomaticCallback) -> None:
        """Create one tracked callback task after its initiating handler returns."""
        task = asyncio.create_task(self._run_automatic(action()))
        self._automatic_tasks.add(task)
        task.add_done_callback(self._automatic_tasks.discard)

    async def _run_automatic(self, callback: Awaitable[None]) -> None:
        """Consume expected callback failures after delivery state has been recorded."""
        try:
            await callback
        except asyncio.CancelledError:
            raise
        except DspTransitionSuperseded:
            _LOGGER.info("automatic DSP callback transition was superseded")
            return
        except DspProtocolError as error:
            _LOGGER.warning(
                "automatic DSP callback failed: kind=%s code=%r providerPid=%r consumerPid=%r",
                error.kind,
                error.code,
                error.provider_pid,
                error.consumer_pid,
            )
            return
        except Exception:
            _LOGGER.exception("unexpected automatic DSP callback failure")

    async def _negotiation(self, provider_pid: str) -> NegotiationRecord:
        """Resolve one negotiation for a provider transition or raise the missing error."""
        try:
            return await self._state.negotiation(provider_pid)
        except KeyError as error:
            raise process_not_found("negotiation") from error

    async def _transfer(self, provider_pid: str) -> TransferRecord:
        """Resolve one transfer for a provider transition or raise the missing error."""
        try:
            return await self._state.transfer(provider_pid)
        except KeyError as error:
            raise process_not_found("transfer") from error

    async def _owned_negotiation(self, provider_pid: str, consumer: str) -> NegotiationRecord:
        """Resolve a party's own negotiation; another party's is indistinguishable from none."""
        record = await self._negotiation(provider_pid)
        if record.consumer != consumer:
            raise process_not_found("negotiation")
        return record

    async def _owned_transfer(self, provider_pid: str, consumer: str) -> TransferRecord:
        """Resolve a party's own transfer; another party's is indistinguishable from none."""
        record = await self._transfer(provider_pid)
        if record.consumer != consumer:
            raise process_not_found("transfer")
        return record

    async def _receive_negotiation(
        self,
        provider_pid: str,
        expected_states: frozenset[str],
        state: str,
        *,
        check: Callable[[NegotiationRecord], None] | None = None,
    ) -> None:
        """Atomically accept an inbound negotiation transition."""
        try:
            await self._state.receive_negotiation(
                provider_pid, expected_states=expected_states, state=state, check=check
            )
        except KeyError as error:
            raise process_not_found("negotiation") from error
        except TransitionRejected as error:
            raise self._transition_error("negotiation", provider_pid, error) from error

    async def _receive_transfer(self, provider_pid: str, expected_states: frozenset[str], state: str) -> None:
        """Atomically accept an inbound transfer transition."""
        try:
            await self._state.receive_transfer(provider_pid, expected_states=expected_states, state=state)
        except KeyError as error:
            raise process_not_found("transfer") from error
        except TransitionRejected as error:
            raise self._transition_error("transfer", provider_pid, error) from error

    def _validate_offer(self, value: object, kind: ErrorKind) -> Mapping[str, FrozenJsonValue]:
        """Require the exact advertised policy with only its mandated top target.

        The message offer is only compared with the advertised one: the
        returned policy is the server's own serialization, so what is stored
        and later sent carries the server's member order and value types, never
        the consumer's copy. *httk-serve* 2.1.5's ``freeze_json`` and
        ``thaw_json`` recurse, so an offer nested too deeply for the
        interpreter stack is refused as ``invalid-offer`` rather than raising
        ``RecursionError``.
        """
        if not isinstance(value, Mapping):
            raise DspProtocolError(kind, 400, "offer must be a JSON object", code="invalid-offer")
        try:
            frozen = freeze_json(value)
            policy = thaw_json(frozen)
        except (TypeError, ValueError, RecursionError):
            raise DspProtocolError(kind, 400, "offer must hold only JSON values", code="invalid-offer") from None
        if not isinstance(policy, dict):
            raise DspProtocolError(kind, 400, "offer must be a JSON object", code="invalid-offer")
        offer_id = policy.get("@id")
        # An empty publication source advertises no offer; other source failures propagate.
        profile = next(
            (item for item in self._catalog.datasets_by_id().values() if item.offer_id == offer_id),
            None,
        )
        if profile is None:
            raise DspProtocolError(
                kind,
                400,
                "offer is not advertised by this catalogue",
                code="invalid-offer",
            )
        if profile.distribution.data_service.id != self._catalog.config.service_id:
            raise DspProtocolError(
                kind,
                400,
                "offer is negotiated at the dataset's own access service, not at this connector",
                code="invalid-offer",
            )
        if policy.get("target") != profile.dataset.id:
            raise DspProtocolError(
                kind,
                400,
                "offer target must match its catalogue dataset",
                code="invalid-target",
            )
        self._reject_contained_targets(policy)
        expected = self._offer_with_target(profile)
        if policy != expected:
            raise DspProtocolError(
                kind,
                400,
                "offer does not exactly match the advertised policy",
                code="invalid-offer",
            )
        advertised = freeze_json(expected)
        if not isinstance(advertised, Mapping):
            raise TypeError("the catalogue policy must serialize an offer as a JSON object")
        return advertised

    @staticmethod
    def _offer_with_target(profile: DatasetProfile) -> dict[str, JsonValue]:
        """Serialize a catalogued offer in its message form, targeting its dataset."""
        policy = offer_policy(profile)
        policy["target"] = profile.dataset.id
        return policy

    @staticmethod
    def _reject_contained_targets(policy: Mapping[str, object]) -> None:
        """Reject target properties below the message offer's top-level policy.

        The walk is iterative, so an arbitrarily deep offer cannot exhaust the
        interpreter stack. ``policy`` is a fresh thawed copy, so it contains no cycle.
        """
        pending: list[object] = [value for name, value in policy.items() if name != "target"]
        while pending:
            value = pending.pop()
            if isinstance(value, Mapping):
                if "target" in value:
                    raise DspProtocolError(
                        "negotiation",
                        400,
                        "contained policy rules must not have targets",
                        code="invalid-target",
                    )
                pending.extend(value.values())
            elif isinstance(value, list | tuple):
                pending.extend(value)

    def _new_agreement(self, record: NegotiationRecord) -> AgreementRecord:
        """Create a unique UTC agreement by copying the accepted static policy."""
        policy = thaw_json(record.policy)
        if not isinstance(policy, dict):
            raise TypeError("negotiation policy must be a JSON object")
        policy["@id"] = urn_uuid(self._uuid_factory())
        policy["@type"] = "Agreement"
        target = policy.get("target")
        if not isinstance(target, str):
            raise TypeError("negotiation policy must target a dataset")
        policy["target"] = target
        participant_id = self._catalog.config.participant_id
        policy["assigner"] = participant_id
        policy["assignee"] = record.consumer
        policy["timestamp"] = xsd_utc_timestamp(self._utc_clock())
        agreement_id = policy["@id"]
        timestamp = policy["timestamp"]
        if not isinstance(agreement_id, str) or not isinstance(timestamp, str):
            raise TypeError("agreement identifiers and timestamps must be strings")
        frozen = freeze_json(policy)
        if not isinstance(frozen, Mapping):
            raise TypeError("agreement policy must be a JSON object")
        return AgreementRecord(
            id=agreement_id,
            policy=frozen,
            target=target,
            assigner=participant_id,
            assignee=record.consumer,
            timestamp=timestamp,
        )

    @staticmethod
    def _assert_process_pids(
        known_provider_pid: str,
        known_consumer_pid: str,
        path_provider_pid: str,
        message: Mapping[str, object],
        kind: ErrorKind,
    ) -> None:
        """Correlate route and message PIDs against the stored process snapshot."""
        if path_provider_pid != known_provider_pid or message.get("providerPid") != known_provider_pid:
            raise DspProtocolError(kind, 400, "providerPid does not match the process", code="invalid-pid")
        if message.get("consumerPid") != known_consumer_pid:
            raise DspProtocolError(kind, 400, "consumerPid does not match the process", code="invalid-pid")

    @staticmethod
    def _transition_error(kind: ErrorKind, provider_pid: str, error: TransitionRejected) -> DspProtocolError:
        """Map locked-state rejection to the documented invalid-transition response, with its fixed reason."""
        return DspProtocolError(kind, 400, error.reason, code="invalid-transition", provider_pid=provider_pid)


__all__ = [
    "HTTP_ENDPOINT_TYPE",
    "AutomaticBatch",
    "AutomaticCallback",
    "ConnectorService",
    "DspTransitionSuperseded",
    "UtcClock",
    "UuidFactory",
]
