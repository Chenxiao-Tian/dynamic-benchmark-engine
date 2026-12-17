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
	$(PY) -m pytest -q checks --ignore=checks/test_browser.py --ignore=checks/test_context_browser.py --ignore=checks/test_merchant_browser.py --ignore=checks/test_pilot_browser.py
legacy-test:
	$(PY) -m unittest discover -s tests
	node --test demos/context-lab/tests/engine.test.cjs
	node probes/probe_legacy.cjs demos/context-lab/dist/engine.js
browser-test:
	$(PY) -m pytest -q checks/test_browser.py checks/review_browser.py checks/test_context_browser.py checks/test_merchant_browser.py checks/test_pilot_browser.py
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

.PHONY: context-check context-replay
context-check:
	@mkdir -p .local
	@set -eu; dir=$$(mktemp -d .local/context-XXXXXX); \
	$(PY) -m probes.responsive > "$$dir/trigger.json"; \
	cmp "$$dir/trigger.json" evidence/context/trigger.json; \
	$(PY) -m probes.context_confirm --out "$$dir/study" --split all --expect-policy fc0dcab211ac6773a1cff86f61115d8dd5e50bea68e01fc4289eeea375ea5c56 > "$$dir/selection.log"; \
	cmp "$$dir/study/summary.json" evidence/context/selection.json; \
	$(PY) -m probes.context_handoff --out "$$dir/ledger.json" > "$$dir/handoff.json"; \
	cmp "$$dir/handoff.json" evidence/context/handoff.json; \
	echo "Reproduced trigger, selection and handoff results in $$dir"

context-replay:
	@mkdir -p .local
	$(PY) -m probes.context_showcase --out .local/Totem_Context_Replay.html

# R3 is an explicit synthetic, loopback-only pilot. No production transport.
PILOT_PORT ?= 8765
.PHONY: pilot-demo pilot-preview pilot-check pilot-postgres pilot-load pilot-eval pilot-schema
pilot-demo:
	$(PY) -m dbe.local_pilot --port $(PILOT_PORT) --local-receiver
pilot-preview:
	$(PY) -m dbe.local_pilot --port $(PILOT_PORT)
pilot-schema:
	@mkdir -p .local
	@set -eu; dir=$$(mktemp -d .local/r3-schema-XXXXXX); \
	$(PY) -m probes.pilot_schema --out "$$dir/contracts.json"; \
	cmp "$$dir/contracts.json" engineering/r3/contracts.json
pilot-postgres:
	DBE_R3_PG=1 $(PY) -m pytest -q checks/test_context_store_r3.py checks/test_context_delivery_r3.py
pilot-check: pilot-schema
	@mkdir -p .local
	@set -eu; dir=$$(mktemp -d .local/r3-check-XXXXXX); \
	$(PY) -m probes.context_pilot --out "$$dir/matrix.json"; \
	$(PY) -m probes.pilot_traces --out "$$dir/receipts.json"; \
	$(PY) -m probes.merchant_matrix --out "$$dir/legacy70.json"; \
	echo "R3.1 synthetic evidence in $$dir"
.PHONY: pilot-roundtrip
pilot-roundtrip:
	@mkdir -p .local
	@set -eu; dir=$$(mktemp -d .local/r3-roundtrip-XXXXXX); \
	$(PY) -m probes.pilot_roundtrip --out "$$dir/roundtrip.json" > "$$dir/stdout.json"; \
	cmp "$$dir/roundtrip.json" "$$dir/stdout.json"; \
	echo "Merchant approvals, mobile requests, late withdrawals and superseded work verified in $$dir/roundtrip.json"
pilot-load:
	@mkdir -p .local
	@set -eu; dir=$$(mktemp -d .local/r3-load-XXXXXX); \
	$(PY) -m probes.pilot_load --out "$$dir/load.json"; echo "Local load evidence in $$dir"
pilot-eval:
	@mkdir -p .local
	@set -eu; dir=$$(mktemp -d .local/r3-eval-XXXXXX); \
	$(PY) -m probes.context_eval_next legacy --out "$$dir/legacy.json"; \
	$(PY) -m probes.context_eval_next replay --out "$$dir/replay.json"; \
	echo "Public synthetic regressions in $$dir"
