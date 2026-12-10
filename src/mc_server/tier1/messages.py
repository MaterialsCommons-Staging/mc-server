"""Generic DSP message validators shared by the catalogue and the connector."""

import math
import re
from collections.abc import Mapping
from typing import Any, TypeGuard

from httk.serve.jsondata import JsonValue

from .errors import DSP_CONTEXT, DspProtocolError, ErrorKind

BODY_TOO_DEEP = "request body nests deeper than the limit"
"""Fixed reason of a request body nested deeper than the ``json_depth`` limit."""

_BODY_NON_FINITE = "request body must not contain non-finite numbers"
_BODY_SURROGATE = "request body must not contain unpaired surrogates"

_VISIBLE_ASCII = re.compile(r"[\x21-\x7e]+")
"""One or more visible ASCII characters, ``!`` (U+0021) through ``~`` (U+007E)."""

_CONTAINERS = (dict, list)
_SMALL = 8
"""Containers up to this size are scanned directly, larger ones are first classified by member type."""


def is_visible_ascii_identifier(value: object, max_length: int) -> TypeGuard[str]:
    """Report whether a value is a bounded, non-empty visible-ASCII identifier.

    The rule admits only strings of 1 to ``max_length`` characters drawn from
    the printable ASCII range ``!`` (U+0021) through ``~`` (U+007E): no
    whitespace, no control characters and no non-ASCII code points. The length
    is checked before the content, so an oversized value costs no pattern scan.

    :param value: Value to check, of any type.
    :param max_length: Largest admitted length, in characters.
    :return: Whether ``value`` is such an identifier.
    """
    return (
        isinstance(value, str)
        and 0 < len(value) <= max_length
        and value.isascii()
        and _VISIBLE_ASCII.fullmatch(value) is not None
    )


def _encodable(text: str) -> bool:
    """Report whether a string holds no lone surrogate, at C speed."""
    try:
        text.encode("utf-8")
    except UnicodeEncodeError:
        return False
    return True


def _json_document_problem(document: object, max_depth: int) -> str | None:
    """Return the fixed reason a parsed JSON document breaks the boundary rules, or ``None``.

    The walk is iterative and breadth-first, one nesting level at a time, so it
    cannot exhaust the interpreter stack. A top-level object or array is at
    depth 1. Each container's member types are classified with C-level builtins
    first, so arrays and objects of scalars cost no per-member Python work
    beyond that classification. Every string and key is checked for lone
    surrogates in one encoding pass, and every float for finiteness.
    """
    texts: list[str] = []
    floats: list[float] = []
    level: list[Any] = [document] if type(document) in _CONTAINERS and document else []
    if type(document) is str:
        texts.append(document)
    elif type(document) is float:
        floats.append(document)
    depth = 1
    while level:
        deeper: list[Any] = []
        for value in level:
            if type(value) is dict:
                texts.extend(value)
                members: Any = value.values()
            else:
                members = value
            if len(members) > _SMALL:
                kinds = set(map(type, members))
                if str in kinds:
                    texts.extend([member for member in members if type(member) is str])
                if float in kinds:
                    floats.extend([member for member in members if type(member) is float])
                if dict in kinds or list in kinds:
                    if depth >= max_depth:
                        return BODY_TOO_DEEP
                    deeper.extend([member for member in members if type(member) in _CONTAINERS and member])
                continue
            for member in members:
                kind = type(member)
                if kind is dict or kind is list:
                    if depth >= max_depth:
                        return BODY_TOO_DEEP
                    if member:
                        deeper.append(member)
                elif kind is str:
                    texts.append(member)
                elif kind is float:
                    floats.append(member)
        level = deeper
        depth += 1
    if not all(map(math.isfinite, floats)):
        return _BODY_NON_FINITE
    if not _encodable("".join(texts)):
        return _BODY_SURROGATE
    return None


def check_json_body(body: object, kind: ErrorKind, max_depth: int) -> None:
    """Enforce the JSON boundary on a parsed request body before any handler reads it.

    The OpenAPI adapter of *httk-serve* 2.1.5 parses request bodies without a
    nesting bound and admits numbers that overflow to infinity and lone
    surrogate escapes; this check closes those gaps for mc-server's own
    handlers. Every failure is a ``400`` ``invalid-message`` error with a fixed
    reason that carries nothing of the body.

    :param body: Parsed JSON request body, or ``None`` for a bodyless operation.
    :param kind: DSP area whose error document is raised.
    :param max_depth: Deepest accepted nesting of arrays and objects (the
        ``json_depth`` limit).
    :raises DspProtocolError: If the body nests deeper than ``max_depth``, holds a
        non-finite number, or holds a lone surrogate in a string or key.
    """
    if body is None:
        return
    reason = _json_document_problem(body, max_depth)
    if reason is not None:
        raise DspProtocolError(kind, 400, reason, code="invalid-message")


def dsp_context() -> list[JsonValue]:
    """Return a fresh official DSP context array for a response document."""
    return [DSP_CONTEXT]


def message_object(message: object, kind: ErrorKind) -> dict[str, object]:
    """Copy a plain protocol message or raise a classified bad-request error."""
    if not isinstance(message, dict):
        raise DspProtocolError(kind, 400, "message must be a JSON object", code="invalid-message")
    if any(not isinstance(key, str) for key in message):
        raise DspProtocolError(kind, 400, "message object keys must be strings", code="invalid-message")
    return dict(message)


def validate_common_message(message: Mapping[str, object], type_name: str, kind: ErrorKind) -> None:
    """Validate the official protected context and concrete DSP message type."""
    context = message.get("@context")
    if not isinstance(context, list) or DSP_CONTEXT not in context:
        raise DspProtocolError(
            kind,
            400,
            "@context must include the official DSP context",
            code="invalid-context",
        )
    if message.get("@type") != type_name:
        raise DspProtocolError(kind, 400, f"@type must be {type_name}", code="invalid-message")


__all__ = [
    "BODY_TOO_DEEP",
    "check_json_body",
    "dsp_context",
    "is_visible_ascii_identifier",
    "message_object",
    "validate_common_message",
]
