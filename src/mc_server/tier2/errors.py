"""DSP protocol error model and contract-driven error-kind classification."""

from collections.abc import Mapping
from typing import Any, Literal

from httk.serve.http.openapi import OpenAPIContract
from httk.serve.jsondata import JsonValue

from .validation import DspSchemaError, mcdsp_contract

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


class DspTransitionSuperseded(RuntimeError):
    """Report that a callback was delivered but a concurrent transition won the commit.

    This is not a protocol error: by the time it is raised the peer callback has
    already been delivered successfully, and only the local commit lost a race
    with a concurrent state transition. There is nothing to report on the wire
    and no HTTP status to carry, so it deliberately does not subclass
    :class:`DspProtocolError`.
    """


_ERROR_KIND_BY_AREA: Mapping[str, ErrorKind] = {
    "catalog": "catalog",
    "negotiation": "negotiation",
    "transfer": "transfer",
}
"""DSP error areas named by bundled error-schema ``$id`` paths, keyed to their kind."""


def _derive_error_kinds(contract: OpenAPIContract) -> Mapping[str, ErrorKind]:
    """Derive each operation's DSP error kind from its declared error-schema ids.

    Every bundled DSP error schema is published under a path segment naming its
    area, e.g. ``.../catalog/catalog-error-schema.json``; that segment is exactly
    one of the :data:`ErrorKind` values.

    :param contract: Parsed DSP OpenAPI contract.
    :return: Error kind keyed by operation id, only for operations declaring a
        non-2xx error-response schema.
    :raises DspSchemaError: If an error schema names an unknown DSP area.
    """
    kinds: dict[str, ErrorKind] = {}
    for declared in contract.operations:
        for status, contracts in declared.responses.items():
            if status < 400:
                continue
            for _media_type, schema_id in contracts:
                if schema_id is None:
                    continue
                area = schema_id.split("/")[-2]
                kind = _ERROR_KIND_BY_AREA.get(area)
                if kind is None:
                    raise DspSchemaError(f"error schema {schema_id!r} names unknown DSP area {area!r}")
                kinds[declared.operation_id] = kind
    return kinds


_ERROR_KINDS: Mapping[str, ErrorKind] = _derive_error_kinds(mcdsp_contract())


def error_kind(operation_id: str) -> ErrorKind:
    """Return the contract-declared DSP error kind for an operation.

    :param operation_id: Contract operation id.
    :return: The kind named by the operation's declared error schema. The
        contract declares no error response for ``version_discovery``, so no DSP
        error document is ever emitted for it; it falls back to ``"catalog"``,
        the discovery area it belongs to.
    """
    return _ERROR_KINDS.get(operation_id, "catalog")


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
    "DspTransitionSuperseded",
    "ErrorKind",
    "error_kind",
    "protocol_error_document",
    "schema_error",
]
