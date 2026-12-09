"""DSP protocol error model shared by the catalogue and the connector."""

from collections.abc import Mapping
from typing import Any, Literal, NamedTuple

from httk.serve.http.identifiers import is_json_encodable_text
from httk.serve.jsondata import JsonValue

from .config import DSP_VERSION

type ErrorKind = Literal["catalog", "negotiation", "transfer"]

type ProcessKind = Literal["negotiation", "transfer"]
"""The DSP areas whose endpoints address stateful processes."""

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
        self.kind: ErrorKind = kind
        self.status_code = status_code
        self.detail = detail
        self.code = code
        self.provider_pid = provider_pid
        self.consumer_pid = consumer_pid

    def as_document(self) -> dict[str, JsonValue]:
        """Serialize this failure as the official DSP JSON error document.

        :return: Error document for the exception's DSP area.
        """
        return error_document(
            self.kind,
            self.detail,
            code=self.code,
            provider_pid=self.provider_pid,
            consumer_pid=self.consumer_pid,
        )


def error_document(
    kind: ErrorKind,
    reason: str,
    *,
    code: str | None = None,
    provider_pid: str | None = None,
    consumer_pid: str | None = None,
) -> dict[str, JsonValue]:
    """Build the official DSP JSON error document of one area.

    :param kind: DSP area whose error document is built.
    :param reason: Safe human-readable failure reason.
    :param code: Optional machine-readable DSP error code.
    :param provider_pid: Provider process identifier, when one is included.
    :param consumer_pid: Consumer process identifier, when one is included.
    :return: Fresh error document.
    """
    type_name = {
        "catalog": "CatalogError",
        "negotiation": "ContractNegotiationError",
        "transfer": "TransferError",
    }[kind]
    document: dict[str, JsonValue] = {
        "@context": [DSP_CONTEXT],
        "@type": type_name,
        "reason": [reason],
    }
    if code is not None:
        document["code"] = code
    if provider_pid is not None:
        document["providerPid"] = provider_pid
    if consumer_pid is not None:
        document["consumerPid"] = consumer_pid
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


class DspRoute(NamedTuple):
    """The DSP area of a request path, as [``classify_route``][mc_server.tier1.errors.classify_route] determines it.

    :ivar kind: DSP error kind of the route's area.
    :ivar provider_pid: For a process area, the segment after the area name,
        which the router binds as the provider process identifier; ``""`` when
        absent or outside a process area.
    :ivar creation: Whether the path is exactly a process area's creation path,
        ``/<version>/negotiations/request`` or ``/<version>/transfers/request``.
    """

    kind: ErrorKind
    provider_pid: str
    creation: bool


def classify_route(path: str, root_path: str = "") -> DspRoute:
    """Classify a request path by the DSP area its route belongs to.

    The route-relative path is ``path`` without a ``root_path`` prefix that ends
    at a segment boundary. It belongs to a process area when its first segments
    are exactly the DSP version and ``negotiations`` or ``transfers``.

    :param path: Decoded request path.
    :param root_path: Mount prefix of the serving application.
    :return: The route's area, provider process segment and creation flag.
    """
    if root_path and (path == root_path or path.startswith(root_path + "/")):
        path = path[len(root_path) :]
    segments = path.split("/")[1:] if path.startswith("/") else []
    if len(segments) < 2 or segments[0] != DSP_VERSION:
        return DspRoute("catalog", "", False)
    provider_pid = segments[2] if len(segments) > 2 else ""
    creation = segments[2:] == ["request"]
    if segments[1] == "negotiations":
        return DspRoute("negotiation", provider_pid, creation)
    if segments[1] == "transfers":
        return DspRoute("transfer", provider_pid, creation)
    return DspRoute("catalog", "", False)


def _route_provider_pid(provider_pid: str) -> str:
    """Return the provider process identifier a uniform process error may carry."""
    if provider_pid == "request" or not is_json_encodable_text(provider_pid):
        return ""
    return provider_pid


def process_error_document(kind: ProcessKind, reason: str, code: str, provider_pid: str = "") -> dict[str, JsonValue]:
    """Build a negotiation or transfer error document that echoes no request body value.

    ``providerPid`` is the route's provider process segment, or ``""`` when it is
    absent, is ``request`` or cannot be encoded; ``consumerPid`` is always ``""``.

    :param kind: Process area.
    :param reason: Safe human-readable failure reason.
    :param code: Machine-readable DSP error code.
    :param provider_pid: Provider process segment of the route, if any.
    :return: Fresh error document.
    """
    return error_document(kind, reason, code=code, provider_pid=_route_provider_pid(provider_pid), consumer_pid="")


def process_not_found(kind: ProcessKind, provider_pid: str = "") -> DspProtocolError:
    """Return the one uniform not-found error of a negotiation or transfer endpoint.

    The same error answers, for an authenticated party, an unknown process, a
    process owned by another party, an unknown or foreign agreement, and an
    unrouted path under a process area, so none of these cases can be told
    apart. It depends only on the area and the route's provider process segment.

    :param kind: Process area.
    :param provider_pid: Provider process segment of the route, if any.
    :return: 404 ``not-found`` error with fixed reason and an empty ``consumerPid``.
    """
    return DspProtocolError(
        kind,
        404,
        "not found",
        code="not-found",
        provider_pid=_route_provider_pid(provider_pid),
        consumer_pid="",
    )


def authentication_failed(
    kind: ProcessKind, provider_pid: str, *, status_code: int, code: str, reason: str
) -> DspProtocolError:
    """Return the error of a negotiation or transfer request that authenticates no party.

    Like [``process_not_found``][mc_server.tier1.errors.process_not_found], it depends only on the area, the route's
    provider process segment and the authenticator's answer, so it reveals
    nothing about whether the process exists.

    :param kind: Process area.
    :param provider_pid: Provider process segment of the route, if any.
    :param status_code: ``401``, or ``400`` for a malformed request.
    :param code: Authenticator's error code.
    :param reason: Authenticator's reason.
    :return: Error with an empty ``consumerPid``.
    """
    return DspProtocolError(
        kind,
        status_code,
        reason,
        code=code,
        provider_pid=_route_provider_pid(provider_pid),
        consumer_pid="",
    )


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
            if not isinstance(value, str) or not is_json_encodable_text(value):
                document[field_name] = ""
    return document


__all__ = [
    "DSP_CONTEXT",
    "DspProtocolError",
    "DspRoute",
    "ErrorKind",
    "ProcessKind",
    "authentication_failed",
    "classify_route",
    "error_document",
    "error_kind",
    "process_error_document",
    "process_not_found",
    "protocol_error_document",
    "schema_error",
]
