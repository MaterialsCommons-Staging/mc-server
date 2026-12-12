"""DSP protocol error model shared by the catalogue and the connector."""

from typing import Any, Literal, NamedTuple

from httk.serve.jsondata import JsonValue

from mc_server.profiles import DSP_VERSION

type ErrorKind = Literal["catalog", "negotiation", "transfer"]

type ProcessKind = Literal["negotiation", "transfer"]
"""The DSP areas whose endpoints address stateful processes."""

DSP_CONTEXT = "https://w3id.org/dspace/2025/1/context.jsonld"
"""Protected official DSP JSON-LD context required by the 2025-1 schemas."""


class DspProtocolError(Exception):
    """Represent a protocol failure that an HTTP adapter can serialize directly.

    :param kind: DSP area whose official error document must be emitted.
    :param status_code: HTTP status suitable for the adapter response.
    :param detail: Fixed human-readable failure reason, server text that never
        carries a value taken from the request.
    :param code: Optional machine-readable DSP error code.
    :param provider_pid: Provider process identifier, when one is known.
    :param consumer_pid: Consumer process identifier, when one is known. The
        HTTP adapters emit the two identifiers only when they are those of the
        authenticated party's own addressed process (see
        [``protocol_error_document``][mc_server.dsp.errors.protocol_error_document]).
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
    """The DSP area of a request path, as [``classify_route``][mc_server.dsp.errors.classify_route] determines it.

    :ivar kind: DSP error kind of the route's area.
    :ivar provider_pid: For a process area, the segment after the area name,
        which the router binds as the provider process identifier; ``""`` when
        absent or outside a process area. It is used to look the process up,
        never echoed in a response.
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


def process_error_document(
    kind: ProcessKind, reason: str, code: str, provider_pid: str = "", consumer_pid: str = ""
) -> dict[str, JsonValue]:
    """Build a negotiation or transfer error document that echoes nothing from the request.

    ``providerPid`` and ``consumerPid`` may be only the identifiers stored on a
    process the authenticated party owns, which the server generated or that
    party chose itself; otherwise they are ``""``.

    :param kind: Process area.
    :param reason: Fixed human-readable failure reason.
    :param code: Machine-readable DSP error code.
    :param provider_pid: Stored ``providerPid`` of the party's own process, or ``""``.
    :param consumer_pid: Stored ``consumerPid`` of the party's own process, or ``""``.
    :return: Fresh error document.
    """
    return error_document(kind, reason, code=code, provider_pid=provider_pid, consumer_pid=consumer_pid)


def process_not_found(kind: ProcessKind) -> DspProtocolError:
    """Return the one uniform not-found error of a negotiation or transfer endpoint.

    The same error answers, for an authenticated party, an unknown process, a
    process owned by another party, an unknown or foreign agreement, and an
    unrouted path under a process area, so none of these cases can be told
    apart. It depends only on the area: ``providerPid`` and ``consumerPid`` are
    both ``""``.

    :param kind: Process area.
    :return: 404 ``not-found`` error with a fixed reason and empty process identifiers.
    """
    return DspProtocolError(kind, 404, "not found", code="not-found", provider_pid="", consumer_pid="")


def authentication_failed(kind: ProcessKind, *, status_code: int, code: str, reason: str) -> DspProtocolError:
    """Return the error of a negotiation or transfer request that authenticates no party.

    Like [``process_not_found``][mc_server.dsp.errors.process_not_found], it
    depends only on the area and the authenticator's answer, so it reveals
    nothing about whether the process exists, and its process identifiers are ``""``.

    :param kind: Process area.
    :param status_code: ``401``, or ``400`` for a malformed request.
    :param code: Authenticator's error code.
    :param reason: Authenticator's reason.
    :return: Error with empty process identifiers.
    """
    return DspProtocolError(kind, status_code, reason, code=code, provider_pid="", consumer_pid="")


BODY_TOO_LARGE = "request body exceeds the size limit"
"""Fixed reason of a request body over the ``request_body_bytes`` limit."""

_CONTENT_TYPE_REASON = "Content-Type must be application/json"
_MALFORMED_REASON = "the request is malformed or does not conform to the operation's contract"
_BODY_REASONS = frozenset(
    {
        "request body nests deeper than the limit",
        "request body must not contain non-finite numbers",
        "request body must not contain unpaired surrogates",
    }
)
"""The request-body boundary reasons that are passed on as the error reason.

These are the fixed texts with which *httk-serve*'s OpenAPI adapter reports a
body breaking the ``json_depth`` limit or its strict JSON rules. A detail is
used only when it equals one of them, so nothing else of the adapter's text,
and nothing of the request, reaches a response.
"""


def schema_error(
    operation_id: str, *, status: int = 400, json_content_type: bool = True, detail: str = ""
) -> DspProtocolError:
    """Convert an adapter request failure into an official protocol error with a fixed reason.

    The reason comes from a closed table: ``413`` is a body over the size
    limit; a body too deeply nested, or holding a non-finite number or a lone
    surrogate, keeps the adapter's ``detail`` naming that rule, when it is one
    of those fixed texts; otherwise a body operation's ``Content-Type`` that is
    not ``application/json`` is named as such, and any other failure gets one
    generic reason. The error carries no process identifiers; the HTTP adapter
    fills in those of the party's own addressed process, if any.

    :param operation_id: Contract operation id, which selects the DSP area.
    :param status: The adapter's status: ``413`` for an oversized body,
        otherwise treated as ``400``.
    :param json_content_type: Whether the request's ``Content-Type`` is
        ``application/json``, or the operation takes no body.
    :param detail: The adapter's failure detail, used only when it is one of
        the fixed body-boundary reasons.
    :return: ``invalid-message`` error with status ``413`` or ``400``.
    """
    kind = error_kind(operation_id)
    if status == 413:
        return DspProtocolError(kind, 413, BODY_TOO_LARGE, code="invalid-message")
    if detail in _BODY_REASONS:
        return DspProtocolError(kind, 400, detail, code="invalid-message")
    reason = _MALFORMED_REASON if json_content_type else _CONTENT_TYPE_REASON
    return DspProtocolError(kind, 400, reason, code="invalid-message")


def protocol_error_document(error: DspProtocolError, own_process: tuple[str, str] = ("", "")) -> dict[str, Any]:
    """Serialize an error, holding in a process area no process identifier but the party's own.

    ``providerPid`` and ``consumerPid`` are the values stored on the process
    that the request addresses and that the authenticated party owns, or ``""``:
    an identifier the error carries that is not that process's, such as the
    empty ones of the uniform not-found error, becomes ``""``, so nothing taken
    from the request is ever echoed. Catalogue errors carry neither.

    :param error: Raised protocol error.
    :param own_process: Stored ``providerPid`` and ``consumerPid`` of the party's
        own addressed process, or two empty strings.
    :return: Fresh error document.
    """
    document = error.as_document()
    if error.kind in {"negotiation", "transfer"}:
        for field_name, own in zip(("providerPid", "consumerPid"), own_process, strict=True):
            value = document.get(field_name)
            document[field_name] = own if value is None or value == own else ""
    return document


__all__ = [
    "BODY_TOO_LARGE",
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
