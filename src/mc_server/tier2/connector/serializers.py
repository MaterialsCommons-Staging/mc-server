"""JSON projections for DSP contract-negotiation and transfer-process records."""

from httk.serve.jsondata import JsonValue, thaw_json

from mc_server.tier1.messages import dsp_context

from .models import AgreementRecord, NegotiationRecord, TransferRecord


def serialize_agreement(agreement: AgreementRecord) -> dict[str, JsonValue]:
    """Serialize an immutable agreement record as a fresh JSON policy.

    :param agreement: Agreement record to serialize.
    :return: Fresh agreement policy object.
    """
    policy = thaw_json(agreement.policy)
    if not isinstance(policy, dict):
        raise TypeError("agreement policy must be a JSON object")
    return policy


def serialize_negotiation(record: NegotiationRecord) -> dict[str, JsonValue]:
    """Serialize a negotiation process at its acknowledged state.

    :param record: Negotiation snapshot to serialize.
    :return: Fresh DSP contract-negotiation document.
    """
    return {
        "@context": dsp_context(),
        "@type": "ContractNegotiation",
        "providerPid": record.provider_pid,
        "consumerPid": record.consumer_pid,
        "state": record.state,
    }


def serialize_transfer(record: TransferRecord) -> dict[str, JsonValue]:
    """Serialize a transfer process at its acknowledged state.

    :param record: Transfer snapshot to serialize.
    :return: Fresh DSP transfer-process document.
    """
    return {
        "@context": dsp_context(),
        "@type": "TransferProcess",
        "providerPid": record.provider_pid,
        "consumerPid": record.consumer_pid,
        "state": record.state,
    }


__all__ = [
    "serialize_agreement",
    "serialize_negotiation",
    "serialize_transfer",
]
