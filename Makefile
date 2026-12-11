PYTHON ?= python3
DIST_DIR ?= dist

# The documentation site is built with zensical and mkdocstrings-python through
# uv, as in mc-dsp-tiers; .github/workflows/docs.yml pins the same versions.
# Override on the command line, e.g. `make docs ZENSICAL_VERSION=0.0.47`.
ZENSICAL_VERSION ?= 0.0.46
MKDOCSTRINGS_PYTHON_VERSION ?= 2.0.11
ZENSICAL := uvx --with mkdocstrings-python==$(MKDOCSTRINGS_PYTHON_VERSION) zensical@$(ZENSICAL_VERSION)

.PHONY: docs docs-live docs-clean check-extensions check-references clean dist-clean format format-check typecheck typecheck_pyright lint test test_fastfail test-extended test-extended-fastfail validate

# Pinned Eclipse image and reviewed scenarios are configured in tools/tck/.
TCK_LOG_DIR ?= $(CURDIR)/build/tck
TCK_TIMEOUT ?= 15m

DOCS_LOG ?= build/docs.log

# Check the restated extensions, build the site, and fail on docstring warnings or
# unresolved references, neither of which fails a Zensical build (what CI runs).
docs: check-extensions
	@mkdir -p $(dir $(DOCS_LOG))
	$(ZENSICAL) build --clean > $(DOCS_LOG) 2>&1 || { cat $(DOCS_LOG); exit 1; }
	@cat $(DOCS_LOG)
	@if grep -q '^griffe:' $(DOCS_LOG); then echo "docstring warnings above" >&2; exit 1; fi
	@$(MAKE) --no-print-directory check-references

# Serve the documentation site locally with live reload.
docs-live:
	$(ZENSICAL) serve

# zensical.toml restates Zensical's default Markdown extensions; check it still does.
check-extensions:
	uv run --no-project --with zensical==$(ZENSICAL_VERSION) scripts/check_markdown_extensions.py

# Zensical leaves a cross-reference that does not resolve as literal text and
# still reports success; fail on any that survived the build.
check-references:
	$(PYTHON) scripts/check_references.py

docs-clean:
	rm -rf site

dist-clean:
	rm -rf build $(DIST_DIR) src/mc_server.egg-info

clean: docs-clean dist-clean
	find . -name "*.pyc" -print0 | xargs -0 rm -f
	find . -name "*~" -print0 | xargs -0 rm -f
	find . -name "__pycache__" -print0 | xargs -0 rm -rf

format:
	$(PYTHON) -m ruff check src tests tools startup_prototype.py --fix
	$(PYTHON) -m ruff format src tests tools startup_prototype.py

format-check: lint
	$(PYTHON) -m ruff format --check src tests tools startup_prototype.py

lint:
	$(PYTHON) -m ruff check src tests tools startup_prototype.py
	pydoclint --quiet src startup_prototype.py

typecheck_pyright:
	$(PYTHON) -m pyright

typecheck:
	$(PYTHON) -m mypy

test:
	$(PYTHON) -m pytest

test_fastfail:
	$(PYTHON) -m pytest -q -x

test-extended:
	$(PYTHON) -m pytest -q -m ""

test-extended-fastfail:
	$(PYTHON) -m pytest -q -m "" -x

check: format-check typecheck typecheck_pyright test

ci: format-check typecheck typecheck_pyright test_fastfail

# Run the reviewed provider scenarios against the TLS-enabled CI fixtures.
validate:
	PYTHON="$(PYTHON)" TCK_LOG_DIR="$(TCK_LOG_DIR)" TCK_TIMEOUT="$(TCK_TIMEOUT)" bash tools/tck/run.sh
