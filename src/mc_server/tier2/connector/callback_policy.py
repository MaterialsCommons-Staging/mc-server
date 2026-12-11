"""Admission policy for consumer-supplied callback addresses, checked before anything is stored.

This is mc-server's own copy of the address policy of *httk-serve*'s hardened
webhook client (an explicit table of rejected networks with embedded-IPv4
extraction, and the strict URL parse its poster applies before each delivery),
so that it holds on the released *httk-serve* 2.1.5 too. It checks only the
URL: a host name that resolves to a rejected address is refused when the
callback poster resolves it at delivery time, under the poster's own policy.
"""

import ipaddress
import re
from urllib.parse import urlsplit

_REJECTED_NETWORKS: tuple[ipaddress.IPv4Network | ipaddress.IPv6Network, ...] = tuple(
    ipaddress.ip_network(network)
    for network in (
        # IPv4: "this network", private, shared, loopback, link-local, protocol
        # assignments, documentation, 6to4 relay anycast, benchmarking,
        # multicast, and reserved (including the limited broadcast address).
        "0.0.0.0/8",
        "10.0.0.0/8",
        "100.64.0.0/10",
        "127.0.0.0/8",
        "169.254.0.0/16",
        "172.16.0.0/12",
        "192.0.0.0/24",
        "192.0.2.0/24",
        "192.88.99.0/24",
        "192.168.0.0/16",
        "198.18.0.0/15",
        "198.51.100.0/24",
        "203.0.113.0/24",
        "224.0.0.0/4",
        "240.0.0.0/4",
        # IPv6: unspecified, loopback, IPv4-compatible, IPv4-mapped,
        # IPv4-translated, NAT64 (well-known and local-use), discard-only,
        # IETF protocol assignments (including Teredo), benchmarking, ORCHID,
        # documentation, 6to4, SRv6 SIDs, unique-local, link-local,
        # deprecated site-local, and multicast.
        "::/128",
        "::1/128",
        "::/96",
        "::ffff:0:0/96",
        "::ffff:0:0:0/96",
        "64:ff9b::/96",
        "64:ff9b:1::/48",
        "100::/64",
        "2001::/32",
        "2001:2::/48",
        "2001:10::/28",
        "2001:20::/28",
        "2001:db8::/32",
        "2002::/16",
        "3fff::/20",
        "5f00::/16",
        "fc00::/7",
        "fe80::/10",
        "fec0::/10",
        "ff00::/8",
    )
)
"""Networks a callback must never reach, independent of the interpreter's ``is_global`` tables."""

_EMBEDDING_NETWORKS: tuple[ipaddress.IPv6Network, ...] = tuple(
    ipaddress.IPv6Network(network) for network in ("::/96", "::ffff:0:0/96", "::ffff:0:0:0/96", "64:ff9b::/96")
)
"""IPv6 prefixes whose last 32 bits carry an IPv4 address."""

_LOCAL_NAT64_NETWORK = ipaddress.IPv6Network("64:ff9b:1::/48")
"""The RFC 8215 local-use NAT64 prefix, whose /48 layout (RFC 6052) splits the IPv4 address around bits 64-71."""

_NUMERIC_HOST_LABEL = re.compile(r"[0-9]+|0x[0-9a-f]*", re.ASCII)
"""A lowercase host label that the C library's ``inet_aton`` may read as part of an IPv4 address."""


class CallbackAddressRejected(ValueError):
    """Report that a callback URL is not admissible; the message is fixed text that never repeats the URL."""


def _embedded_ipv4(address: ipaddress.IPv6Address) -> tuple[ipaddress.IPv4Address, ...]:
    """Return the IPv4 addresses an IPv6 address carries by a standard embedding.

    Covers IPv4-compatible, IPv4-mapped, IPv4-translated and well-known-prefix
    NAT64 addresses (the last 32 bits), local-use NAT64 ``64:ff9b:1::/48``
    (the RFC 6052 /48 layout: bits 48 to 63 and 72 to 87, skipping the
    ``u`` octet), 6to4 (bits 16 to 48), and Teredo (server and client). The
    extraction is defence in depth: every one of these prefixes, 6to4's
    ``2002::/16`` and Teredo's ``2001::/32`` included, is itself in the
    rejected table.
    """
    embedded: list[ipaddress.IPv4Address] = []
    value = int(address)
    if any(address in network for network in _EMBEDDING_NETWORKS):
        embedded.append(ipaddress.IPv4Address(value & 0xFFFFFFFF))
    if address in _LOCAL_NAT64_NETWORK:
        embedded.append(ipaddress.IPv4Address((((value >> 64) & 0xFFFF) << 16) | ((value >> 40) & 0xFFFF)))
    if address.sixtofour is not None:
        embedded.append(address.sixtofour)
    if address.teredo is not None:
        embedded.extend(address.teredo)
    return tuple(embedded)


