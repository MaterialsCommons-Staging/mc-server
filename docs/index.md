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

- `mc_server.publications`: the records a store holds
  (`MCDSPPublicationRecord`): datasets, services, and the catalogues served.
  A dataset with no access service is public. A
  catalogue names the service it is served through, whose `conforms_to`
  (IRIs of `mc_server.publications`, or DSP's of `mc_server.dsp`) says which tier's catalogue it is and
  whose endpoint URL says where it is served.
- `mc_server.catalogue`: a catalogue of a store, read live
  (`CatalogService`), as a DSP catalogue or in DCAT-AP form; every tier serves
  its catalogue through it. `mc_server.dsp` holds DSP's version and
  specification IRI, and the DSP error documents and message checks the DSP
  tiers share.
- `mc_server.tier0`: the DCAT-AP `GET` catalogue, the store's Tier 1 catalogue
  in DCAT-AP form (`create_tier0_app`), and the `/.well-known/mc-dcat-ap-version`
  discovery document (`create_tier0_discovery_app`), both served from the
  packaged Tier 0 OpenAPI contract (see [The Tier 0 contract](tier0.md)); its
  document-level building blocks also serve a static catalogue.
- `mc_server.tier1`: the catalogue endpoint: the paginated catalogue request
  and the dataset request in the DSP catalogue schema, with the DCAT-AP
  representation selected by an `Accept` profile parameter
  (`create_tier1_app`), and its discovery document
  (`create_tier1_discovery_app`). Tier 1 makes no DSP conformance claim and
  has no negotiation, transfer or DSP version-discovery routes.
- `mc_server.tier2`: the DSP provider: a catalogue plus contract negotiation
  and the transfer process (`Tier2Provider`, `create_tier2_app`), its DSP
  version discovery at the origin (`create_tier2_discovery_app`); the
  provider's application also serves its data plane, at `/data`. Every
  negotiation, agreement and transfer is bound to the consumer party that an
  authenticator (`mc_server.tier2.authentication.ConsumerAuthenticator`, a
  structural interface) identifies
  from the request's `Authorization` header, so the provider's own access
  service claims DSP conformance (Tier 1 Section 8.6). The provider's
  catalogue also holds datasets beyond Tier 1 (here, one without a direct
  download, obtained through another DSP connector) and makes no Tier 1
  claim: a deployment that also serves Tier 1 publishes the Tier 1 catalogue
  as a second catalogue of the store (Tier 1 Section 6), which makes no DSP
  claim and has its own discovery. Both catalogues offer DCAT-AP by `Accept`
  profile; in the provider's catalogue a distribution beyond Tier 1 has no
  `dcat:downloadURL`, and the Tier 0 companion of the Tier 1 catalogue is not
  listed.
- `mc_server.anonymous_session`: stateless anonymous-session bearer tokens and
  the endpoints that announce and issue them (`AnonymousSessions`,
  `create_anonymous_session_app`, `create_anonymous_session_discovery_app`). It knows nothing about DSP, and no tier
  knows about it: `startup_prototype.py` gives the issuer to the Tier 2
  provider as its authenticator and serves its endpoints alongside.
- `mc_server.well_known`: `create_well_known_app`, which combines the
  applications answering well-known documents, such as the tiers' discovery
  documents, under one `/.well-known` mount.

Every tier builds on `catalogue` and `publications`, and no tier
imports another, except that `tier2` reuses `tier1`'s catalogue request
handling rather than a copy. `tier2` and `anonymous_session` never import each
other, and no other package imports `anonymous_session`.

Each tier's factories take an httk store and read from it what they serve,
refusing to start unless they find exactly one catalogue of their kind; a
startup file chooses which tiers to serve by which applications it builds,
mounts each where the store says it is served, and composes them with
*httk-serve*'s `compose_asgi_apps` (see [Setting up a server](setup.md)). The prototype deployment,
`startup_prototype.py`, serves all three tiers over a store of four example
datasets: the two public data files under
`/files`, the provider's own data plane under `/dsp/data`, and two services, each
with its own `serviceId`:

- the Tier 2 provider at the DSP connector root `/dsp`, at version path
  `/2025-1` (so its endpoints are under `/dsp/2025-1`), whose catalogue holds
  all four example datasets (the third is held at a partner's DSP connector
  and the fourth is obtained only through this provider's connector, so both
  are beyond Tier 1). Its DSP version discovery,
  `/dsp/.well-known/dspace-version`, lists it alone, and its entry advertises
  the anonymous-session protocol in `auth`. The origin root also answers DSP
  version discovery, `/.well-known/dspace-version`, with the same entry and
  the path `/dsp/2025-1`, since DSP says the endpoint SHOULD follow RFC 8615,
  which places well-known URIs at the origin root.
- the Tier 1 catalogue of the other two, its endpoints under
  `/mc-tier1/2025-1`. Tier 1 uses the DSP catalogue schema but makes no DSP
  conformance claim, so it lies outside the DSP connector root and appears in
  no DSP version discovery. It is discovered only at `/.well-known/mc-tier1-version`,
  a document of the same shape with the single entry
  `{"version": "2025-1", "path": "/mc-tier1/2025-1", "binding": "HTTPS",
  "serviceId": ...}`, its path relative to the origin and with no `auth`.

The anonymous-session token endpoint is at `/mc-anonymous-session/`, announced
by `/.well-known/mc-anonymous-session-version`, and the complete Tier 1
catalogue under the DCAT-AP context is at `/mc-dcat-ap/prototype/` as the
Tier 0 companion, announced by Tier 0 discovery at `/.well-known/mc-dcat-ap-version`.

DSP fixes only paths relative to a root that the deployment chooses: the version
discovery `<root>/.well-known/dspace-version`, and each service's endpoints
below `<root>` plus its version `path`. The Tier 1 specification likewise
prescribes no path. `/dsp` is this server's DSP connector, which a future Tier
3 would extend in place rather than add beside it. The anonymous-session
protocol is this prototype's own, outside DSP, and its paths are its own.

### Departures from the tier specifications

The discovery paths depart from the specification branch this server
follows, pending a change to it. Each tier's discovery document is named, like
DSP's `/.well-known/dspace-version`, for the versions it lists:

- Tier 0 places discovery at `<origin>/.well-known/mc-dcat-ap`; this server
  serves it at `/.well-known/mc-dcat-ap-version`.

- Tier 1 Sections 5.2 and 6 require version discovery at
  `<root>/.well-known/dspace-version`. This server serves none for Tier 1,
  because that is DSP's discovery endpoint and Tier 1 makes no DSP
  conformance claim.
- Tier 0 says the discovery entry SHOULD carry `dspVersionDiscovery`, which
  MUST end in `/.well-known/dspace-version` and identify the Tier 1
  companion. No such URL exists here, so this server does not implement the
  member: Tier 0 concerns itself only with `/.well-known/mc-dcat-ap-version`, and a
  client finds the Tier 1 endpoint through `/.well-known/mc-tier1-version` or through
  the Tier 1 service and its `endpointURL`, which the Tier 0 catalogue lists.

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
- [The Tier 0 contract](tier0.md): the OpenAPI contract and schemas Tier 0 is
  served from.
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
