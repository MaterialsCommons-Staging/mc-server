"""DSP protocol error model shared by the catalogue and the connector."""

from collections.abc import Mapping
from typing import Any, Literal

from httk.serve.jsondata import JsonValue

type ErrorKind = Literal["catalog", "negotiation", "transfer"]

DSP_CONTEXT = "https://w3id.org/dspace/2025/1/context.jsonld"
"""Protected official DSP JSON-LD context required by the 2025-1 schemas."""


class DspProtocolError(Exception):
    """Represent a protocol failure that an HTTP adapter can serialize directly.

    :param kind: DSP area whose official error document must be emitted.
    :param status_code: HTTP status suitable for the adapter response.
    :param detail: Safe human-readable failure detail.
    :param code: Optional machine-readable DSP error code.
    :param provider_pid: Provider process identifier, when one is known.
    :param consumer_pid: Consumer process identifier, when one is known.
    """

    def __init__(
        self,
        kind: ErrorKind,
        status_code: int,
        detail: str,
        *,
        code: str | None = None,
        provider_pid: str | None = None,
        consumer_pid: str | None = None,
    ) -> None:
        super().__init__(detail)
        self.kind = kind
        self.status_code = status_code
        self.detail = detail
        self.code = code
        self.provider_pid = provider_pid
        self.consumer_pid = consumer_pid

    def as_document(self) -> dict[str, JsonValue]:
        """Serialize this failure as the official DSP JSON error document.

        :return: Error document for the exception's DSP area.
        """
        type_name = {
            "catalog": "CatalogError",
            "negotiation": "ContractNegotiationError",
            "transfer": "TransferError",
        }[self.kind]
        document: dict[str, JsonValue] = {
            "@context": [DSP_CONTEXT],
            "@type": type_name,
            "reason": [self.detail],
        }
        if self.code is not None:
            document["code"] = self.code
        if self.provider_pid is not None:
            document["providerPid"] = self.provider_pid
        if self.consumer_pid is not None:
            document["consumerPid"] = self.consumer_pid
        return document


def error_kind(operation_id: str) -> ErrorKind:
    """Return the DSP area whose error document an operation emits.

    The classification is static: ``negotiation_*`` and ``agreement_*``
    operations are ``"negotiation"``, ``transfer_*`` operations are
    ``"transfer"``, and every other operation, including ``version_discovery``
    and the catalogue requests, is ``"catalog"``. A test pins this against the
    error schemas each contract operation declares.

    :param operation_id: Contract operation id.
    :return: The DSP error kind of the operation.
    """
    if operation_id.startswith("transfer_"):
        return "transfer"
    if operation_id.startswith(("negotiation_", "agreement_")):
        return "negotiation"
    return "catalog"


def schema_error(operation_id: str, detail: str, path: Mapping[str, str], body: object) -> DspProtocolError:
    """Convert adapter validation errors into official protocol error objects."""
    mapping = body if isinstance(body, Mapping) else {}
    provider_pid = path.get("providerPid") or mapping.get("providerPid")
    consumer_pid = mapping.get("consumerPid")
    return DspProtocolError(
        error_kind(operation_id),
        400,
        detail,
        code="invalid-message",
        provider_pid=provider_pid if isinstance(provider_pid, str) else None,
        consumer_pid=consumer_pid if isinstance(consumer_pid, str) else None,
    )


def protocol_error_document(error: DspProtocolError, path: Mapping[str, str], body: object) -> dict[str, Any]:
    """Fill mandatory process correlation fields when malformed input omitted them."""
    document = error.as_document()
    if error.kind in {"negotiation", "transfer"}:
        mapping = body if isinstance(body, Mapping) else {}
        document.setdefault("providerPid", path.get("providerPid") or mapping.get("providerPid") or "")
        document.setdefault("consumerPid", mapping.get("consumerPid") or "")
        for field_name in ("providerPid", "consumerPid"):
            value = document[field_name]
            if not isinstance(value, str) or any(0xD800 <= ord(character) <= 0xDFFF for character in value):
                document[field_name] = ""
    return document


__all__ = [
    "DSP_CONTEXT",
    "DspProtocolError",
    "ErrorKind",
    "error_kind",
    "protocol_error_document",
    "schema_error",
]
