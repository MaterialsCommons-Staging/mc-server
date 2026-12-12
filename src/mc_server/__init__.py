"""Materials Commons tiers server.

The tiers are separate packages: [``mc_server.tier0``][mc_server.tier0] (static-capable DCAT-AP
``GET`` catalogue and well-known discovery), [``mc_server.tier1``][mc_server.tier1] (the DSP
catalogue endpoint) and [``mc_server.tier2``][mc_server.tier2] (the DSP provider: the Tier 1
catalogue plus contract negotiation and transfer, bound to authenticated
consumers). [``mc_server.anonymous_session``][mc_server.anonymous_session] issues the anonymous-session
tokens with which the prototype authenticates those consumers; the server
knows nothing about it, and a startup file connects the two. [``create_app``][mc_server.server.create_app]
and [``serve``][mc_server.server.serve], also importable from ``mc_server``,
compose and run what a [``Deployment``][mc_server.server.Deployment] describes:
the selected tiers over the publications of an httk store.
"""

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .server import CatalogueDescription, Deployment, Endpoint, Tier2Description, create_app, serve

_SERVER_NAMES = frozenset({"CatalogueDescription", "Deployment", "Endpoint", "Tier2Description", "create_app", "serve"})


def __getattr__(name: str) -> object:
    """Import the composition names of [``mc_server.server``][mc_server.server] on first use.

    Importing a tier thereby loads no other tier.

    :param name: Attribute name looked up on the package.
    :return: The requested attribute.
    :raises AttributeError: If the package has no such attribute.
    """
    if name in _SERVER_NAMES:
        from . import server

        return getattr(server, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


__all__ = ["CatalogueDescription", "Deployment", "Endpoint", "Tier2Description", "create_app", "serve"]
