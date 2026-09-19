PYTHON ?= python3
DIST_DIR ?= dist

# Base URL of the published httk documentation site, used for cross-linking docs
# between httk repositories (read by docs/conf.py via HTTK_DOCS_BASE_URL).
DOCS_BASE_URL ?= https://docs.httk.org

.PHONY: docs docs-live docs-clean docs-inventories docs-lock docs-lock-check clean dist-clean format format-check typecheck typecheck_pyright lint test test_fastfail test-extended test-extended-fastfail validate

# --- Eclipse Dataspace Protocol TCK validation ----------------------------
TCK_IMAGE ?= eclipsedataspacetck/dsp-tck-runtime:latest
TCK_CONFIG ?= $(CURDIR)/tck.properties
TCK_LOG_DIR ?= $(CURDIR)/build/tck
TCK_TIMEOUT ?= 15m
# TCK_PORT/SERVER_PORT overrides must match tck.properties (dataspacetck.port and
# the ports in dataspacetck.dsp.connector.http.{url,base.url}).
TCK_PORT ?= 8083
SERVER_PORT ?= 8000
# public_base_url MUST be an absolute HTTPS origin (MCDSPProviderConfig rejects
# http); host.docker.internal makes emitted IRIs point back at the host the TCK
# container reaches. The server itself listens on plain HTTP at SERVER_PORT (run
# behind an HTTPS-terminating proxy in production), so the metadata it emits
# advertises https IRIs / HTTPS binding while the TCK reaches it over http --
# the known gap the validate target runs against.
SERVER_BASE_URL ?= https://host.docker.internal:$(SERVER_PORT)

docs: docs-clean
	HTTK_DOCS_BASE_URL=$(DOCS_BASE_URL) $(PYTHON) -m sphinx -E -a -b html -W --keep-going docs docs/_build/html

docs-live:
	HTTK_DOCS_BASE_URL=$(DOCS_BASE_URL) sphinx-autobuild docs docs/_build/html

docs-clean:
	rm -rf docs/_build docs/reference/autoapi docs/examples

# Refresh the committed intersphinx inventories (the one docs task that uses the
# network); docs builds themselves resolve against these vendored files offline.
docs-inventories:
	curl -fsSL https://docs.python.org/3/objects.inv -o docs/_inventories/python.inv
	# Requires a committed, current docs/requirements.lock; dependency release docs must be published.
	$(PYTHON) -m httk.core.docs lock-check
	$(PYTHON) -m httk.core.docs refresh-inventories --base-url $(DOCS_BASE_URL) --channel release

# Regenerate the portable documentation lock (network target).
docs-lock:
	$(PYTHON) -m httk.core.docs lock

# Verify the lock in a clean environment and run the strict documentation build
# (network target; the lock installation and build are intentionally transparent).
docs-lock-check: docs-clean
	@set -eu; \
	check_dir=$$(mktemp -d "$${TMPDIR:-/tmp}/mc-dsp-server-docs-lock-check.XXXXXX"); \
	trap 'rm -rf "$$check_dir"' EXIT; \
	env -u PYTHONPATH -u PYTHONHOME $(PYTHON) -m venv "$$check_dir/venv"; \
	env -u PYTHONPATH -u PYTHONHOME "$$check_dir/venv/bin/python" -m pip install -r docs/requirements.lock; \
	env -u PYTHONPATH -u PYTHONHOME "$$check_dir/venv/bin/python" -m pip check; \
	env -u PYTHONPATH -u PYTHONHOME "$$check_dir/venv/bin/python" -m pip install . --no-deps --no-build-isolation; \
	env -u HTTK_DOCS_VERSION -u PYTHONPATH -u PYTHONHOME HTTK_DOCS_BASE_URL="$(DOCS_BASE_URL)" \
		"$$check_dir/venv/bin/python" -m sphinx -E -a -b html -W --keep-going docs "$$check_dir/html"

dist-clean:
	rm -rf build $(DIST_DIR) src/mc_dsp_server.egg-info

clean: docs-clean dist-clean
	find . -name "*.pyc" -print0 | xargs -0 rm -f
	find . -name "*~" -print0 | xargs -0 rm -f
	find . -name "__pycache__" -print0 | xargs -0 rm -rf

