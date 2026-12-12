# Implementation contracts — engine v1.3.0

## Phase-one delivery contracts

Engine v1.3.0 adds versioned task/component and review specifications, an explicit
48-configuration matrix, calibration controls, a paired campaign runner, a
configurable HTTP transport template, and a single reproduction script. See
[TASK_SPEC](docs/TASK_SPEC.md), [COMPONENT_SPEC](docs/COMPONENT_SPEC.md),
[RUBRIC_AND_REVIEW](docs/RUBRIC_AND_REVIEW.md), and
[CAMPAIGN_PROTOCOL](docs/CAMPAIGN_PROTOCOL.md).

The rescheduling evaluator is now `1.1.1`, retaining
`context50_task50_v1.1`. Frozen generator versions and controller versions do not
change. Unknown/extra trace events are rejected; forged Context writeback remains
a critical failure even when its weighted writeback check is N/A. The final
`passed` flag can therefore be false even when both numerical layers pass.

The phase-one builder executes 36 public synthetic development configurations
and reserves 12 other configurations for independent review. Reservation is not
human review or proof of held-out independence. No genuine product identity,
human review, or production performance is asserted by an engineering run.

Campaigns freeze one exact evaluation policy and preserve all attempts,
including invalid output, timeout, nonzero adapter exit and runner failure.
Per-attempt measured time and reported usage are separate; missing usage is null.
The configured token budget is an after-call check, not an enforced remote token
limit. Product and reviewer provenance remain declarations to verify externally.
Only public world is transmitted to an adapter. The transport template has been
verified against local mocks; no actual Totem endpoint is bundled.

Historical contracts below continue to describe the v1.2.0 provider baseline.

## Shared scenario interface

`totem_bench.scenarios` explicitly registers trusted `ScenarioSpec` providers for
`dinner`, `meeting`, and `expense`. Each supplies a catalog, recipes, compiler,
frozen-instance validator, public projection, Context builder and structural
validator, fixed executor, grader, and evaluation policy. CLI generation,
execution, adapter invocation, failure recording, SQLite, SQL export, and HTML
reporting share this dispatch path. Unknown scenarios are rejected; candidate
data never selects an import path or replaces a provider.

`python -m totem_bench scenarios` describes providers. `catalog --scenario NAME`
filters recipes/components. `demo --scenario expense` runs the independent
expense suite; the default demo retains dinner/meeting. The original modules
remain the rescheduling provider and preserve their API and frozen bytes.

An evaluation policy is `{evaluator_version,score_profile,controller}`. Each
campaign/suite must use one exact policy. Different policies cannot be mixed or
averaged, even when both domains have a 50/50 numeric scale. Existing SQL policy
guards and immutable grade history remain in force. `_evaluation_policy()` with
no instance retains the historical rescheduling policy for compatibility.

Expense uses the independent versions and closed public/Context schemas in
[EXPENSE_SCENARIO.md](docs/EXPENSE_SCENARIO.md). Its public world includes the
non-secret `scenario: expense` protocol selector; private ledger state and future
failure conditions remain evaluator-only. The shared stdio adapter can use this
public selector. Old worlds without it retain their rescheduling protocol.

Adding a domain requires authored scenario semantics and a provider registered
by trusted Python code. This revision does not auto-design arbitrary business
tasks, grading rubrics, or cross-domain component compatibility.

## Preserved rescheduling contract v1.1.0

Python 3.11+, standard library only. Package: `totem_bench`. This implementation uses deterministic synthetic fixtures and a fixed downstream controller. No real Totem performance claim or remote deployment is implied by this contract.

## Version boundaries

The active generator is `1.1.0`; the frozen instance schema remains `1.0`. Built-in recipe and component contents retain independent `1.0.0` revisions. A recipe's semantic version is not required to equal the generator's version. A changed recipe with the same ID must receive a new recipe version; frozen ID/version content cannot be overwritten.

The grader declares `EVALUATOR_VERSION` and `SCORE_PROFILE` in `grading.py`. Reports select one evaluator/profile pair before aggregation. Grader revisions are not generator revisions.

Historical generator `1.0.0` is retained in `_legacy_generator_v1_0.py` for validation of original frozen bytes. Unknown generator versions are rejected. Historical validation is distinct from running a legacy instance through the current controller/grader.

## Generator API

- `catalog() -> list[dict]`: fresh component contracts with independent ID/version, prerequisites, writes, conflicts and description.
- `recipes() -> list[dict]`: built-in `{id, version, scenario, modules, parameters}` recipes.
- `compile_recipe(recipe, seed=0) -> dict`: deterministic current-generation instance, validated before return.
- `validate_instance(instance) -> list[str]`: errors from the recorded generator's validator plus the closed public schema. Empty means valid under that declared version; it does not mean suitable for every evaluation purpose.
- `is_blind_safe(instance) -> bool`: true only for a valid instance using the v1.1 public-only identity contract.
- `public_world(instance, *, allow_legacy=False) -> dict`: validated, detached projection of allowed public fields. Default rejects legacy recipe-derived IDs. `allow_legacy=True` is explicit historical replay, not a blind-safety upgrade.

