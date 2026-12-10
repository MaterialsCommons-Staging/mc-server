"""Immutable records for DSP contract negotiations and transfer processes."""

from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime

from httk.serve.jsondata import FrozenJsonValue


@dataclass(frozen=True, slots=True)
class DeliveryStatus:
    """Describe delivery health without claiming an unacknowledged DSP transition.

    :param last_error: Most recent callback failure, if any.
    :param retry_count: Number of delivery attempts made for the last callback.
    :param out_of_sync: Whether the remote peer may not have the acknowledged local state.
    """

    last_error: str | None = None
    retry_count: int = 0
    out_of_sync: bool = False


@dataclass(frozen=True, slots=True)
class AgreementRecord:
    """Record the provider-created agreement associated with a negotiation.

    :param id: Unique agreement identifier in ``urn:uuid:`` form.
    :param policy: Immutable agreement policy JSON.
    :param target: Dataset identifier covered by the agreement.
    :param assigner: Provider participant identifier.
    :param assignee: Authenticated identifier of the consumer party.
    :param timestamp: UTC XML Schema date-time at which the agreement was created.
    """

    id: str
    policy: Mapping[str, FrozenJsonValue]
    target: str
    assigner: str
    assignee: str
    timestamp: str


@dataclass(frozen=True, slots=True)
class NegotiationRecord:
    """Record an in-memory contract negotiation and its acknowledged state.

    :param provider_pid: Provider process identifier.
    :param consumer_pid: Consumer process identifier.
    :param consumer: Authenticated identifier of the party that requested the negotiation.
    :param callback_address: Consumer callback base URL.
    :param state: Last state acknowledged by both protocol processing and callback
        delivery, or ``TERMINATED`` after an unacknowledged expiry termination.
    :param policy: Immutable message offer accepted for the negotiation.
    :param consumer_expires_at: Aware time from which ``consumer`` can no longer
        authenticate, or ``None`` if it never expires.
    :param agreement: Created agreement after an agreement callback is acknowledged.
    :param pending_transition: Reserved transition token, if a callback is currently in flight.
    :param delivery: Local delivery health for the latest callback.
    :param terminal_at: Time, by the connector's clock, at which the negotiation
        became ``FINALIZED`` or ``TERMINATED``; ``None`` while it is not
        terminal, or when the clock failed as it settled.
    """

    provider_pid: str
    consumer_pid: str
    consumer: str
    callback_address: str
    state: str
    policy: Mapping[str, FrozenJsonValue]
    consumer_expires_at: datetime | None = None
    agreement: AgreementRecord | None = None
    pending_transition: str | None = None
    delivery: DeliveryStatus = field(default_factory=DeliveryStatus)
    terminal_at: datetime | None = None


@dataclass(frozen=True, slots=True)
class TransferRecord:
    """Record an in-memory transfer process and its acknowledged state.

    :param provider_pid: Provider transfer-process identifier.
    :param consumer_pid: Consumer transfer-process identifier.
    :param consumer: Authenticated identifier of the party that requested the transfer.
    :param callback_address: Consumer callback base URL.
    :param agreement_id: Finalized agreement authorizing this transfer.
    :param format: Requested transfer format.
    :param state: Last state acknowledged by both protocol processing and callback
        delivery, or ``TERMINATED`` after an unacknowledged expiry termination.
    :param consumer_expires_at: Aware time from which ``consumer`` can no longer
        authenticate, or ``None`` if it never expires.
    :param data_credential_sha256: SHA-256 hex digest of the data credential of
        the latest provider start of a transfer that the provider's own data
        plane serves, or ``None``; the credential itself is never stored.
    :param data_credential_reservation: Reservation token of the start that
        carries that credential.
    :param pending_transition: Reserved transition token, if a callback is currently in flight.
    :param delivery: Local delivery health for the latest callback.
    :param terminal_at: Time, by the connector's clock, at which the transfer
        became ``COMPLETED`` or ``TERMINATED``; ``None`` while it is not
        terminal, or when the clock failed as it settled.
    """

    provider_pid: str
    consumer_pid: str
    consumer: str
    callback_address: str
    agreement_id: str
    format: str
    state: str
    consumer_expires_at: datetime | None = None
    data_credential_sha256: str | None = None
    data_credential_reservation: str | None = None
    pending_transition: str | None = None
    delivery: DeliveryStatus = field(default_factory=DeliveryStatus)
    terminal_at: datetime | None = None


__all__ = [
    "AgreementRecord",
    "DeliveryStatus",
    "NegotiationRecord",
    "TransferRecord",
]
