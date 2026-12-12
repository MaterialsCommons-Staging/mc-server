# Anonymous sessions

DSP requires a provider to ensure that the party requesting a transfer under
an agreement is the party that negotiated it, by a mechanism outside DSP
("The semantics of such tokens are not part of this specification"). Consumers
of these public datasets have no prior relationship with the provider, so the
provider issues anonymous session tokens over a public endpoint.

- **Discovery.** The provider's entry in `/dsp/.well-known/dspace-version`
  carries `"auth": {"protocol":
  "tag:materialscommons.eu,2026:dsp/prototype-anonymous-session", "version":
  "1"}`, as does the same entry at the origin root. The Tier 1 catalogue's
  entry, in `/.well-known/mc-tier1-version`, carries no `auth`. A client that
  implements the protocol then reads `/.well-known/mc-anonymous-session-version`
  at the origin, `{"protocolVersions": [{"version": "1", "path":
  "/mc-anonymous-session/"}]}`, and selects the entry of the version named in
  `auth`; its `path` is relative to the origin.
- **Obtaining a token.** `POST /mc-anonymous-session/`, with no authorization
  and any (or no) body, returns `200` with `application/json`
  `{"access_token": "...", "token_type": "Bearer", "expires_in": 86400}`,
  `Cache-Control: no-store` and `X-Content-Type-Options: nosniff`. The field
  names are borrowed from OAuth 2.0, but this is not an OAuth 2.0 token
  endpoint. Other methods answer `405` with `Allow: POST`. Both paths are
  declared by an OpenAPI contract with JSON Schemas for their responses; see
  [The session protocol contract](#the-session-protocol-contract).
- **Using it.** Every request to a contract negotiation or transfer endpoint
  (`/dsp/2025-1/negotiations/...`, `/dsp/2025-1/transfers/...`) must carry exactly
  one `Authorization: Bearer <token>` field. Version discovery, the catalogue,
  the dataset request and the session protocol's paths need none.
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

  One run takes at most `pending_callbacks_per_party` processes of a session
  and `pending_callbacks` in total, transfers first; later runs take the rest.
  A slow consumer therefore delays only these notices. The callbacks of live
  processes keep their capacity.

  If a termination callback fails, or is cancelled at shutdown, the process is
  terminated locally all the same and recorded as out of sync. A process with
  another provider callback in flight is left to a later sweep. When that
  callback finalizes the negotiation or completes the transfer, the process
  stays finalized or completed. No transfer can be requested under a finalized
  negotiation any more. A transition request (a message that would change the
  process) for a process whose termination is still waiting answers
  `400 invalid-transition`; reading its state answers `200`.

  Once a session has expired, the first sweep evicts its finalized
  negotiations and their agreements that no open transfer still uses; an
  agreement still in use goes once its transfers are terminated. An hour
  after the expiry (`expired_party_grace_seconds`), everything else the
  session left behind is evicted from memory, including any termination
  callbacks still pending. See [Untrusted input](untrusted-input.md) for the limits
  and the retention rules.

  This mirrors how the Eclipse Dataspace Components connector ends a process
  whose termination message cannot be delivered.

## The session protocol contract

The session discovery document and token endpoint are served from this
OpenAPI contract, which ships with the `mc_server.anonymous_session` package
(`session_contract()` loads it). Its paths are relative to the origin. Every
response is checked against its schema before it is sent.

```yaml title="src/mc_server/anonymous_session/openapi.yaml"
--8<-- "src/mc_server/anonymous_session/openapi.yaml"
```

The version document:

```json title="src/mc_server/anonymous_session/schemas/version-schema.json"
--8<-- "src/mc_server/anonymous_session/schemas/version-schema.json"
```

The token response:

```json title="src/mc_server/anonymous_session/schemas/token-response-schema.json"
--8<-- "src/mc_server/anonymous_session/schemas/token-response-schema.json"
```

Every error answer, whether from the endpoint or from the server's request
boundary at its path, is one fixed code:

```json title="src/mc_server/anonymous_session/schemas/error-schema.json"
--8<-- "src/mc_server/anonymous_session/schemas/error-schema.json"
```

## Departures and gaps

Deliberate departures and gaps, recorded for the specifications in
[`mc-dsp-tiers`](https://github.com/MaterialsCommons-Staging/mc-dsp-tiers/):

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
  beyond Tier 1 and absent from the Tier 1 catalogue. The `/dsp/data` endpoint is
  neither a DSP endpoint nor a Tier 1 distribution, so it answers as an RFC
  6750 protected resource.
