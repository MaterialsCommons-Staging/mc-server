# mc-dsp-server
Prototype simplified DSP server in Python

Prototype implementation of the Materials Commons DSP Tier 2 and DCAT-AP GET
Tier 2 protocols. The protocol specifications themselves live in the
[`mc-dsp-tiers`](https://github.com/MaterialsCommons/mc-dsp-tiers) repository;
this repository is the runnable server built on top of `httk-serve` and
`httk-store`.

## Development

Install the package with its development extras into a virtual environment:

```bash
python -m pip install -e .[dev,docs]
```

Common tasks are driven through `make`:

- `make lint` / `make format-check` — ruff (lint + format) and pydoclint.
- `make typecheck` / `make typecheck_pyright` — mypy and pyright.
- `make test` — the Tier 2 test suite.
- `make check` — the full local gate (format-check, typecheck, test).
- `make docs` — build the documentation site strictly (`-W`).
- `make validate` — run the real Eclipse DSP TCK Docker image against the server.

The `httk` dependencies (`httk-core`, `httk-store`, `httk-serve`) resolve from
the shared workspace virtual environment when the package is installed. When
running the `make` targets against in-tree sibling checkouts instead of
installed distributions, export the cross-repo source paths first:

```bash
export PYTHONPATH=src:../httk-core/src:../httk-serve/src:../httk-store/src
```

## Eclipse DSP TCK

The `DSP TCK validation` GitHub workflow runs `make validate` on pushes to
`main`, pull requests targeting `main` or `develop`, and manual dispatch.
It runs **18 reviewed provider scenarios** from a pinned Eclipse image:
metadata/catalogue, direct-agreement negotiation, consumer-driven transfers,
and invalid-state checks. Consumer-role and optional offer-branch tests are
excluded during discovery, not suppressed after execution.

See [the scenario mapping and fixture design](tools/tck/README.md) for the exact
scope and coverage limitations. A pass is not a claim of full DSP certification
or exhaustive Materials Commons Tier 2 conformance.

On Linux with Docker, JDK 21, OpenSSL, curl, GNU timeout, and this package installed:

```bash
make validate PYTHON=python
```

The harness uses verified TLS for both the provider and callbacks, prepares a
real finalized agreement fixture, and uses Linux host networking on loopback
ports 8000, 8083 and 8443. No production HTTPS or callback restrictions are
weakened. The CI-only control routes are absent from the normal server.

The target has a 15-minute validator timeout and cleans up its processes and
container. GitHub retains server/validator output and the image digest as the
`dsp-tck-log` artifact even on failure. Missing, skipped, aborted, or failed
selected tests fail the gate. The Python checks remain independent of Docker.

Upstream: [Eclipse DSP TCK](https://github.com/eclipse-dataspacetck/dsp-tck) and
[TCK discovery filters](https://github.com/eclipse-dataspacetck/tck-common).
