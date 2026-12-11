# Eclipse DSP TCK

The `DSP TCK validation` GitHub workflow runs `make validate` on pushes to
`main`, pull requests targeting `main` or `develop`, and manual dispatch.
It validates the Tier 2 provider with **18 reviewed provider scenarios** from a
pinned Eclipse image: metadata/catalogue (the Tier 2 provider's own catalogue,
from the connector root `/dsp`), direct-agreement negotiation, consumer-driven transfers, and
invalid-state checks. Consumer-role and optional offer-branch tests are
excluded during discovery, not suppressed after execution.

See [the scenario mapping and fixture design](https://github.com/MaterialsCommons-Staging/mc-server/blob/main/tools/tck/README.md) for the exact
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
