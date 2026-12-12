"""Anonymous sessions: stateless bearer tokens for parties with no prior relationship.

A client finds the token endpoint through the well-known document
``/.well-known/mc-anonymous-session-version``, obtains a token with ``POST``
at the token endpoint it lists (``/mc-anonymous-session/`` in the prototype), and presents it
as ``Authorization: Bearer <token>``. The token proves continuity of one
anonymous session and nothing else: whoever holds it is that session. This
package knows nothing about DSP; a DSP provider consumes it only through the
structural authenticator interface it expects. A composing server mounts the
token endpoint
([``create_anonymous_session_app``][mc_server.anonymous_session.api.create_anonymous_session_app])
where it chooses, and its discovery
([``create_anonymous_session_discovery_app``][mc_server.anonymous_session.api.create_anonymous_session_discovery_app])
at ``/.well-known``.
The OpenAPI contract and JSON Schemas ship with the package.
"""

from .api import (
    SESSION_DISCOVERY_PATH,
    create_anonymous_session_app,
    create_anonymous_session_discovery_app,
    session_contract,
    session_error_response,
)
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
    "SESSION_DISCOVERY_PATH",
    "AnonymousSessions",
    "SessionChallenge",
    "SessionIdentity",
    "create_anonymous_session_app",
    "create_anonymous_session_discovery_app",
    "session_contract",
    "session_error_response",
]
