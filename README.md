# mc-dsp-server
Prototype server for the Materials Commons tiers, in Python.

The Materials Commons tiers are publication levels of the Materials Commons data
space: Tier 0 is a static DCAT-AP catalogue with well-known discovery, Tier 1 is
a catalogue endpoint (the DSP catalogue schema and catalogue interaction, with
pagination and DCAT-AP on request by profile, but no negotiation or transfer),
and Tier 2 is the required DSP feature set. The specifications live in the
[`mc-dsp-tiers`](https://github.com/MaterialsCommons/mc-dsp-tiers) repository;
this server follows the branch `docs/tier-model-after-2026-11-06`. It is built
on `httk-serve` and `httk-store`.

## Packages

- `mc_server.tier0`: the DCAT-AP `GET` catalogue application (static-capable)
  and the `/.well-known/mc-dcat-ap` discovery document.
- `mc_server.tier1`: the catalogue endpoint: version discovery, the paginated
  catalogue request and the dataset request, with the DCAT-AP representation
  selected by an `Accept` profile parameter. `create_tier1_app` serves it
  standalone; a standalone Tier 1 makes no DSP conformance claim and has no
  negotiation or transfer routes.
- `mc_server.tier2`: the DSP provider: a catalogue plus contract negotiation
  and the transfer process (`MCDSPProvider`, `create_dsp_app`). It makes no
  DSP conformance claim: without consumer identity an agreement's `assignee`
  names the consumer's process rather than the party, and a transfer is not
  bound to the agreement's consumer. By default its
  catalogue admits only Tier 1-conforming datasets, so its single DSP version
  entry is also a Tier 1 entry. Given a `tier1_config`, the catalogue is split
  (Tier 1 Section 6): the provider's catalogue also holds datasets beyond Tier 1
  (here, one without a direct download, obtained through another DSP
  connector), and the Tier 1-conforming subset is served as a separate Tier 1
  catalogue listed under a second version entry with its own path. Both
  catalogues offer DCAT-AP by `Accept` profile; in the provider's catalogue a
  distribution beyond Tier 1 has no `dcat:downloadURL`, and the Tier 0
  companion of the Tier 1 catalogue is not listed.

Dependencies run one way: `tier2` → `tier1` → `tier0`. `tier1` never imports
`tier2`, and `tier2` serves the `tier1` catalogue code itself rather than a copy.

`mc_server.create_app` composes one deployment: the data files under `/files`,
a Tier 2 provider at `/dsp` whose catalogue holds all three example datasets
(the third is held at a partner's DSP connector, so it is beyond Tier 1), the
Tier 1 catalogue of the other two at `/dsp/tier1`, listed as the second entry
of `/dsp/.well-known/dspace-version`, the complete Tier 1 catalogue under the
DCAT-AP context at `/mc-dcat-ap/prototype/` as the Tier 0 companion, and Tier 0
discovery at the root pointing at `/dsp/tier1/.well-known/dspace-version`. Run
it with `mc-dsp-server` behind an HTTPS-terminating proxy.

## Development

Install the package with its development extras into a virtual environment:

```bash
python -m pip install -e .[dev,docs]
```

Common tasks are driven through `make`:

- `make lint` / `make format-check` — ruff (lint + format) and pydoclint.
- `make typecheck` / `make typecheck_pyright` — mypy and pyright.
- `make test` — the test suite for all tiers and the composed server.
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
