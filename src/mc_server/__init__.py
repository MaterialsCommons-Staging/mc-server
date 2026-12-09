"""Materials Commons tiers prototype server.

The tiers are separate packages: [``mc_server.tier0``][mc_server.tier0] (static-capable DCAT-AP
``GET`` catalogue and well-known discovery), [``mc_server.tier1``][mc_server.tier1] (the DSP
catalogue endpoint) and [``mc_server.tier2``][mc_server.tier2] (the DSP provider: the Tier 1
catalogue plus contract negotiation and transfer, bound to authenticated
consumers). [``mc_server.anonymous_session``][mc_server.anonymous_session] issues the anonymous-session
tokens that authenticate those consumers. [``create_app``][mc_server.server.create_app],
also importable as ``mc_server.create_app``, composes the files, Tier 0, the
session endpoint at ``/dsp/session``, and a Tier 2 provider at ``/dsp``.
"""

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .server import create_app


def __getattr__(name: str) -> object:
    """Import [``create_app``][mc_server.server.create_app] on first use, so importing a tier loads no other tier.

    :param name: Attribute name looked up on the package.
    :return: The requested attribute.
    :raises AttributeError: If the package has no such attribute.
    """
    if name == "create_app":
        from .server import create_app

        return create_app
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


__all__ = ["create_app"]
