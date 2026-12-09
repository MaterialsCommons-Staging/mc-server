"""The consumer-authentication interface a Tier 2 provider binds its processes to."""

from collections.abc import Mapping
from typing import Protocol

from httk.serve.jsondata import JsonValue


class ConsumerAuthenticator(Protocol):
    """Authenticate the party behind a DSP request from its ``Authorization`` value.

    DSP leaves the semantics of authorization tokens outside the specification.
    The provider binds every negotiation, agreement and transfer to the party
    identifier returned here, and answers ``404`` whenever a request needs one
    and none is returned. The interface is structural: an authenticator need not
    import or subclass anything from :mod:`mc_server.tier2`.
    """

    @property
    def auth(self) -> Mapping[str, JsonValue]:
        """Return the DSP version-discovery ``auth`` object describing the protocol."""
        ...

    def authenticate(self, authorization: str | None) -> str | None:
        """Return the party identifier an ``Authorization`` value authenticates.

        :param authorization: Header value, or ``None`` when the request has none.
        :return: Non-empty party identifier, or ``None`` when the value
            authenticates nobody.
        """
        ...


__all__ = ["ConsumerAuthenticator"]