format:
	$(PYTHON) -m ruff check src tests --fix
	$(PYTHON) -m ruff format src tests

format-check: lint
	$(PYTHON) -m ruff format --check src tests

lint:
	$(PYTHON) -m ruff check src tests
	pydoclint --quiet src

typecheck_pyright:
	$(PYTHON) -m pyright

typecheck:
	$(PYTHON) -m mypy

MEMGUARD = $(PYTHON) -m httk.core.memguard --max-rss-gb $(or $(HTTK_TEST_MAX_RSS_GB),$(1)) --

test:
	$(call MEMGUARD,8) $(PYTHON) -m pytest

test_fastfail:
	$(call MEMGUARD,8) $(PYTHON) -m pytest -q -x

test-extended:
	HTTK_TEST_PROFILE=extended $(call MEMGUARD,24) $(PYTHON) -m pytest -q -m ""

test-extended-fastfail:
	HTTK_TEST_PROFILE=extended $(call MEMGUARD,24) $(PYTHON) -m pytest -q -m "" -x

check: format-check typecheck typecheck_pyright test

ci: format-check typecheck typecheck_pyright test_fastfail

# Run every test packaged in the upstream image (including consumer scenarios).
# Eclipse's launcher can exit zero on test failures: also check its summary.
validate:
	@set -eu; \
	mkdir -p "$(TCK_LOG_DIR)"; \
	container_name=mc-dsp-tck-$$$$; \
	server_pid=; \
	cleanup() { \
		docker rm -f "$$container_name" >/dev/null 2>&1 || true; \
		if [ -n "$$server_pid" ]; then \
			kill "$$server_pid" 2>/dev/null || true; \
			wait "$$server_pid" 2>/dev/null || true; \
		fi; \
	}; \
	trap cleanup EXIT; \
	trap 'exit 130' INT; \
	trap 'exit 143' TERM; \
	docker pull "$(TCK_IMAGE)"; \
	docker image inspect --format '{{json .RepoDigests}}' "$(TCK_IMAGE)" >"$(TCK_LOG_DIR)/image.log"; \
	echo "starting mc-dsp-server on 0.0.0.0:$(SERVER_PORT) (base $(SERVER_BASE_URL))"; \
	MC_SERVER_BASE_URL="$(SERVER_BASE_URL)" MC_DSP_HOST=0.0.0.0 MC_DSP_PORT="$(SERVER_PORT)" \
		$(PYTHON) -c 'from mc_server.server import main; main()' >"$(TCK_LOG_DIR)/server.log" 2>&1 & \
	server_pid=$$!; \
	echo "waiting for readiness at /dsp/.well-known/dspace-version ..."; \
	ready=0; \
	for _ in $$(seq 1 60); do \
		if curl --max-time 2 -fsS -o /dev/null "http://127.0.0.1:$(SERVER_PORT)/dsp/.well-known/dspace-version"; then ready=1; break; fi; \
		kill -0 "$$server_pid" 2>/dev/null || { echo "mc-dsp-server exited before readiness" >&2; exit 1; }; \
		sleep 1; \
	done; \
	[ "$$ready" = 1 ] || { echo "mc-dsp-server did not become ready" >&2; exit 1; }; \
	echo "running DSP TCK ..."; \
	if timeout --kill-after=10s "$(TCK_TIMEOUT)" docker run --rm --name "$$container_name" \
		--add-host "host.docker.internal:host-gateway" \
		-p "$(TCK_PORT):$(TCK_PORT)" \
		--mount type=bind,source="$(TCK_CONFIG)",target=/etc/tck/config.properties,readonly \
		"$(TCK_IMAGE)" >"$(TCK_LOG_DIR)/validator.log" 2>&1; then status=0; else status=$$?; fi; \
	cat "$(TCK_LOG_DIR)/validator.log"; \
	echo "TCK exit status: $$status"; \
	[ "$$status" -eq 0 ] || exit "$$status"; \
	$(PYTHON) tools/check_tck_report.py "$(TCK_LOG_DIR)/validator.log"
