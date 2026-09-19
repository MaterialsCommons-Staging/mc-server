# mc-dsp-server
Prototype simplified DSP server in Python

Prototype implementation of the Materials Commons DSP Tier-1 and DCAT-AP GET
Tier-1 protocols. The protocol specifications themselves live in the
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
- `make test` — the Tier-1 test suite.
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

The `DSP TCK validation` GitHub workflow runs on pushes to `main`, pull requests
targeting `main` or `develop`, and manual dispatch. It installs released runtime
dependencies, starts this checkout's server, and runs `make validate` on an Ubuntu
runner with Docker. The ordinary Python CI remains a separate job.

To reproduce on a Linux host with Docker, GNU `timeout`, and the package installed:

```bash
make validate PYTHON=python
```

The target pulls `eclipsedataspacetck/dsp-tck-runtime:latest`, waits for DSP
discovery readiness, and mounts `tck.properties` read-only. Port 8000 exposes
the server to the container; port 8083 exposes the TCK callback listener to the
host. The container addresses the host as `host.docker.internal`; host-side
callbacks use `localhost:8083`. Keep configuration URLs and ports in sync when
overriding `SERVER_PORT`, `SERVER_BASE_URL`, `TCK_PORT`, or `TCK_CONFIG`.

Validation is bounded by `TCK_TIMEOUT` (default 15 minutes), with a 30-minute
workflow limit. The target cleans up its server and container on exit. It retains
server output, validator output, and the image digest under `build/tck/`; GitHub
uploads these and the target's combined output even on failure. `TCK_IMAGE` can
be overridden with a tag or digest to reproduce a particular run.

Eclipse's launcher can exit successfully despite failing tests, so the target
also requires a completed console summary with at least one passed test, zero
failed tests, and the explicit success marker. Missing or changed report formats
fail the gate rather than silently passing.

This is a compatibility gate, not a claim of conformance. The upstream image
runs its entire suite, including consumer scenarios unsupported by this
provider-only prototype. Negotiation/transfer scenario fixtures still need
alignment, and the HTTP callback in the supplied configuration conflicts with
the server's HTTPS-only callback policy. These failures are deliberately visible
in CI; the validator is not mocked or marked `continue-on-error`. The sample
server also advertises HTTPS identifiers while listening on plain HTTP here.
Passing the Python tests does not establish that the external TCK passes.

Upstream: [Eclipse DSP TCK configuration and Docker instructions](https://github.com/eclipse-dataspacetck/dsp-tck).