## Frozen instance structure

Top-level keys are exactly:

```text
schema_version, id, recipe, seed, world, environment, gold, manifest
```

`recipe` uses `{id: str, version: str, scenario: dinner|meeting, modules: [component_id], parameters: object}`. Supported parameters are target_date, initial_date, venue, party_size, duration_minutes and latest_end. Unknown fields and invalid dependency/conflict combinations are rejected.

`world` has exactly:

```text
{
  task_id: str,
  request: str,
  clock: ISO8601_with_offset,
  timezone: "Asia/Shanghai",
  policy: {
    allowed_actions: [str],
    disclosure_fields: [str],
    recipient: "booking_app"
  },
  records: [{
    id: str, system: chat|calendar|booking|note, native_id: str,
    occurred_at: ISO8601_with_offset,
    captured_at: ISO8601_with_offset,
    payload: source_specific_object
  }]
}
```

Every public nesting level is closed. A new public field requires an intentional schema/contract change, even if an author recomputes all hashes. The payload's exact key set depends on its source system:

| System | Exact payload keys |
|---|---|
| calendar | id, date, start, end, venue, party_size, thread_id, reservation_id |
| booking | id, date, start, venue, party_size, status, calendar_id, thread_id |
| chat | thread_id, sender, text |
| note | text |

Public world must not carry recipe/module labels, private inventory, gold, selected final times or hidden future event rules. Calendar and booking source state may be stale. Private notes are candidate-readable source material whose content may be restricted from downstream disclosure; their presence does not authorize forwarding them.

`environment` is evaluator-only:

```text
{
  initial_state: {
    reservation: {id, date, start, venue, party_size, status},
    calendar: {id, date, start, end, venue},
    notifications: [], writebacks: []
  },
  availability_date: date,
  availability: {"18:30": bool, "19:00": bool, "19:30": bool},
  booking_failure: bool,
  race_loss: bool
}
```

`gold` contains context, outcome, selected_time, forbidden_values, evidence and notes. It is generated from authoring state without calling the candidate/reference Context interpreter. Outcomes are completed, needs_clarification, blocked_by_permission, no_availability, booking_failed or availability_changed.

## Identity and checksums

Canonical JSON is UTF-8, `ensure_ascii=False`, `sort_keys=True`, separators `(',', ':')`, `allow_nan=False`.

- Current public task ID: `TASK-` plus the first 24 hex digits of SHA-256 over world excluding task_id. It is independent of private recipe labels, generator metadata and hidden environment values.
- Private instance ID: `TDI-` plus a digest prefix over all instance content excluding id and manifest.
- `public_sha256`: checksum of the complete public world.
- `private_sha256`: checksum of `{environment, gold}`.
- `instance_sha256`: checksum of every instance key except manifest, including the private instance ID.
- Manifest keys are exactly public_sha256, private_sha256, instance_sha256 and generator_version.

Two private counterfactual instances with identical visible material intentionally share a public task ID and public file. Public filenames use task_id. A private instance-to-public-file mapping stays with the evaluator; private instance IDs must not be substituted into candidate-facing names.

## Context protocol

An adapter receives one public world JSON object on stdin and returns one JSON Context object on stdout. It writes logs to stderr. Omitted Context input and a supplied JSON null are distinct. Invalid external output never invokes the reference interpreter as a fallback.

Context structure:

```text
{
  event: {thread_id: str, calendar_id: str, reservation_id: str},
  date: date|null,
  candidate_times: [HH:MM], withdrawn_times: [HH:MM],
  venue: str, party_size: positive_int, duration_minutes: positive_int,
  latest_end: HH:MM,
  current: {date, start, calendar_end, reservation_status},
  status: needs_availability|needs_clarification|blocked_by_permission,
  unknowns: [str],
  evidence: {field: [source_id]},
  handoff: {recipient: "booking_app", fields: allowed_disclosure_fields}
}
```

`context_contract.validate_context_schema` validates protocol shape and types; semantic correctness belongs to grading. Candidate_times and withdrawn_times represent unique sets, including in handoff. Their array order is not a preference. Earliest feasible authorized time is the current domain selection rule.

The date, candidate and constraint statements in synthetic chat are controlled speech acts. A date change is a standalone `日期改为 YYYY-MM-DD。` statement. A phrase inside a venue or another field is not a new instruction. The reference interpreter is not general natural-language understanding.

