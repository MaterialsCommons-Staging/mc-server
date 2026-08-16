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

The `httk` dependencies (`httk-core`, `httk-store`, `httk-serve`) resolve from
the shared workspace virtual environment when the package is installed. When
running the `make` targets against in-tree sibling checkouts instead of
installed distributions, export the cross-repo source paths first:

```bash
export PYTHONPATH=src:../httk-core/src:../httk-serve/src:../httk-store/src
```
