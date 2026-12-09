"""The consumer-authentication interface a Tier 2 provider binds its processes to."""

from collections.abc import Mapping
from datetime import datetime
from typing import Protocol

from httk.serve.jsondata import JsonValue


class AuthenticatedParty(Protocol):
    """The party an ``Authorization`` value authenticates, and until when."""

    @property
    def party(self) -> str:
        """Return the non-empty party identifier."""
        ...

    @property
    def expires_at(self) -> datetime | None:
        """Return the aware time from which the party can no longer authenticate, or ``None`` for never.

        The value must be final for the party, not the expiry of one of several
        credentials: the provider records it on each process the party creates
        and terminates that process once it is reached.
        """
        ...


class ConsumerAuthenticator(Protocol):
    """Authenticate the party behind a DSP request from its ``Authorization`` value.

    DSP leaves the semantics of authorization tokens outside the specification.
    The provider binds every negotiation, agreement and transfer to the party
    identifier returned here, and answers ``404`` whenever a request needs one
    and none is returned. Once a party's authentication expires, the provider
    terminates its open processes, since the party can no longer reach them. The
    interface is structural: an authenticator need not import or subclass
    anything from :mod:`mc_server.tier2`.
    """

    @property
    def auth(self) -> Mapping[str, JsonValue]:
        """Return the DSP version-discovery ``auth`` object describing the protocol."""
        ...

    def authenticate(self, authorization: str | None) -> AuthenticatedParty | None:
        """Return the party an ``Authorization`` value authenticates.

        :param authorization: Header value, or ``None`` when the request has none.
        :return: The authenticated party, or ``None`` when the value
            authenticates nobody.
        """
        ...


__all__ = ["AuthenticatedParty", "ConsumerAuthenticator"]