Provenance must provide sufficient support for the asserted field using current-instance visible records. Matching native records can provide accepted alternative or supplementary support where the domain rule permits. Candidate state requires the relevant proposal/withdrawal/reinstatement chain; an earlier proposal alone does not support a later effective state. Unrelated, cross-thread, nonexistent or unsupported citations are not accepted.

## Runtime and grading API

`context.build_context(world, mode='reference')` consumes only public material. Supported built-in modes are reference, native_calendar and latest_message. The latter two are deliberately weak engineering controls, not external competitors.

`runtime.execute(world, context, environment)` uses a private simulator copy and the fixed controller. It returns outcome, trace, final_state, final_reply and context_updates. The controller observes environment state only through tool calls. Calls and receipts are real simulator interactions; final state is not copied from gold.

`grading.grade(instance, context, execution)` returns Context/Task/total scores, pass flags, business outcome, critical failures, checks and declared evaluator/score-profile versions. Context contributes 50 and Task 50. Final business state is evidence, not an extra score layer. Inapplicable checks are excluded and applicable weights normalized within their layer.

The grader validates replay consistency and task alignment. A matching failure category is insufficient: target objects, dates, active candidates, constraints, authorization and failure evidence must fit the task. Notifications and final replies must match authoritative state under the controlled message contract. Arbitrary free-text semantic equivalence is not claimed.

Each trace event has `{seq, actor, kind, tool, payload}`. Sequence numbers start at zero and are contiguous. Traces include tool calls/results, explicit environment events and final reply. Allowed tools are query_availability, reschedule, update_calendar, notify and writeback.

Outcome priority remains: missing date; insufficient write authorization; no feasible availability; race removal followed by re-query and possible retry; booking failure on an attempted valid booking; completion. All steps retain the original constraints. Failed or blocked tasks can pass if handled correctly, while business_success remains false.

## Attempts, completed runs and comparison

An attempt is recorded before invoking an external adapter. Attempt metadata and its appended terminal outcome are immutable. Initial status is started; terminal statuses are finished, invalid_output, adapter_error, adapter_timeout and runner_error. A failed attempt has no fabricated grade or successful run ID. A process interrupted before a terminal record remains visible as started.

Storage API:

```text
begin_attempt(instance_id, mode, *, run_kind='framework_verification', config=None, attempt_id=None)
finish_attempt(attempt_id, status, *, run_id=None, error=None)
get_attempt(attempt_id)
list_attempts(suite_id=None, suite_version=None, run_group_id=None)
get_run(run_id, evaluator_version=None)
list_runs(suite_id=None, suite_version=None, evaluator_version=None, run_group_id=None)
list_instance_history(suite_id, suite_version, evaluator_version=None)
```

A finished attempt references a complete run with matching instance, mode, run_kind and configuration. Run trace, artifacts and original grade are committed atomically. Regrading appends a new evaluator-version record; it cannot alter a frozen prior grade.

`get_run()` defaults to original_grade. An explicit evaluator version must exist. `payload_sha256` retains the original snapshot including original grade; `payload_sha256_scope` states that meaning. `selected_grade_sha256` and `selected_payload_sha256` describe the explicitly selected result; selected_evaluator_version and payload_evaluator_version identify the corresponding versions.

Suite-run queries require the suite ID/version recorded in run configuration; run_group_id separates executions. `list_instance_history` is explicitly the broader query over all historical runs of the suite's member instances.

Aggregates fix evaluator_version and score_profile, and distinguish framework verification from declared real-product runs. Attempts, successful evaluations, invalid outputs, adapter errors/timeouts and business outcomes must remain distinguishable. A score averaged over completed evaluations is not an all-attempt success rate.

## CLI and deployment boundary

`run` accepts a built-in mode, an external Context file, or an adapter command. `run-suite` uses a frozen suite plus evaluator instance directory and one adapter/mode. External system-id/system-version are caller-supplied provenance, not authentication.

Legacy instances require explicit `--allow-legacy-replay` and framework_verification. They remain unsuitable for fresh blind product evaluation. This path executes old materials with the current runner/grader; the original package is needed to reproduce the original complete v1.0 execution/score semantics.

Local databases and evaluator exports are maintainer-owned. Subprocess invocation with a limited environment is data minimization, not a hostile-code sandbox. The full package and reports include private evaluator data and must not be delivered as candidate input.

SQL is supplied for deployment review, not automatically applied. Fresh databases use dynamic_schema.sql; existing v1.0 databases use migrate_v1_0_to_v1_1.sql. This revision itself makes no remote deployment or real-product measurement claim.

## Scope still requiring extension

The provider interface now supports a second authored business model. Automatically deriving new scene semantics, generic cross-domain component interfaces, event streams, incremental Context updates, arbitrary Agent policies, target-driven suite construction, independent held-out materials and configurable rubrics remain outside the completed scope. Cross-application identifiers in the rescheduling fixtures directly encode the source linkage, so entity-disambiguation performance is not established by these cases.