def is_public_unicast_address(address: str) -> bool:
    """Report whether a textual IP address may be the target of an outbound callback.

    The policy is an explicit table of rejected networks rather than the
    interpreter's ``is_global``, so it is the same on every supported Python
    version. Rejected are, for IPv4, ``0.0.0.0/8``, ``10.0.0.0/8``,
    ``100.64.0.0/10``, ``127.0.0.0/8``, ``169.254.0.0/16``, ``172.16.0.0/12``,
    ``192.0.0.0/24``, ``192.0.2.0/24``, ``192.88.99.0/24``, ``192.168.0.0/16``,
    ``198.18.0.0/15``, ``198.51.100.0/24``, ``203.0.113.0/24``, ``224.0.0.0/4``
    and ``240.0.0.0/4``; for IPv6, ``::/128``, ``::1/128``, ``::/96``,
    ``::ffff:0:0/96``, ``::ffff:0:0:0/96``, ``64:ff9b::/96``,
    ``64:ff9b:1::/48``, ``100::/64``, ``2001::/32``, ``2001:2::/48``,
    ``2001:10::/28``, ``2001:20::/28``, ``2001:db8::/32``, ``2002::/16``,
    ``3fff::/20``, ``5f00::/16``, ``fc00::/7``, ``fe80::/10``, ``fec0::/10``
    and ``ff00::/8``. An IPv4 address embedded in an IPv6 address (mapped,
    compatible, translated, NAT64, 6to4 or Teredo) is checked against the table
    too, and a scoped IPv6 address (``%zone``) is rejected.

    :param address: Textual IPv4 or IPv6 address, without brackets or port.
    :return: ``True`` only for a parseable, unscoped address outside every
        rejected network, including any IPv4 address it embeds.
    """
    if not isinstance(address, str):
        return False
    try:
        parsed = ipaddress.ip_address(address)
    except ValueError:
        return False
    candidates: list[ipaddress.IPv4Address | ipaddress.IPv6Address] = [parsed]
    if isinstance(parsed, ipaddress.IPv6Address):
        if parsed.scope_id is not None:
            return False
        candidates.extend(_embedded_ipv4(parsed))
    return not any(
        candidate.version == network.version and candidate in network
        for candidate in candidates
        for network in _REJECTED_NETWORKS
    )


def _local_host_name(hostname: str) -> bool:
    """Report whether a lowercase, non-literal URL host names the local host or is a numeric IPv4 shorthand."""
    try:
        ipaddress.ip_address(hostname)
    except ValueError:
        pass
    else:
        return False
    name = hostname.rstrip(".")
    if name == "localhost" or name.endswith(".localhost"):
        return True
    labels = [label for label in name.split(".") if label]
    return all(_NUMERIC_HOST_LABEL.fullmatch(label) for label in labels)


def _control_or_space(text: str) -> bool:
    """Report whether a string holds whitespace or a C0, DEL or C1 control character."""
    return any(character.isspace() or ord(character) < 32 or 127 <= ord(character) <= 159 for character in text)


