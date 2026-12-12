PYTHON ?= python3.12
VENV ?= .venv
PY := $(VENV)/bin/python
PORT ?= 8000
.PHONY: setup dev demo test integration-test browser-test postgres-test acceptance benchmark replay report verify lint schemas preview legacy-test
setup:
	$(PYTHON) -m venv $(VENV)
	$(PY) -m pip install --disable-pip-version-check -r requirements.lock
	$(PY) -m pip install --no-build-isolation --no-deps .
	$(PY) -m pip check
dev demo:
	$(PY) -m uvicorn dbe.api:app --host 127.0.0.1 --port $(PORT) --no-access-log
test:
	$(PY) -m pytest -q checks --ignore=checks/test_browser.py
legacy-test:
	$(PY) -m unittest discover -s tests
	node --test demos/context-lab/tests/engine.test.cjs
	node probes/probe_legacy.cjs demos/context-lab/dist/engine.js
browser-test:
	$(PY) -m pytest -q checks/test_browser.py
postgres-test:
	$(PY) -m checks.pg_integration
integration-test: browser-test postgres-test
acceptance:
	$(PY) -m dbe acceptance
benchmark:
	$(PY) -m dbe benchmark
replay:
	$(PY) -m dbe replay
	$(PY) probes/check_e01.py evidence/e01/trace.json evidence/e01/receipts.json
report:
	$(PY) -m dbe report
schemas:
	$(PY) -m dbe schemas --out engineering/schemas
preview:
	$(PY) -m probes.screens
lint:
	$(PY) -m ruff check dbe examples/sut checks probes
	$(PY) -m ruff format --check dbe examples/sut checks probes
	$(PY) -m mypy --explicit-package-bases --follow-imports=silent dbe examples/sut
verify: lint test legacy-test integration-test acceptance replay benchmark archive-audit

.PHONY: archive-audit
archive-audit:
	$(PY) -m dbe.archive evidence/study
