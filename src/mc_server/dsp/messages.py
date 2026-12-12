"""Generic DSP message validators shared by the catalogue and the connector."""

import re
from collections.abc import Mapping
from typing import TypeGuard

from httk.serve.jsondata import JsonValue

from .errors import DSP_CONTEXT, DspProtocolError, ErrorKind

_VISIBLE_ASCII = re.compile(r"[\x21-\x7e]+")
"""One or more visible ASCII characters, ``!`` (U+0021) through ``~`` (U+007E)."""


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
    "dsp_context",
    "is_visible_ascii_identifier",
    "message_object",
    "validate_common_message",
]
