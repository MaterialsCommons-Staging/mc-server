"""Materials Commons tiers server.

A publication store ([``mc_server.publications``][mc_server.publications])
holds the datasets, the services and the catalogues served, and each tier is a
separate package whose factories take the store and build applications of
their own, serving its catalogue through
[``mc_server.catalogue``][mc_server.catalogue]:
[``mc_server.tier0``][mc_server.tier0] (the DCAT-AP ``GET``
catalogue and well-known discovery), [``mc_server.tier1``][mc_server.tier1]
(the DSP catalogue endpoint and its discovery) and
[``mc_server.tier2``][mc_server.tier2] (the DSP provider: a catalogue plus
contract negotiation and transfer, bound to authenticated consumers, its
discovery and its data plane).
[``mc_server.anonymous_session``][mc_server.anonymous_session] issues the
anonymous-session tokens with which the prototype authenticates those
consumers, and [``mc_server.well_known``][mc_server.well_known] combines
the applications that answer well-known documents under one ``/.well-known``
mount.

A startup file chooses which applications to build, mounts each where the
store says it is served, and composes them with *httk-serve*'s
``compose_asgi_apps``; see ``startup_prototype.py``.
"""
