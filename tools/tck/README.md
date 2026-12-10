# Tier 2 Eclipse TCK selection

`make validate` runs unchanged tests from the Eclipse image pinned in `run.sh`.
`Tier2Tck.java` uses the TCK's JUnit discovery filter to select the IDs in
`scenarios.txt` **before execution**. Failures are never removed from a report.
Each selected ID must discover exactly one test and pass it; missing, disabled,
aborted, and failed tests all fail validation.

The TCK validates the Tier 2 provider. The selection follows sections 6 and 7
(version discovery and the catalogue, here the Tier 2 provider's own catalogue at
`/dsp`, which also holds a dataset beyond Tier 1) and sections 11 and 12 (negotiation and transfer, outside
Tier 1 and implemented by Tier 2) of
`mc-dsp-tiers/docs/materials-commons-dsp-tier1.md` on branch
`docs/tier-model-after-2026-11-06`:

| Scenarios | Required behavior |
| --- | --- |
| `MET:01-01`, `CAT:01-01`–`03` | Discovery, catalogue, dataset retrieval and unknown dataset |
| `CN:01-04` | Direct agreement → verification → finalization |
| `CN:02-02`, `CN:02-03` | Consumer termination before/after agreement |
| `CN:03-01` | Reject termination of finalized negotiation |
| `TP:02-01`–`03`, `TP:02-05` | Consumer termination, completion, suspension and termination before start |
| `TP:03-01`–`06` | Invalid transitions from requested, suspended and terminated states |

Excluded scenarios and reasons:

- All `CN_C` and `TP_C`: consumer-role implementation, outside the provider profile.
- Negotiation scenarios involving offers/counter-offers: section 11.4 explicitly
  permits the initial implementation to use direct agreement instead.
- `CN:02-01`, `CN:02-07`, and `TP:01-*`: require the provider to spontaneously
  choose termination, suspension or completion at specific test-script moments.
  Tier 2 requires correct transition handling but does not require this business
  policy. These scenarios do not apply to the automatic public-data happy path.
- `TP:02-04`: upstream disables its consumer-resume scenario in the pinned image.
  Resume remains a Tier 2 requirement; this selection does not claim coverage of
  it. Likewise, profile-specific offer validation, data downloads, idempotency,
  callback failures, and DCAT-AP constraints need the project's own tests.

This is a reviewed subset of Eclipse DSP tests, not full DSP certification or
an exhaustive Tier 2 conformance suite. Review this manifest when the profile or
the pinned image changes; do not drop scenarios to accommodate failures.

## Fixtures and transport

The CI-only Python wrapper runs the normal server with an injected HTTPS sender,
created with `allow_private_callback_addresses=True` so that the provider admits
the TCK's loopback `callbackAddress`. Only callbacks to `https://localhost:8443/`
are sent; certificate verification stays enabled. Production keeps its default
callback admission policy, which refuses `localhost` and private addresses.

Before tests start, the wrapper issues one anonymous session token from the
application's own session issuer (with its default random per-process key) and
writes `Bearer <token>` as `dataspacetck.dsp.connector.http.headers.authorization`
in the generated configuration, replacing the `{}` placeholder in
`tck.properties`. The pinned TCK sends that value as the `Authorization` header
of every request to the provider; it has no scenarios with missing or wrong
tokens and does not check headers on the callbacks it receives. The wrapper then
prepares a finalized agreement, negotiated by that same session, through the
real negotiation methods with a fixture callback sink. Its actual identifier and the
published dataset/offer/format populate the transfer configuration. This is
fixture preparation, not a substitute for negotiation validation: selected CN
tests negotiate independently against Eclipse with real HTTPS callbacks.

The wrapper exposes a loopback-only test control route that sets the
connector's `automatic_progression` attribute (`ConnectorService`) before each
scenario. Four scenarios inspect
`REQUESTED` before a callback; those hold progression. All other scenarios use
normal automatic agreement/finalization/start. No protocol request, response,
assertion, or state-transition rule is rewritten. The control route is absent
from the production application.

The provider listens with TLS on loopback port 8000. The Java runner terminates
callback TLS on 8443 and forwards requests to Eclipse's HTTP listener on 8083.
Both peers trust the short-lived certificate generated for this run. Linux
Docker host networking makes loopback shared; no public ports or external
credentials are needed. Runtime configuration, the image digest and logs stay in
`build/tck`. Logs, a copy of the generated configuration with the session token
replaced by `<redacted>` (`tck.properties.redacted`) and the selection manifest
are uploaded; neither keys nor the token are artifacts.

## Local verification without Docker

The launcher can also run against an extracted, unmodified `/app/tck-runtime.jar`
from the pinned image using a local JDK. This exercises actual Eclipse tests and
HTTPS callbacks but does not establish that the GitHub Docker wrapper passes.
The first such run passed all 18 selected tests. The ordinary Python CI also
checks fixture preparation, selection constraints, and wrapper failure handling.