def _parsed_host(url: str) -> str:
    """Parse a callback URL strictly, as [``check_callback_url``][mc_server.tier2.connector.callback_policy.check_callback_url] admits it, without the address policy.

    :param url: Untrusted callback URL.
    :return: The URL's host, lowercase and IDNA-encoded (or an address literal).
    :raises CallbackAddressRejected: If the URL is malformed; the message is
        fixed text that never repeats the URL.
    """
    if not isinstance(url, str) or _control_or_space(url) or any(character in '<>"{}|\\^`' for character in url):
        raise CallbackAddressRejected("callback URL is malformed")
    try:
        parsed = urlsplit(url)
        port = parsed.port
    except ValueError:
        raise CallbackAddressRejected("callback URL is malformed") from None
    if (
        parsed.scheme != "https"
        or not parsed.hostname
        or parsed.username is not None
        or parsed.password is not None
        or "?" in url
        or "#" in url
    ):
        raise CallbackAddressRejected("callback URL must be an absolute HTTPS URL without userinfo, query, or fragment")
    if parsed.netloc.endswith(":"):
        raise CallbackAddressRejected("callback URL port must not be empty")
    if port == 0:
        raise CallbackAddressRejected("callback URL port must be in 1..65535")
    try:
        hostname = parsed.hostname.encode("idna").decode("ascii")
        request_target = (parsed.path or "/").encode("ascii").decode("ascii")
    except UnicodeError:
        raise CallbackAddressRejected("callback URL host and path must be ASCII-compatible") from None
    if ":" in hostname:
        # Only a bracketed IPv6 literal holds ':' in the host; it must parse, unscoped.
        try:
            if ipaddress.IPv6Address(hostname).scope_id is not None:
                raise CallbackAddressRejected("callback URL host is malformed")
        except ValueError:
            raise CallbackAddressRejected("callback URL host is malformed") from None
    elif any(not (character.isalnum() or character in ".-") for character in hostname):
        raise CallbackAddressRejected("callback URL host is malformed")
    if _control_or_space(request_target):
        raise CallbackAddressRejected("callback URL path must not contain spaces or control characters")
    return hostname.lower()


def check_callback_url(url: str, *, allow_private_addresses: bool = False) -> None:
    """Admit a callback URL from untrusted input without resolving its host.

    Admitted is an absolute ``https`` URL with a host and no userinfo, no
    query or fragment (not even an empty ``?`` or ``#``), no empty port, a port
    in ``1..65535``, an IDNA-encodable host and an ASCII path without spaces or
    control characters. Unless ``allow_private_addresses`` is set it also
    refuses a host literal in a rejected network
    ([``is_public_unicast_address``][mc_server.tier2.connector.callback_policy.is_public_unicast_address]),
    ``localhost`` and names below it, and numeric IPv4 shorthands such as
    ``2130706433``, ``0x7f000001`` or ``127.1``. The function bounds no length;
    callers cap untrusted input first.

    :param url: Untrusted callback URL.
    :param allow_private_addresses: Skip the address and local-name policy, for
        loopback test fixtures and closed networks only.
    :raises CallbackAddressRejected: If the URL is not admissible; the message
        is fixed text that never repeats the URL.
    """
    hostname = _parsed_host(url)
    if allow_private_addresses:
        return
    try:
        ipaddress.ip_address(hostname)
    except ValueError:
        if _local_host_name(hostname):
            raise CallbackAddressRejected("callback URL host names the local host") from None
    else:
        if not is_public_unicast_address(hostname):
            raise CallbackAddressRejected("callback address must not target a private or reserved IP address")


def callback_host(url: str) -> str:
    """Return the key under which the connector's callback scheduler counts a URL's host for its per-host slots.

    The key is the canonicalized host of the strict parse of
    [``check_callback_url``][mc_server.tier2.connector.callback_policy.check_callback_url]:
    a lowercase IDNA name without trailing dots, or a canonical (compressed)
    IP address literal. That is also how *httk-serve*'s poster (2.1.6 and
    later) keys its own per-host slots, so ``example.org.`` and
    ``EXAMPLE.org`` share slots, as do two spellings of one IPv6 address. Two
    URLs share per-host slots exactly when their keys are equal. The address
    policy is not applied.

    :param url: Callback URL.
    :return: The host key.
    :raises CallbackAddressRejected: If the URL is not one the parse admits;
        the message is fixed text that never repeats the URL.
    """
    hostname = _parsed_host(url)
    try:
        return ipaddress.ip_address(hostname).compressed
    except ValueError:
        return hostname.rstrip(".")


__all__ = ["CallbackAddressRejected", "callback_host", "check_callback_url", "is_public_unicast_address"]
