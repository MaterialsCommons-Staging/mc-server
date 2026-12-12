# Untrusted input

Every request is untrusted. The rules below hold on every mount. mc-server
enforces them in the request boundary of each application that reads request
bodies and in its DSP layer, and through *httk-serve*'s (2.1.6 or later)
OpenAPI adapter, composition and callback poster.

## Limits

`Tier2Provider`, `create_tier1_app` and `create_anonymous_session_app` each
take `limits={...}`, one optional dictionary (`startup_prototype.py` passes
its `prototype_app(limits=...)` to all three); omitted keys keep their
defaults, an unknown key or a value that is not a positive `int` is refused at
construction.

| Key | Default | Bounds |
| --- | --- | --- |
| `request_body_bytes` | 1 MiB | every request body an application reads, declared or streamed |
| `json_depth` | 64 | nesting of a parsed request body |
| `identifier_length` | 1024 | a consumer-supplied `consumerPid` or `agreementId` |
| `url_length` | 2048 | a `callbackAddress` |
| `callback_concurrency` | 32 | automatic callbacks being delivered at once by the connector's scheduler; also the default sender's concurrent deliveries |
| `callback_concurrency_per_host` | 4 | automatic callbacks being delivered at once to one callback host; also the default sender's concurrent deliveries to one host |
| `processes_per_party` | 1000 | retained negotiations and transfers of one session, in any state, terminal and finalized ones included |
| `processes` | 100000 | retained negotiations and transfers in total |
| `pending_callbacks_per_party` | 16 | automatic callbacks of one session admitted and not yet delivered; expiry terminations of one session are bounded by the same number, counted separately |
| `pending_callbacks` | 1024 | automatic callbacks admitted and not yet delivered in total; expiry terminations are bounded by the same number, counted separately |
| `terminal_retention_seconds` | 7 days | how long a terminated or completed process is retained after it became terminal |
| `agreement_retention_seconds` | 30 days | how long a finalized negotiation and its agreement are retained for a session that never expires |
| `expired_party_grace_seconds` | 1 hour | how long every record of an expired session is retained after its expiry |

## Request boundary

A path holding a control character (U+0000 to U+001F or
U+007F) answers `404` before routing. Each application that reads request
bodies (Tier 1, Tier 2 and the anonymous sessions) installs its own
[`RequestBoundary`][mc_server.boundary.RequestBoundary]: a `Content-Length`
that is not one field of decimal digits answers `400`, and a body over
`request_body_bytes`, declared or streamed, answers `413` (declared in the
OpenAPI contracts). The other applications (Tier 0, the discovery documents,
the files and the data plane) never read a body, and a path no application
serves answers `404` without reading one. A body nesting
deeper than `json_depth`, or holding a non-finite number or a lone surrogate,
answers `400`. No application redirects a trailing slash, so no response
builds a `Location` from the request's `Host`. The one redirect is a bare
mount path (`/dsp`, `/mc-tier1`, `/files`, `/dsp/data`, `/mc-dcat-ap/prototype`):
it answers `307` to the same path with `/`, a relative target made of the
deployment's `root_path` and the configured mount path only, without the
request's query. In the session application these
answers are its own `{"error"}` objects, in the Tier 1 and Tier 2 applications
DSP error documents, and elsewhere fixed plain text. A streamed body is counted
only as an application reads it. A response that has already started, such as
a streamed file, is truncated, not replaced, when an oversize body is detected
afterwards; how the client sees that depends on the Starlette version. Once a
client disconnects, nothing more is sent and the request ends silently.

## No echo

No response carries a value taken from the request: not its
path, query, headers or body, not even escaped. Error reasons are fixed
server text, and headers are built by the server. The one exception is the
protocol-required one: the `consumerPid` an authenticated party chose for its
own process appears in that party's own process documents, including errors
about that process once it is resolved. Errors raised before the party's own
process is resolved, and every response to another party, carry empty
process identifiers. Diagnostics log identifiers, codes and URLs with `%r`.

## Identifiers

A `consumerPid` or `agreementId` must be 1 to
`identifier_length` visible ASCII characters (U+0021 to U+007E); anything else
answers `400` `invalid-message`, naming the field only. The party identifier an
authenticator returns must be visible ASCII of at most 4096 characters;
anything else is an internal error (`500`), logged once.

## Callback addresses

A `callbackAddress` must be at most `url_length`
characters of `https` URL with a host, no user information, no query or
fragment (not even an empty `?` or `#`), a port from 1 to 65535 if one is
written, an IDNA-valid host and an ASCII path without controls. `localhost`,
`*.localhost` and numeric host shorthands such as `127.1` or `2130706433` are
refused, as is a literal address in an explicit table of rejected networks
(private, loopback, link-local, shared, documentation, benchmarking,
multicast and reserved ranges, and the IPv6 forms embedding IPv4: mapped,
compatible, NAT64, 6to4 and Teredo, whose embedded addresses are re-checked).
A refused address answers `400` `invalid-callback` with a fixed reason and
creates nothing. `Tier2Provider(..., allow_private_callback_addresses=True)`
admits private and loopback targets for test harnesses only; the TCK harness
uses it. The offer a negotiation stores and sends back is the server's own
offer, not the consumer's copy.

## Process and callback limits

