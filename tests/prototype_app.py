"""Compose the prototype deployment for the tests, without serving it."""

from typing import Any

from httk.serve.http import ServeApp
from startup_prototype import prototype_deployment

from mc_server import create_app
from mc_server.anonymous_session import AnonymousSessions


def create_prototype_app(
    public_base_url: str = "https://localhost:8000", *, sessions: AnonymousSessions | None = None, **options: Any
) -> ServeApp:
    """Return the prototype's application, with test options such as ``limits``.

    The Tier 2 provider shares the session issuer's clock, and the issuer is
    exposed as ``app.state.sessions`` so that tests can issue tokens.
    """
    sessions = sessions if sessions is not None else AnonymousSessions()
    options.setdefault("utc_clock", sessions.clock)
    app = create_app(prototype_deployment(public_base_url, sessions), **options)
    app.state.sessions = sessions
    return app
