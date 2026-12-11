# *mc-dsp-server*

!!! warning "Prototype"

    This is prototype software and not yet fit for production use.

*mc-dsp-server* is a prototype server, in Python, for the Materials Commons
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

`mc_server.create_app` composes one deployment: the two public data files under
`/files`, the provider's own data plane under `/data`, a Tier 2 provider at
`/dsp` whose catalogue holds all four example datasets (the third is held at a
partner's DSP connector and the fourth is obtained only through this provider's
connector, so both are beyond Tier 1), the
anonymous-session endpoint at `/dsp/session`, the Tier 1 catalogue of the other
two at `/dsp/tier1`, listed as the second entry of
`/dsp/.well-known/dspace-version`, the complete Tier 1 catalogue under the
DCAT-AP context at `/mc-dcat-ap/prototype/` as the Tier 0 companion, and Tier 0
discovery at the root pointing at `/dsp/tier1/.well-known/dspace-version`.

## Errors and catalogue changes

Requests under `/dsp` and `/dsp/tier1` that reach no DSP operation answer with
`application/json` DSP error documents: `404` for an unrouted path (trailing-slash
variants included, without redirects), `405` with `Allow` for an unsupported
method (`Allow: POST` on `/negotiations/request` and `/transfers/request`), and
`500` with no detail for an unexpected failure. A path under `/dsp` whose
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
