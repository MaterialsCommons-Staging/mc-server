# Development

Install the package with its development extras into a virtual environment:

```bash
python -m pip install -e .[dev]
```

Common tasks are driven through `make`:

- `make lint` / `make format-check` — ruff (lint + format) and pydoclint.
- `make typecheck` / `make typecheck_pyright` — mypy and pyright.
- `make test` — the test suite for all tiers and the prototype composition.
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
in [`docs/`](https://github.com/MaterialsCommons-Staging/mc-server/tree/main/docs). The docs build runs through [uv](https://docs.astral.sh/uv/)
at the versions pinned in the `Makefile`, independently of the package's own
environment. Docstrings use Sphinx field lists (`:param:`, `:return:`,
`:raises:`) and refer to other objects by full path, as
`` [`name`][<full path>] ``.

The `Deploy docs` workflow builds the site on pull requests and deploys it with
[mike](https://github.com/squidfunk/mike) to the `gh-pages` branch: `main` as
the `dev` version, and a `vX.Y.Z` tag as version `X.Y.Z` with the `latest`
alias. GitHub Pages must serve the `gh-pages` branch. Until the first stable
release tag, only `/dev/` exists and the site root does not resolve.
