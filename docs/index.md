# *mc-dsp-server*

This site documents the *mc-dsp-server* package. For the full documentation of
*httk₂* as a whole, see [docs.httk.org](https://docs.httk.org).

*mc-dsp-server* is a prototype server for the Materials Commons tiers, built on
*httk-serve* and *httk-store*. Each tier is a package:

- `mc_server.tier0`: the static-capable DCAT-AP `GET` catalogue and well-known
  discovery.
- `mc_server.tier1`: the catalogue endpoint (paginated DSP catalogue, DCAT-AP by
  `Accept` profile, no negotiation or transfer, so no DSP conformance claim).
- `mc_server.tier2`: the DSP provider, which serves a catalogue and adds
  contract negotiation and transfer. Every negotiation, agreement and transfer
  is bound to the consumer party that an authenticator identifies from the
  request's `Authorization` header, so the provider's own access service claims
  DSP conformance. Its catalogue, which may hold datasets beyond Tier 1, is
  always split: the Tier 1-conforming subset is served as a separate Tier 1
  catalogue under a second version entry, which makes no DSP claim. Both
  catalogues offer DCAT-AP by `Accept` profile.
- `mc_server.anonymous_session`: stateless anonymous-session bearer tokens and
  their issuing endpoint, independent of DSP.

Dependencies run `tier2` → `tier1` → `tier0`; `tier2` and `anonymous_session`
never import each other. The composed server mounts one Tier 2 provider at
`/dsp`, whose catalogue holds four datasets, one obtained only through a
partner's DSP connector and one only through this provider's connector; the
provider's data plane at `/data`; the session endpoint at `/dsp/session`; the Tier 1
catalogue of the other two at `/dsp/tier1`, listed as the second version entry
at `/dsp`; the Tier 0 companion of the Tier 1 catalogue at
`/mc-dcat-ap/prototype/`; and Tier 0 discovery at the root. The specifications
are in the `mc-dsp-tiers` repository, branch `docs/tier-model-after-2026-11-06`.

## Anonymous sessions

Consumers have no prior relationship with the provider, so the provider binds
negotiations, agreements and transfers to anonymous sessions:

- `POST /dsp/session` (unauthenticated; by convention `<root>/session` for the
  version-discovery root `<root>`) returns `200` with
  `{"access_token", "token_type": "Bearer", "expires_in"}` and
  `Cache-Control: no-store`. It reuses OAuth 2.0 field names but is not an OAuth
  2.0 token endpoint.
- The provider's version entry advertises `"auth": {"protocol":
  "tag:materialscommons.eu,2026:dsp/prototype-anonymous-session", "version":
  "1"}`; the Tier 1 entry has no `auth`.
- Negotiation and transfer requests carry exactly one
  `Authorization: Bearer <token>`. Version discovery, the catalogue and the
  session endpoint stay open.
- A request that authenticates no session gets RFC 6750's answer with a
  `WWW-Authenticate` challenge, `Bearer realm="<protocol>"`: `401` for a
  missing, foreign-scheme, invalid or expired token (`error="invalid_token"` for
  a bearer token that is not accepted, its description saying whether it
  expired), `400` (`invalid_request`) for more than one `Authorization` field or
  a `Bearer` credential without a token. It depends only on the authorization
  and the path. An authenticated session addressing another session's process
  or agreement gets the same `404` as an unknown
  process, as DSP requires of a client that is not authorized. The token and
  the ownership of an addressed process are checked before the
  method or body; a transfer request's `agreementId` is resolved right after the
  body passes schema validation. Negotiation and transfer responses carry
  `Cache-Control: no-store`.
- Tokens are opaque, stateless (a random session identifier and expiry under
  HMAC-SHA256 with a per-process random key), valid for at least `expires_in`
  seconds (24 hours by default), and cannot be renewed or revoked. A token
  guarantees only the continuity of one anonymous session: whoever holds it is
  that session. An agreement's `assignee` is `urn:uuid:<session id>`.
- When a token expires, the provider terminates the session's open negotiations
  and transfers itself: while the application runs, a sweep about once a minute
  stops each of them and sends it a termination with code
  `authorization-expired` to the consumer's callback, at most four callbacks at
  a time. A failed or cancelled termination callback still terminates the
  process locally, recorded as out of sync. Finalized negotiations and their
  agreements stay.

Departures from the Tier 1 text and known gaps: the `assignee` is the session's
party identifier rather than the Consumer process identifier of Tier 1 Section
11.5; transfer idempotency (Tier 1 Section 12.2) is per session and
`consumerPid`; a consumer cannot end its own processes once its token expires,
and learns only from the provider's termination callback that they ended; DSP's
`404` rule for a client that is not authorized is read as covering authorization
only, so authentication failures answer RFC 6750's `401`; and outbound callbacks
carry no `Authorization` header.

## Negotiated-access dataset

`dataset4` has no download URL. Its catalogue entry gives this provider's DSP
service as the access service and `/data/dataset4.csv` as the access URL, and
the Tier 1 and Tier 0 catalogues omit it. A transfer start for it carries a
fresh per-transfer credential in the DSP data address's `endpointProperties`
(`authorization`, with `authType` `bearer`). The consumer pulls the file with
`Authorization: Bearer <credential>`. The provider stores only the credential's
SHA-256 digest. It checks live state on every request, so access ends when the
transfer is suspended, completed or terminated, when a callback to the consumer
cannot be delivered, when the session expires, or when the dataset is
withdrawn.

The data plane answers as an RFC 6750 protected resource. A missing credential
gets `401` with a bare challenge, an empty `Bearer` credential or a repeated
`Authorization` field gets `400` `invalid_request`, and a credential that
grants nothing, on any path, gets the same `401` `invalid_token`. These endpoint-property names and the data-plane
realm are prototype choices made ahead of the Tier 2 specification.

Unrouted paths, unsupported methods and unexpected failures under `/dsp` and
`/dsp/tier1` answer with `application/json` DSP error documents.

```{admonition} Quick links
:class: tip

- **API reference**: {doc}`reference/index`
```

## Install

Preferably work in a Python virtual environment, then do:
```bash
git clone https://github.com/rartino/mc-dsp-server
cd mc-dsp-server
python -m pip install -e .
```

```{toctree}
:maxdepth: 2
:caption: Documentation

reference/index
```
