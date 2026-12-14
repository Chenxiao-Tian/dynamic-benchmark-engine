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
	$(PY) -m pytest -q checks/test_browser.py checks/review_browser.py
postgres-test:
	$(PY) -m checks.pg_integration
integration-test: browser-test postgres-test
acceptance:
	$(PY) -m dbe acceptance
benchmark:
	@mkdir -p .local
	@set -e; dir=$$(mktemp -d .local/benchmark-XXXXXX)/study; \
	$(PY) -m dbe benchmark --out "$$dir"; \
	$(PY) -m probes.reproducibility "$$dir"
upgrade-test:
	$(PY) -m probes.upgrade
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
verify: lint test legacy-test integration-test acceptance replay benchmark

.PHONY: archive-audit upgrade-test
archive-audit:
	$(PY) -m dbe.archive evidence/study

.PHONY: field-test restore-drill deploy-test soak-test budget-test schema-check
field-test:
	@mkdir -p .local
	@set -e; trial=$$(mktemp -d .local/http-XXXXXX)/trial; \
	$(PY) -m probes.field_trial run --out "$$trial"; \
	$(PY) -m probes.field_trial verify --out "$$trial"
restore-drill:
	@mkdir -p .local
	$(PY) -m probes.restore_drill --postgres --output "$$(mktemp -d .local/restore-XXXXXX)/result.json"
deploy-test:
	@mkdir -p .local
	$(PY) -m probes.deploy --output "$$(mktemp -d .local/compose-XXXXXX)/result.json"
SOAK_SECONDS ?= 180
soak-test:
	@mkdir -p .local
	$(PY) -m probes.soak --seconds $(SOAK_SECONDS) --output "$$(mktemp -d .local/load-XXXXXX)/result.json"
budget-test:
	@mkdir -p .local
	@set -e; dir=$$(mktemp -d .local/budget-XXXXXX); \
	$(PY) -m probes.budget_study --out "$$dir/study"; \
	$(PY) -m dbe.archive "$$dir/study"; \
	cmp "$$dir/study/summary.json" evidence/budget/summary.json; \
	$(PY) -m probes.budget_delay --out "$$dir/delay"; \
	$(PY) -m dbe.archive "$$dir/delay"; \
	cmp "$$dir/delay/summary.json" evidence/budget/delay.json
schema-check:
	@mkdir -p .local
	@set -e; dir=$$(mktemp -d .local/schemas-XXXXXX); \
	$(PY) -m dbe schemas --out "$$dir"; \
	diff -ru engineering/schemas "$$dir"
