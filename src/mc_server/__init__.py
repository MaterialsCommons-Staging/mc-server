"""Materials Commons tiers server.

Each tier is a separate package that builds applications of its own:
[``mc_server.tier0``][mc_server.tier0] (static-capable DCAT-AP ``GET``
catalogue and well-known discovery), [``mc_server.tier1``][mc_server.tier1]
(the DSP catalogue endpoint and its discovery) and
[``mc_server.tier2``][mc_server.tier2] (the DSP provider: a catalogue plus
contract negotiation and transfer, bound to authenticated consumers, its
discovery and its data plane).
[``mc_server.anonymous_session``][mc_server.anonymous_session] issues the
anonymous-session tokens with which the prototype authenticates those
consumers, and [``mc_server.origin``][mc_server.origin] combines the
applications that answer fixed paths of the origin.

A startup file chooses which applications to build and where to mount them,
and composes them with *httk-serve*'s ``compose_asgi_apps``; see
``startup_prototype.py``.
"""
