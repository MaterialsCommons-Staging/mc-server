# Tier-1 Eclipse TCK selection

`make validate` runs unchanged tests from the Eclipse image pinned in `run.sh`.
`Tier1Tck.java` uses the TCK's JUnit discovery filter to select the IDs in
`scenarios.txt` **before execution**. Failures are never removed from a report.
Each selected ID must discover exactly one test and pass it; missing, disabled,
aborted, and failed tests all fail validation.

The selection follows Materials Commons DSP Tier 1 sections 6, 7, 11, and 12
in `mc-dsp-tiers/docs/materials-commons-dsp-tier1.md`:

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
  Tier 1 requires correct transition handling but does not require this business
  policy. These scenarios do not apply to the automatic public-data happy path.
- `TP:02-04`: upstream disables its consumer-resume scenario in the pinned image.
  Resume remains a Tier-1 requirement; this selection does not claim coverage of
  it. Likewise, profile-specific offer validation, data downloads, idempotency,
  callback failures, and DCAT-AP constraints need the project's own tests.

This is a reviewed subset of Eclipse DSP tests, not full DSP certification or
an exhaustive Tier-1 conformance suite. Review this manifest when the profile or
the pinned image changes; do not drop scenarios to accommodate failures.

## Fixtures and transport

The CI-only Python wrapper runs the normal server with an injected HTTPS sender.
Only callbacks to `https://localhost:8443/` are allowed; certificate verification
stays enabled. Production keeps its default public-address callback policy.

Before tests start, the wrapper prepares a finalized agreement through the real
negotiation methods with a fixture callback sink. Its actual identifier and the
published dataset/offer/format populate the transfer configuration. This is
fixture preparation, not a substitute for negotiation validation: selected CN
tests negotiate independently against Eclipse with real HTTPS callbacks.

The wrapper exposes a loopback-only test control route to select the existing
`automatic_progression` setting before each scenario. Four scenarios inspect
`REQUESTED` before a callback; those hold progression. All other scenarios use
normal automatic agreement/finalization/start. No protocol request, response,
assertion, or state-transition rule is rewritten. The control route is absent
from the production application.

The provider listens with TLS on loopback port 8000. The Java runner terminates
callback TLS on 8443 and forwards requests to Eclipse's HTTP listener on 8083.
Both peers trust the short-lived certificate generated for this run. Linux
Docker host networking makes loopback shared; no public ports or credentials
are needed. Runtime configuration, the image digest and logs stay in `build/tck`.
Logs, the generated configuration and the selection manifest are uploaded;
keys are not artifacts.

## Local verification without Docker

The launcher can also run against an extracted, unmodified `/app/tck-runtime.jar`
from the pinned image using a local JDK. This exercises actual Eclipse tests and
HTTPS callbacks but does not establish that the GitHub Docker wrapper passes.
The first such run passed all 18 selected tests. The ordinary Python CI also
checks fixture preparation, selection constraints, and wrapper failure handling.
