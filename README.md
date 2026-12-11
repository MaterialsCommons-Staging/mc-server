# mc-dsp-server

> [!WARNING]
> This is prototype software and not yet fit for production use.

Prototype server for the Materials Commons tiers, in Python.

The Materials Commons tiers are publication levels of the Materials Commons data
space: Tier 0 is a static DCAT-AP catalogue with well-known discovery, Tier 1 is
a catalogue endpoint (the DSP catalogue schema and catalogue interaction, with
pagination and DCAT-AP on request by profile, but no negotiation or transfer),
and Tier 2 is the required DSP feature set. The specifications live in the
[`mc-dsp-tiers`](https://github.com/MaterialsCommons-Staging/mc-dsp-tiers) repository;
this server follows the branch `docs/tier-model-after-2026-11-06`.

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
discovery at the root pointing at `/dsp/tier1/.well-known/dspace-version`. Run
it with `mc-dsp-server` behind an HTTPS-terminating proxy.

## Anonymous sessions

DSP requires a provider to ensure that the party requesting a transfer under
an agreement is the party that negotiated it, by a mechanism outside DSP
("The semantics of such tokens are not part of this specification"). Consumers
of these public datasets have no prior relationship with the provider, so the
provider issues anonymous session tokens over a public endpoint.

- **Obtaining a token.** `POST /dsp/session`, with no authorization and any (or
  no) body, returns `200` with `application/json`
  `{"access_token": "...", "token_type": "Bearer", "expires_in": 86400}`,
  `Cache-Control: no-store` and `X-Content-Type-Options: nosniff`. The field names are borrowed from OAuth 2.0, but
  this is not an OAuth 2.0 token endpoint. Clients find it by convention: it is
  `<root>/session` for the version-discovery root `<root>` (here `/dsp`), outside
  the versioned DSP paths. Other methods answer `405` with `Allow: POST`.
- **Discovery.** The provider's entry in `/dsp/.well-known/dspace-version`
  carries `"auth": {"protocol":
  "tag:materialscommons.eu,2026:dsp/prototype-anonymous-session", "version":
  "1"}`. The Tier 1 catalogue's entry carries no `auth`.
- **Using it.** Every request to a contract negotiation or transfer endpoint
  (`/dsp/2025-1/negotiations/...`, `/dsp/2025-1/transfers/...`) must carry exactly
  one `Authorization: Bearer <token>` field. Version discovery, the catalogue,
  the dataset request and the session endpoint need none.
- **Failures.** A request that authenticates no session gets an RFC 6750
  answer with a `WWW-Authenticate` challenge and the operation's DSP error
  document:
  - no `Authorization`, or one of another scheme: `401`,
    `WWW-Authenticate: Bearer realm="tag:materialscommons.eu,2026:dsp/prototype-anonymous-session"`
    (the realm is the session protocol), code `authentication-required`;
  - a malformed, tampered or unrecognised bearer token: `401`, the same
    challenge with `error="invalid_token"` and an `error_description`;
  - an expired token: `401`, `invalid_token`, with the description saying it
    expired (said only of a token whose signature verifies);
  - more than one `Authorization` field, or `Bearer` without a token: `400`,
    `invalid_request`.

  This answer depends only on the authorization and the path, and is given
  before anything about the addressed process is looked up, so it reveals
  nothing about which processes exist. An authenticated session that addresses
  a process or agreement of another session gets the same `404` DSP error
  document as an unknown process (DSP: "If the client is not authorized, the
  Consumer or Provider MUST return an HTTP 404 (Not Found) response"). The
  token, and for a request addressing a provider process
  (`/dsp/2025-1/negotiations/<providerPid>...`, `/dsp/2025-1/transfers/<providerPid>...`)
  also the ownership of that process, are checked before the method or body is
  examined. The `agreementId` of a transfer request is resolved for the session
  right after the body passes schema validation, which depends only on the body
  and not on whether the agreement exists, and before any other check. Every
  negotiation and transfer response carries `Cache-Control: no-store`.
- **What a token is.** The token is opaque to clients. It is a random session
  identifier and an expiry, authenticated with HMAC-SHA256 under a server key
  that is random per process; nothing is stored, and there is no renewal or
  revocation. It is valid for at least `expires_in` seconds (24 hours by
  default). It guarantees only the continuity of one anonymous session: whoever
  holds the token is that session. A restart invalidates all tokens, as it
  already loses all in-memory negotiation and transfer state.
- **Binding.** A process belongs to the session that created it. An agreement's
  `assignee` is the session's party identifier `urn:uuid:<session id>` (never the
  token), and only that session can verify it or request a transfer under it.
- **Expiry.** Once a session's token expires, the session can no longer reach
  its processes, so the provider terminates them itself. While the application
  runs (under its ASGI lifespan), a sweep about once a minute stops each of the
  session's open negotiations and transfers, so that it makes no other
  transition, and sends it a provider termination
  (`ContractNegotiationTerminationMessage` or `TransferTerminationMessage`, code
  `authorization-expired`) at the consumer's callback address. These
  termination callbacks are background deliveries:
  - they have their own budget, separate from the callbacks of live sessions;
  - they hold at most half of the callback slots;
  - each sweep starts only as many as that budget allows, and later sweeps
    start the rest.

  A slow consumer therefore delays only these notices. The callbacks of live
  processes keep their capacity.

  If a termination callback fails, or is cancelled at shutdown, the process is
  terminated locally all the same and recorded as out of sync. A process with
  another provider callback in flight is left to a later sweep. When that
  callback finalizes the negotiation or completes the transfer, the process
  stays finalized or completed. No transfer can be requested under a finalized
  negotiation any more.

  Once a session has expired, the first sweep evicts its finalized
  negotiations and their agreements that no open transfer still uses; an
  agreement still in use goes once its transfers are terminated. An hour
  after the expiry (`expired_party_grace_seconds`), everything else the
  session left behind is evicted from memory, including any termination
  callbacks still pending. See [Untrusted input](docs/index.md) for the limits
  and the retention rules.

  This mirrors how the Eclipse Dataspace Components connector ends a process
  whose termination message cannot be delivered.

Deliberate departures and gaps, recorded for the specifications in
`mc-dsp-tiers`:

- Tier 1 Section 11.5 sets the agreement `assignee` to the Consumer process
  identifier; this server uses the session's party identifier, as DSP makes
  `assignee` "a dataspace-specific unique identifier of the Agreement parties".
- Tier 1 Section 12.2 makes transfer requests idempotent by `consumerPid`; this
  server scopes idempotency to the pair (session, `consumerPid`), since DSP's
  idempotency applies when "the same Consumer sent the original message again";
  two sessions using the same `consumerPid` never see each other's transfer.
- A consumer cannot end its processes after its token expires: the provider
  terminates them instead, and the consumer learns of it only through the
  termination callback.
- DSP's 404 rule ("If the client is not authorized ...") is read as covering
  authorization only: a request that authenticates no party gets RFC 6750's
  `401` (or `400`) with `WWW-Authenticate`, and only an authenticated party that
  may not see a process or agreement gets `404`. The Eclipse Dataspace
  Components connector's development branch answers `404` in both cases.
- Outbound callbacks to the consumer carry no `Authorization` header, although
  DSP says requests SHOULD use one.
- The catalogue stays open, and the data address of a started transfer of a
  downloadable dataset is its public `/files` URL, which needs no token.
- The data credential of a negotiated-access transfer (below) travels in the
  DSP `authorization`/`authType` endpoint properties. Their use, the data-plane
  realm, and the credential's lifetime being tied to transfer state rather
  than to a TTL are prototype choices made ahead of the Tier 2 specification,
  which only expects "data-plane credentials in `endpointProperties`". Tier 1
  Section 12.3, which forbids credentials there, does not apply: the dataset is
  beyond Tier 1 and absent from the Tier 1 catalogue. The `/data` endpoint is
  neither a DSP endpoint nor a Tier 1 distribution, so it answers as an RFC
  6750 protected resource.

## Negotiated-access dataset

`dataset4` is held by this provider but has no `dcat:downloadURL`: the Tier 2
catalogue lists it with `dcat:accessURL` `<base>/data/dataset4.csv` and this
provider's DSP service as its `accessService`, and the Tier 1 and Tier 0
catalogues do not list it. Its bytes are served only to a started transfer:

1. Negotiate an agreement for it, and request a transfer under that agreement,
   with a session token as for any dataset.
2. The provider's `TransferStartMessage` carries the data address
   `{"endpoint": "<base>/data/dataset4.csv", "endpointProperties":
   [{"name": "authorization", "value": "<credential>"}, {"name": "authType",
   "value": "bearer"}]}` (DSP 2025-1).
3. Pull it: `curl -H "Authorization: Bearer <credential>" <base>/data/dataset4.csv`.
   A client that, like the Eclipse Dataspace Components data plane, sends the
   bare credential must prefix it with `Bearer `.

The credential is 256 random bits, of which the provider keeps only a SHA-256
digest. Every provider start mints a new one, including a provider resume after
a suspension, which ends the previous one. Nothing is revoked explicitly. Each
request checks live state, and the credential is accepted only while all of
these hold:

- the transfer is `STARTED`, or the start carrying the credential is still being
  delivered, so a consumer that pulls at once is not refused;
- the session has not expired;
- the dataset is still offered here, in the transfer's format and without a
  download URL.

Suspension, completion, termination (including the expiry sweep's), session
expiry and withdrawal therefore end access as they happen. A provider
suspension, completion or termination ends it once its callback is acknowledged,
or at once when the callback cannot be delivered, since a transfer out of sync
with its consumer grants nothing. The credential of a failed start is refused
for the same reason. A consumer resume after a suspension restores the
credential the consumer already holds, since DSP sends no new data address
then. A provider that wants to refuse further pulls must therefore terminate:
a consumer can undo a provider suspension.

Failures answer as an RFC 6750 protected resource, with realm
`tag:materialscommons.eu,2026:dsp/prototype-data-plane`:

| Request | Response |
|---|---|
| No credential, or another scheme | `401`, `WWW-Authenticate: Bearer realm="..."` |
| More than one `Authorization` field, or `Bearer` without a credential | `400`, `error="invalid_request"` |
| A credential that grants nothing here, for any reason, or an unknown path | `401`, `error="invalid_token"`, always the same answer |
| Any method but `GET` and `HEAD`, on any path below `/data/` | `405`, `Allow: GET, HEAD` |
| An accepted credential, but the file cannot be read | `500`, `error="server_error"`, logged server-side |

Every response carries `Cache-Control: no-store` and `X-Content-Type-Options: nosniff`.

Known limits:
- The file is served whole, without `Range` or `ETag`.
- A consumer that loses its credential cannot have it re-sent: a repeated
  transfer request does not re-send a start (DSP 2025-1 says a provider SHOULD).
- As with all state here, credentials do not survive a restart.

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

## Development

Install the package with its development extras into a virtual environment:

```bash
python -m pip install -e .[dev]
```

Common tasks are driven through `make`:

- `make lint` / `make format-check` — ruff (lint + format) and pydoclint.
- `make typecheck` / `make typecheck_pyright` — mypy and pyright.
- `make test` — the test suite for all tiers and the composed server.
- `make check` — the full local gate (format-check, typecheck, test).
- `make docs` — check `zensical.toml`, build the documentation site, and fail
  on docstring warnings or unresolved cross-references.
- `make docs-live` — serve the documentation site locally with live reload.
- `make validate` — run the real Eclipse DSP TCK Docker image against the server.

## Documentation

The documentation site is built with [zensical](https://github.com/zensical/zensical),
configured as in [`mc-dsp-tiers`](https://github.com/MaterialsCommons-Staging/mc-dsp-tiers),
with the API reference generated from the docstrings by
[mkdocstrings](https://mkdocstrings.github.io/python/). The source Markdown lives
in [`docs/`](docs/). The docs build runs through [uv](https://docs.astral.sh/uv/)
at the versions pinned in the `Makefile`, independently of the package's own
environment. Docstrings use Sphinx field lists (`:param:`, `:return:`,
`:raises:`) and refer to other objects by full path, as
``[`name`][mc_server.module.name]``.

The `Deploy docs` workflow builds the site on pull requests and deploys it with
[mike](https://github.com/squidfunk/mike) to the `gh-pages` branch: `main` as
the `dev` version, and a `vX.Y.Z` tag as version `X.Y.Z` with the `latest`
alias. GitHub Pages must serve the `gh-pages` branch. Until the first stable
release tag, only `/dev/` exists and the site root does not resolve.

## Eclipse DSP TCK

The `DSP TCK validation` GitHub workflow runs `make validate` on pushes to
`main`, pull requests targeting `main` or `develop`, and manual dispatch.
It validates the Tier 2 provider with **18 reviewed provider scenarios** from a
pinned Eclipse image: metadata/catalogue (the Tier 2 provider's own catalogue
at `/dsp`), direct-agreement negotiation, consumer-driven transfers, and
invalid-state checks. Consumer-role and optional offer-branch tests are
excluded during discovery, not suppressed after execution.

See [the scenario mapping and fixture design](tools/tck/README.md) for the exact
scope and coverage limitations. A pass is not a claim of full DSP certification
or exhaustive Materials Commons Tier 2 conformance.

On Linux with Docker, JDK 21, OpenSSL, curl, GNU timeout, and this package installed:

```bash
make validate PYTHON=python
```

The harness uses verified TLS for both the provider and callbacks, issues one
anonymous session token from the server's own session issuer for the TCK's
`Authorization` header, prepares a real finalized agreement fixture under that
session, and uses Linux host networking on loopback ports 8000, 8083 and 8443. No production HTTPS or callback restrictions are
weakened. The CI-only control routes are absent from the normal server.

The target has a 15-minute validator timeout and cleans up its processes and
container. GitHub retains server/validator output, the image digest and the
generated configuration with its token redacted as the `dsp-tck-log` artifact
even on failure. Missing, skipped, aborted, or failed
selected tests fail the gate. The Python checks remain independent of Docker.

Upstream: [Eclipse DSP TCK](https://github.com/eclipse-dataspacetck/dsp-tck) and
[TCK discovery filters](https://github.com/eclipse-dataspacetck/tck-common).
