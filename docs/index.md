# *mc-server*

!!! warning "Prototype"

    This is prototype software and not yet fit for production use.

*mc-server* is a prototype server, in Python, for the Materials Commons
tiers: the publication levels of the Materials Commons data space. Tier 0 is a
static DCAT-AP catalogue with well-known discovery, Tier 1 is a catalogue
endpoint (the DSP catalogue schema and catalogue interaction, with pagination
and DCAT-AP on request by profile, but no negotiation or transfer), and Tier 2
is the required DSP feature set. The specifications live in the
[`mc-dsp-tiers`](https://github.com/MaterialsCommons-Staging/mc-dsp-tiers/)
repository; this server follows the branch `docs/tier-model-after-2026-11-06`.

## Packages

- `mc_server.tier0`: the DCAT-AP `GET` catalogue application (static-capable)
  and the `/.well-known/mc-dcat-ap` discovery document.
- `mc_server.tier1`: the catalogue endpoint: version discovery, the paginated
  catalogue request and the dataset request, with the DCAT-AP representation
  selected by an `Accept` profile parameter. `create_tier1_app` serves it
  standalone; a standalone Tier 1 makes no DSP conformance claim and has no
  negotiation or transfer routes.
- `mc_server.tier2`: the DSP provider: a catalogue plus contract negotiation
  and the transfer process (`MCDSPProvider`, `create_dsp_app`). Every
  negotiation, agreement and transfer is bound to the consumer party that an
  authenticator (`mc_server.tier2.authentication.ConsumerAuthenticator`, a
  structural interface) identifies
  from the request's `Authorization` header, so the provider's own access
  service claims DSP conformance (Tier 1 Section 8.6). The catalogue is always
  split (Tier 1 Section 6): the provider's catalogue also holds datasets beyond
  Tier 1 (here, one without a direct download, obtained through another DSP
  connector), and the Tier 1-conforming subset is served as a separate Tier 1
  catalogue listed under a second version entry with its own path; that Tier 1
  catalogue makes no DSP claim. Both catalogues offer DCAT-AP by `Accept`
  profile; in the provider's catalogue a distribution beyond Tier 1 has no
  `dcat:downloadURL`, and the Tier 0 companion of the Tier 1 catalogue is not
  listed.
- `mc_server.anonymous_session`: stateless anonymous-session bearer tokens and
  the endpoint that issues them (`AnonymousSessions`,
  `create_anonymous_session_app`). It knows nothing about DSP; the composed
  server hands it to the provider as its authenticator.

Dependencies run one way: `tier2` → `tier1` → `tier0`. `tier1` never imports
`tier2`, and `tier2` serves the `tier1` catalogue code itself rather than a copy.
`tier2` and `anonymous_session` never import each other.

[`mc_server.create_app`][mc_server.server.create_app] composes the tiers you
select over the publications of an httk store (see
[Setting up a server](setup.md)). The prototype deployment,
`startup_prototype.py`, serves all three tiers over a store of four example
datasets: the two public data files under
`/files`, the provider's own data plane under `/data`, and two roots, each
answering version discovery at `<root>/.well-known/dspace-version` for one
service with its own `serviceId`:

- the DSP connector root `/dsp`: the Tier 2 provider, at version path
  `/2025-1` (so its endpoints are under `/dsp/2025-1`), whose catalogue holds
  all four example datasets (the third is held at a partner's DSP connector
  and the fourth is obtained only through this provider's connector, so both
  are beyond Tier 1), and whose entry advertises the anonymous-session
  protocol in `auth`; and
- the Tier 1 root `/mc-tier1`: the Tier 1 catalogue of the other two, at
  version path `/2025-1`, with no `auth`. Tier 1 makes no DSP conformance
  claim, so its root lies outside the DSP connector's.

The anonymous-session endpoint is at `/dsp/session`, the complete Tier 1
catalogue under the DCAT-AP context is at `/mc-dcat-ap/prototype/` as the
Tier 0 companion, and Tier 0 discovery at the origin root points at
`/mc-tier1/.well-known/dspace-version`.

The origin root also answers version discovery,
`/.well-known/dspace-version`, since DSP says the endpoint SHOULD follow RFC
8615, which places well-known URIs at the origin root. It lists both services,
the provider first, with paths relative to the origin (`/dsp/2025-1` and
`/mc-tier1/2025-1`), so every service's endpoints are the same whichever root
a client starts from.

DSP fixes only paths relative to a root that the deployment chooses: the version
discovery `<root>/.well-known/dspace-version`, and each service's endpoints
below `<root>` plus its version `path`. The Tier 1 specification likewise
prescribes no path. `/dsp` is this server's DSP connector, which a future Tier
3 would extend in place rather than add beside it. The session endpoint
`<root>/session` lies outside these paths and is a convention of this
prototype.

## Errors and catalogue changes

Requests under `/dsp` and `/mc-tier1` that reach no operation answer with
`application/json` DSP error documents: `404` for an unrouted path (trailing-slash
variants included, without redirects), `405` with `Allow` for an unsupported
method (`Allow: POST` on `/negotiations/request` and `/transfers/request`), and
`500` with no detail for an unexpected failure. A path under either root whose
decoded form contains a control character (C0 or DEL) answers the same `404`
before routing.

The catalogue is read live. Every transfer start, including a resume, carries
the current access URL of the distribution this connector serves for the
agreement's dataset, and is refused (`invalid-agreement`, nothing sent) once the
dataset is withdrawn, moved to another connector or no longer offered in the
transfer's format. A provider about to send an agreement for a dataset that is
no longer offered here terminates the negotiation instead (`invalid-offer`).

## Further pages

- [Setting up a server](setup.md): running it, its configuration, and adding
  your own datasets.
- [Anonymous sessions](sessions.md): how consumers authenticate negotiations
  and transfers, session expiry, and the deliberate departures from the Tier 1
  text.
- [Negotiated-access dataset](data-plane.md): the provider's own data plane and
  its per-transfer credentials.
- [Untrusted input](untrusted-input.md): limits, the request boundary, callback
  admission and delivery, and retention.
- [Eclipse DSP TCK](tck.md): validating the Tier 2 provider with the Eclipse
  DSP Technology Compatibility Kit.
- [Development](development.md): tests, linting and the documentation build.
- [API reference](reference/index.md): the `mc_server` package.