Every process a session creates is
retained, and every automatic callback it causes is sent by the provider, so
both are bounded per session and in total. A refused request answers `429`
with the DSP error document of its area, a fixed reason, `providerPid` and
`consumerPid` only of the session's own process (otherwise `""`), and
`Retry-After: 30` (declared in the full OpenAPI contract); it stores and
schedules nothing.

- *Processes.* `negotiations/request` and a `transfers/request` for a new
  transfer answer `429 too-many-processes` when the session already holds
  `processes_per_party` retained processes or the provider `processes`.
  Terminal processes and finalized negotiations count until they are evicted.
  An identical repeated transfer request is no new process and is never
  refused for this. A session may reuse a `consumerPid` in several
  negotiations (negotiations are not indexed by it); each is a new process
  and counts.
- *Pending callbacks.* A request that would schedule an automatic callback
  answers `429 too-many-callbacks` when the session already has
  `pending_callbacks_per_party` callbacks admitted and not yet delivered, or
  the provider `pending_callbacks`. Three requests schedule one:
  `negotiations/request` (the agreement), `.../agreement/verification` (the
  finalization) and `transfers/request` (the start), including an identical
  repeated request for a transfer that is still `REQUESTED`, which is
  answered with the start again; a refused repetition changes nothing. A
  repetition while the start still waits or is being sent, or for a transfer
  in any other state, schedules nothing and is never refused. The admission
  is taken atomically with the state change it follows, and is given back
  when the response fails or is never sent. Every other consumer message
  schedules nothing and never answers `429`.

Automatic callbacks are delivered by the connector's scheduler: they wait in
one queue per session, and whenever one of the `callback_concurrency` slots is
free, the next session in turn with a callback able to start sends its oldest
such callback. A callback can start when fewer than
`callback_concurrency_per_host` callbacks are being delivered to its callback
host (the lowercase host name or address literal) and no older callback of the
same process still waits; a callback that cannot start does not hold up its
session's callbacks of other processes, and a session with none that can start
is passed over. Since the scheduler keeps to the default sender's total bound,
a scheduled callback never waits inside the default sender, and a session that
fills its queue with callbacks to a host that answers slowly (or never)
occupies at most `callback_concurrency_per_host` slots. The terminations the
provider sends on its own (of expired sessions' processes, and the one that
follows a failed callback, code `callback-failed`) are background deliveries:
counted apart from consumers' callbacks, so they never cause a `429`, and
holding at most half of the slots (at least one). A callback sender that
reports having no capacity (an injected one; the default sender waits for its
slots) has its callback queued again behind its session, at most three times,
then given up, logged, and left in sync.

*Accepted limitation:* sessions still share the global capacity, and every
anonymous session is a new party. A delivery of the default sender holds its
slot for at most `2 × total_timeout` (two attempts of at most 20 seconds
each), and each slot that frees goes to the next session in turn that can
proceed. A session's oldest callback to a host no other session uses therefore
starts at once when a slot is free, and otherwise within
`⌈P / callback_concurrency⌉ × 2 × total_timeout`, where `P` is the number of
sessions with waiting callbacks; its `k`-th waiting callback within `k` times
that. `P` is bounded only by `pending_callbacks`: in the worst case (1024
sessions with one waiting callback each, every one to a different host that
never answers) a callback waits about `32 × 40` seconds, some 21 minutes.
Callbacks to a host other sessions also use wait for that host's slots as
well. Sessions are free to open, so a deployment should rate-limit
`POST /mc-anonymous-session/` per client at its reverse proxy, which alone knows the
client's address.

## Retention and eviction

All process state is in memory: a restart loses
every process and agreement, and agreements are not durable. Each run of the
expiry sweep first evicts, by the provider's clock:

1. every process of a session that expired at least
   `expired_party_grace_seconds` ago, in any state, with its agreement and
   data credential; its waiting callbacks are dropped and its running ones
   cancelled first;
2. a terminated negotiation, and a completed or terminated transfer, terminal
   for at least `terminal_retention_seconds`;
3. a finalized negotiation and its agreement as soon as its session has
   expired, or, for a session that never expires, finalized for at least
   `agreement_retention_seconds`.

Rules 2 and 3 never evict a process with a callback reserved, waiting or being
delivered, nor a finalized negotiation whose agreement a transfer that is not
terminal still uses; before the grace period ends, an expired session's open
processes are kept so that their terminations can be sent. An evicted process
answers the uniform `404`, a transfer request naming an evicted agreement the
`404` of an unknown agreement, and the data credential of an evicted transfer
the data plane's uniform `401`. Transfer idempotency goes with eviction: the
`consumerPid` of an evicted transfer is forgotten, so a repeated request
afterwards creates a new transfer with a new `providerPid` and a new start.
Records keep the time they became terminal; when the clock fails then, the
failure is logged and the next eviction run sets that time to its own.

## Callback delivery

The default callback sender is *httk-serve*'s
`PinnedHttpsJsonPoster`, bounded by `callback_concurrency` overall and by
`callback_concurrency_per_host` per host, as mc-server's scheduler is. It
checks every address a callback host resolves to against an explicit table
of rejected networks, including IPv4 addresses embedded in IPv6 ones, and
resolves in its own bounded thread pool. Callback addresses are admitted with
*httk-serve*'s `check_callback_url` before anything is stored.
