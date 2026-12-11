"""Anonymous sessions: stateless bearer tokens for parties with no prior relationship.

A client obtains a token with ``POST`` at the session endpoint, whose OpenAPI
contract and JSON Schemas ship with the package, and presents it
as ``Authorization: Bearer <token>``. The token proves continuity of one
anonymous session and nothing else: whoever holds it is that session. This
package knows nothing about DSP; a DSP provider consumes it only through the
structural authenticator interface it expects.
"""

from .api import create_anonymous_session_app, session_contract
from .tokens import (
    ANONYMOUS_SESSION_PROTOCOL,
    ANONYMOUS_SESSION_VERSION,
    AnonymousSessions,
    SessionChallenge,
    SessionIdentity,
)

__all__ = [
    "ANONYMOUS_SESSION_PROTOCOL",
    "ANONYMOUS_SESSION_VERSION",
    "AnonymousSessions",
    "SessionChallenge",
    "SessionIdentity",
    "create_anonymous_session_app",
    "session_contract",
]
