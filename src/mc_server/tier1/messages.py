"""Generic DSP message validators shared by the catalogue and the connector."""

from collections.abc import Mapping

from httk.serve.jsondata import JsonValue

from .errors import DSP_CONTEXT, DspProtocolError, ErrorKind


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
    "message_object",
    "validate_common_message",
]