.PHONY: pilot-wheel
pilot-wheel:
	@mkdir -p .local
	@set -eu; dir=$$(mktemp -d .local/r3-wheel-XXXXXX); \
	$(PY) -m pip wheel --disable-pip-version-check --no-deps --no-build-isolation --no-index . -w "$$dir"; \
	$(PY) -m pip install --disable-pip-version-check --no-deps --no-index --target "$$dir/site" "$$dir"/*.whl; \
	$(PY) -I scripts/smoke_r3.py "$$dir/site"

.PHONY: r32-showcase r32-check r32-eval r32-verify r32-postgres
r32-showcase:
	@mkdir -p .local
	@set -eu; dir=$$(mktemp -d .local/r32-demo-XXXXXX); \
	$(PY) -m probes.r32_showcase --out "$$dir/Totem_R32_Explorer.html"; \
	echo "Local replay: $$dir/Totem_R32_Explorer.html"

r32-check: pilot-check pilot-roundtrip
	$(PY) -m pytest -q checks/test_r32_*.py
	@mkdir -p .local
	@set -eu; dir=$$(mktemp -d .local/r32-check-XXXXXX); \
	$(PY) -m probes.r32_clock > "$$dir/clock.json"; \
	$(PY) -m probes.r32_confirmed_demo > "$$dir/confirmed.json"; \
	$(PY) -m probes.shadow_bridge > "$$dir/bridge.json"; \
	$(PY) -m probes.merchant_host > "$$dir/merchant.json"; \
	$(PY) -m checks.test_r32_delivery_design > "$$dir/fields.json"; \
	$(PY) -m checks.test_r32_delivery_windows > "$$dir/windows.json"; \
	echo "Isolated synthetic drills: $$dir"

r32-postgres: pilot-postgres
	DBE_R3_PG=1 $(PY) -m pytest -q checks/test_r32_delivery*.py checks/test_r32_merchant_host.py

BASELINE ?= ../R31
EVIDENCE ?= ../evidence32
r32-eval:
	@mkdir -p .local
	@set -eu; dir=$$(mktemp -d .local/r32-f-XXXXXX)/study; \
	$(PY) -m probes.r32_eval run --baseline "$(BASELINE)" --out "$$dir"; \
	echo "Paired predictions and results: $$dir"

r32-verify:
	$(PY) -m probes.r32_eval verify --baseline "$(BASELINE)" --out "$(EVIDENCE)/final" --prediction-digest 27687d331525bf1213c7a2ae51ba386ee9488f364b8db4fb402999f2f2bdb5e3
	$(PY) -m probes.r32_eval verify-archive --out "$(EVIDENCE)/initial" --prediction-digest 2efa1469b3ee16c054157034a6fc437b78ebb022f157dfe5503df73021d7a9c8 --summary-digest 684065b092673681ee2c1eb49d7b0980e717cd2899e3f6c974fee1117cccf7ee

.PHONY: r32-boundary
r32-boundary:
	@mkdir -p .local
	@set -eu; dir=$$(mktemp -d .local/r32-boundary-XXXXXX); \
	$(PY) -m probes.r32_approved_path > "$$dir/approved.json"; \
	$(PY) -m probes.r32_confirmed_demo > "$$dir/confirmed.json"; \
	$(PY) -m probes.r32_scope_matrix > "$$dir/scopes.json"; \
	echo "Synthetic approval, confirmation and scope checks: $$dir"

.PHONY: r33-check r33-lab r33-verify r33-language
R33_DATA ?= ../evidence33
r33-check:
	$(PY) -m pytest -q checks/test_r33_*.py
	@mkdir -p .local
	@set -eu; dir=$$(mktemp -d .local/r33-check-XXXXXX); \
	for probe in r33_approved r33_clock r33_confirmation portfolio33 r33_outcomes r33_dual; do \
	$(PY) -m probes.$$probe > "$$dir/$$probe.json"; done; \
	$(PY) -m probes.r33_lab --data "$$dir/r33_dual.json" --out "$$dir/Explorer.html"; \
	echo "R3.3 synthetic checks: $$dir"

r33-lab:
	@mkdir -p .local
	@set -eu; dir=$$(mktemp -d .local/r33-interactive-XXXXXX); \
	$(PY) -m probes.r33_lab --out "$$dir/Explorer.html"; \
	echo "Internal replay: $$dir/Explorer.html"

r33-verify:
	$(PY) -m probes.r32_eval verify --baseline "$(BASELINE)" --out "$(R33_DATA)/final/F33" --prediction-digest 6740e92032b18da628daee01c3a7d2cc5b4107c4e52f031a0b3c9a2cb111a044
	$(PY) -m probes.r32_eval verify-archive --out "$(R33_DATA)/F33" --prediction-digest d45fb9503c17f6488c075293adac15178ffcc86dae0cec5a156f640ca33d9f9a --summary-digest 56de530eae17da766e7254e5a6e702386f2f553b87ae7c2073241e88ffbf4bc0
	$(PY) -m probes.r32_eval verify-archive --out "$(R33_DATA)/revised/F33" --prediction-digest 758f56cf2c6086192f845592fd04f19376d8a07ee7ec283c965dad3d42600548 --summary-digest f37b08a8eefc8f340c3d80bc4b9ff99a93a3e62b8fffaebb49168796f629f595

r33-language:
	@mkdir -p .local
	@set -eu; dir=$$(mktemp -d .local/r33-language-XXXXXX); \
	pin=38a2f144ca71281a19b682f640a24b91616a1dafba4bec913c1775e18e722bd2; \
	$(PY) -I -B probes/horizon33.py --expect-script "$$pin" --root ../R32 --out "$$dir/old.json"; \
	$(PY) -I -B probes/horizon33.py --expect-script "$$pin" --root . --out "$$dir/new.json"; \
	$(PY) -I -B probes/horizon33.py --expect-script "$$pin" --compare "$$dir/old.json" "$$dir/new.json" --out "$$dir/paired.json"; \
	cmp "$$dir/new.json" "$(R33_DATA)/horizon/release.json"; \
	cmp "$$dir/old.json" "$(R33_DATA)/horizon/original.json"; \
	$(PY) -m probes.r33_closed > "$$dir/closed.json"; \
	echo "Language results and separate confirmation control: $$dir"

.PHONY: r34-check r34-lab
r34-check:
	$(PY) -m pytest -q checks/test_r34_*.py
	@mkdir -p .local
	@set -eu; dir=$$(mktemp -d .local/r34-check-XXXXXX); \
	$(PY) -m probes.r34_replay --out "$$dir/replay.json"; \
	$(PY) -m probes.r34_matrix > "$$dir/matrix.json"; \
	for action in prepare evaluate scan; do \
	$(PY) -m dbe.r34 "$$action" < "examples/r34/$$action.json" > "$$dir/$$action.json"; done; \
	for item in replay matrix prepare evaluate scan; do \
	cmp "$$dir/$$item.json" "evidence/r34/$$item.json"; done; \
	$(PY) -m probes.r34_lab --data "$$dir/replay.json" --out "$$dir/Explorer.html"; \
	cmp "$$dir/Explorer.html" demos/r34/Explorer.html; \
	echo "R3.4 reproducible synthetic checks: $$dir"

r34-lab:
	$(PY) -m probes.r34_replay --out .local/r34/replay.json
	$(PY) -m probes.r34_lab --data .local/r34/replay.json --out .local/r34/Explorer.html

.PHONY: r34-serve r34-storage
R34_PORT ?= 8034
r34-serve:
	$(PY) -m uvicorn dbe.r34_service:app --host 127.0.0.1 --port $(R34_PORT) --no-proxy-headers --no-access-log

r34-storage:
	$(PY) -m pytest -q checks/test_r34_ledger.py checks/test_r34_orders.py

.PHONY: r34-browser r34-pg-restore
r34-browser:
	$(PY) -m pytest -q checks/browser_r34.py

r34-pg-restore:
	$(PY) -m probes.r34_pg_restore
