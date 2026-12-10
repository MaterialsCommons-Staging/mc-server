"""Configurable limits of the composed server and its tiers.

One dict-type structure, [``Limits``][mc_server.limits.Limits], carries every
limit. It is passed once, as ``create_app(..., limits=...)``, which resolves it
against [``DEFAULT_LIMITS``][mc_server.limits.DEFAULT_LIMITS] and hands the
result to the request boundary, the Tier 1 catalogue application and the Tier 2
provider. Omitted keys keep their defaults, which are generous for DSP traffic:
DSP messages are a few kilobytes and fewer than ten levels deep. The keys and
defaults are those of *httk-serve*'s DSP limits, kept as a separate copy here.
"""

from collections.abc import Mapping
from types import MappingProxyType
from typing import TypedDict


class Limits(TypedDict, total=False):
    """Limits of the composed server, its Tier 1 catalogue and its Tier 2 provider.

    Every key is optional; an omitted key takes its value from
    [``DEFAULT_LIMITS``][mc_server.limits.DEFAULT_LIMITS]. Every value must be a
    positive ``int``.

    ``request_body_bytes``
        Largest accepted request body, in bytes, whether declared by
        ``Content-Length`` or received in chunks; a larger body answers ``413``.
    ``json_depth``
        Deepest accepted nesting of JSON arrays and objects in a DSP request
        body, a top-level object or array being depth 1; a deeper document
        answers ``400``.
    ``identifier_length``
        Most characters of a consumer-supplied identifier (``consumerPid``,
        ``agreementId``). The party identifier an authenticator returns has a
        fixed bound of 4096 characters instead.
    ``url_length``
        Most characters of a consumer-supplied ``callbackAddress``.
    ``callback_concurrency``
        Automatic callbacks the connector's scheduler delivers at once, and
        concurrent callback deliveries of the default callback sender. At most
        half of them (at least one) deliver terminations the connector makes
        on its own.
    ``callback_concurrency_per_host``
        Automatic callbacks the connector's scheduler delivers at once to one
        callback host.
    ``processes_per_party``
        Retained negotiation and transfer processes of one party, in any state,
        terminal and finalized ones included until they are evicted; a request
        creating one more answers ``429 too-many-processes``.
    ``processes``
        Retained negotiation and transfer processes in total; a request
        creating one more answers ``429 too-many-processes``.
    ``pending_callbacks_per_party``
        Automatic callbacks of one party admitted and not yet delivered; a
        request that would schedule one more answers ``429 too-many-callbacks``.
        Separately, the terminations of one expired party's processes pending
        at once.
    ``pending_callbacks``
        Automatic callbacks admitted and not yet delivered in total; a request
        that would schedule one more answers ``429 too-many-callbacks``.
        Separately, the terminations of expired parties' processes pending at
        once. The terminations the connector sends after a failed callback are
        counted with the latter but never refused, and never count against
        the former.
    ``terminal_retention_seconds``
        Seconds a terminated or completed process is retained after it became terminal.
    ``agreement_retention_seconds``
        Seconds a finalized negotiation and its agreement are retained after
        finalization for a party that never expires; for a party that expires,
        they are retained until it has expired.
    ``expired_party_grace_seconds``
        Seconds every record of an expired party is retained after its expiry.

    See [``evict_records``][mc_server.tier2.connector.service.ConnectorService.evict_records]
    for the exact eviction rules.
    """

    request_body_bytes: int
    json_depth: int
    identifier_length: int
    url_length: int
    processes_per_party: int
    processes: int
    pending_callbacks_per_party: int
    pending_callbacks: int
    callback_concurrency: int
    callback_concurrency_per_host: int
    terminal_retention_seconds: int
    agreement_retention_seconds: int
    expired_party_grace_seconds: int


DEFAULT_LIMITS: Mapping[str, int] = MappingProxyType(
    {
        "request_body_bytes": 1024 * 1024,
        "json_depth": 64,
        "identifier_length": 1024,
        "url_length": 2048,
        "processes_per_party": 1000,
        "processes": 100_000,
        "pending_callbacks_per_party": 16,
        "pending_callbacks": 1024,
        "callback_concurrency": 32,
        "callback_concurrency_per_host": 4,
        "terminal_retention_seconds": 7 * 24 * 3600,
        "agreement_retention_seconds": 30 * 24 * 3600,
        "expired_party_grace_seconds": 3600,
    }
)
"""Default [``Limits``][mc_server.limits.Limits].

A 1 MiB request body, JSON nesting depth 64, identifiers of at most 1024 and
callback addresses of at most 2048 characters, 32 concurrent callback
deliveries and 4 per host, 1000 processes per party and 100 000 in total, 16
pending callbacks per party and 1024 in total, 7 days' retention of terminal
processes, 30 days' retention of agreements and a 1 hour grace period for
expired parties.
"""


def resolve_limits(limits: Mapping[str, object] | None) -> Mapping[str, int]:
    """Merge caller-supplied limits onto [``DEFAULT_LIMITS``][mc_server.limits.DEFAULT_LIMITS].

    An already resolved mapping resolves to an equal one, so passing the result
    on to another constructor is harmless.

    :param limits: Partial limits such as a [``Limits``][mc_server.limits.Limits],
        or ``None`` to use the defaults alone.
    :return: A read-only mapping holding every key of the defaults.
    :raises TypeError: If ``limits`` is not a mapping, or a value is not an
        ``int`` (``bool`` included).
    :raises ValueError: If ``limits`` names an unknown key, or a value is not positive.
    """
    resolved = dict(DEFAULT_LIMITS)
    if limits is None:
        return MappingProxyType(resolved)
    if not isinstance(limits, Mapping):
        raise TypeError("limits must be a mapping of limit names to integers")
    for key, value in limits.items():
        if key not in DEFAULT_LIMITS:
            raise ValueError(f"unknown limit {key!r}; known limits are {sorted(DEFAULT_LIMITS)}")
        if type(value) is not int:
            raise TypeError(f"limit {key!r} must be an int")
        if value <= 0:
            raise ValueError(f"limit {key!r} must be positive")
        resolved[key] = value
    return MappingProxyType(resolved)


__all__ = ["DEFAULT_LIMITS", "Limits", "resolve_limits"]
