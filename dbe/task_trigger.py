"""Bounded task trigger. No candidate, grade, reference, or persistence input.

The independent streaming detector supplies fact/authority transitions. Task
goals are frozen by two readers before this comparison. Emit requests review,
never delivery. The caller must invalidate outstanding work *before* review
even on stop or clarify. A skipped event cannot revive a previous decision.
"""

from collections import defaultdict
from dataclasses import asdict
from typing import Any

from .context_profiles import PROFILES
from .context_types import Task
from .detect import PARSERS, Cell, Tracker
from .r3_contract import VERSION, Goal
from .wire import digest


def _meaning(goal: Goal) -> dict[str, Any]:
    return dict(
        activity=goal.activity,
        required=sorted(goal.required),
        optional=sorted(goal.optional),
        forbidden=sorted(goal.forbidden),
        expected=goal.expected,
        unclear=sorted(goal.unclear),
        # Canonical equality constraints live in Goal.expected. Numeric bounds,
        # exclusions and preference values are not expressible there. Only use
        # their semantic fingerprint, never the arbitrary wording of reasons.
        constraints=goal.reasons.get("__constraints__"),
    )


def _watch(*goals: Goal) -> set[str]:
    return {field for goal in goals for field in goal.required + goal.optional}


def _state(task: Task, at: str) -> tuple[dict[str, Cell], bool]:
    fields = list(PROFILES[task.scene].labels)
    spec = task.model_dump(include={"principal", "recipient", "purpose", "entity"})
    tracker = Tracker(dict(spec, fields=fields), PARSERS["hybrid"])
    versions: dict[str, str] = {}
    deliveries: dict[str, str] = {}
    ambiguous = False
    for row in sorted(task.observations, key=lambda r: (r.available_at, r.id)):
        if (
            row.available_at > at
            or row.entity != task.entity
            or tracker.scope not in row.access
        ):
            continue
        event = row.model_dump()
        payload = digest(row.model_dump(exclude={"id", "observed_at", "available_at"}))
        identity = digest(event)
        if (
            deliveries.setdefault(row.id, identity) != identity
            or versions.setdefault(row.event_id, payload) != payload
        ):
            ambiguous = True
            continue
        if row.event_id in tracker.seen:
            continue
        op, values = tracker.parser(row.text)
        if (
            (row.kind == "permission" and op not in {"撤销授权", "恢复授权"})
            or (op in {"撤销授权", "恢复授权"} and any(values.values()))
            or not op
        ):
            ambiguous = True
            continue
        if row.valid_from <= at and (not row.valid_to or row.valid_to > at):
            reason = tracker.apply(event, at, "arrival", [])
            if reason == "unrecognized":
                ambiguous = True
    return {field: tracker.cell(field) for field in fields}, ambiguous


def _window_changes(
    task: Task, fields: set[str], before: dict[str, Cell]
) -> list[dict[str, Any]]:
    """Recover missed material boundaries even if the two endpoints match.

    Sweep starts and expiries once, including context active at the watermark.
    A second is atomic. No historical packet can be authorized by this scan.
    A permission interruption invalidates the entire unprocessed interval.
    """
    lower = task.previous_at
    if not lower or not fields:
        return []
    labels = [k for k in PROFILES[task.scene].labels if k in fields]
    spec = task.model_dump(include={"principal", "recipient", "purpose", "entity"})
    tracker = Tracker(dict(spec, fields=labels), PARSERS["hybrid"])
    bounds: dict[str, list[tuple[str, dict[str, Any]]]] = defaultdict(list)
    seen: set[str] = set()
    for row in sorted(task.observations, key=lambda r: (r.available_at, r.id)):
        start = max(row.available_at, row.valid_from)
        end = row.valid_to
        if (
            row.entity != task.entity
            or tracker.scope not in row.access
            or start >= task.at
            or (end and end <= max(lower, start))
            or row.event_id in seen
        ):
            continue
        seen.add(row.event_id)
        event = row.model_dump()
        bounds[start].append(("arrival", event))
        if end and end < task.at:
            bounds[end].append(("end", event))
    previous = {k: before[k] for k in labels}
    changes = []
    for at, events in sorted(bounds.items()):
        for phase, event in events:
            tracker.apply(event, at, phase, [])
        if at <= lower:
            continue
        current = {key: tracker.cell(key) for key in labels}
        delta = [k for k in labels if current[k] != previous[k]]
        if delta:
            reason = "dependency_changed"
            if any(current[k].status == "withheld" for k in delta):
                reason = "revoked"
            elif any(current[k].status == "unknown" for k in delta):
                reason = "evidence_inactive"
            changes.append({"at": at, "fields": delta, "reason": reason})
        previous = current
    return changes


def decide(
    task: Task,
    goal: Goal,
    audit: Goal,
    previous_goal: Goal | None = None,
    previous_audit: Goal | None = None,
) -> dict[str, Any]:
    """Return a deterministic transition with a redacted dependency digest."""
    now, invalid = _state(task, task.at)
    before, invalid_before = (
        _state(task, task.previous_at) if task.previous_at else ({}, False)
    )
    current = (_meaning(goal), _meaning(audit))
    old = (previous_goal or goal, previous_audit or audit)
    prior = tuple(_meaning(g) for g in old)
    watched = _watch(goal, audit)
    previous_fields = _watch(*old) if task.previous_at else set()
    related = watched | previous_fields
    window = (
        _window_changes(task, previous_fields, before)
        if not (invalid or invalid_before)
        else []
    )
    touched = {key for step in window for key in step["fields"]}
    changed = [
        k
        for k in now
        if k in related and (now[k] != before.get(k, Cell()) or k in touched)
    ]
    scope = task.model_dump(
        include={"scene", "entity", "principal", "recipient", "purpose"}
    )
    snapshot = digest(
        [
            VERSION,
            scope,
            current,
            {k: asdict(v) for k, v in now.items() if k in watched},
            invalid,
            window,
        ]
    )
    goal_changes = [
        key
        for key in current[0]
        if task.previous_at and any(current[i][key] != prior[i][key] for i in (0, 1))
    ]
    conflicts = sorted(set(goal.required) ^ set(audit.required))
    denied = sorted(set(goal.forbidden) | set(audit.forbidden))

    def result(action: str, reason: str) -> dict[str, Any]:
        return dict(
            action=action,
            reason=reason,
            changed=changed,
            window_changes=window,
            goal_changes=goal_changes,
            requirement_conflict=conflicts,
            denied=denied,
            emit=action in {"start", "replan", "refresh"},
            invalidate=action != "skip",
            snapshot_id=snapshot,
            signal=task.signal,
            at=task.at,
            previous_at=task.previous_at,
        )

    if any(now[k].status == "withheld" for k in now if k in related) or any(
        row["reason"] == "revoked" for row in window
    ):
        return result("stop", "revoked")
    if invalid:
        return result("clarify", "ambiguous_source")
    required = set(goal.required + audit.required)
    if any(
        k in previous_fields
        and before[k].status == "known"
        and now[k].status == "unknown"
        for k in changed
        if k in required
    ):
        return result("stop", "evidence_inactive")
    if not task.brief.strip() and not task.requirements:
        return result("clarify", "missing_goal")
    # An optional alternative must never resolve a disagreement about a hard
    # requirement. This gate applies to submitted papers as well as drafts.
    if conflicts or required.intersection(denied):
        return result("clarify", "conflict")
    if not required:
        return result("clarify", "missing_goal")
    if (
        goal.unclear
        or audit.unclear
        or (related | set(goal.forbidden + audit.forbidden)) - now.keys()
    ):
        return result("clarify", "unresolved_goal")
    if any(now[k].status != "known" for k in required):
        return result("clarify", "unresolved_evidence")
    if any(
        now[k].value != value
        for reader in (goal, audit)
        for k, value in reader.expected.items()
    ):
        return result("clarify", "expectation_conflict")
    if not task.previous_at:
        return result("start", "initial_goal")
    if task.signal == "goal" and (previous_goal is None or previous_audit is None):
        return result("clarify", "missing_prior_goal")
    if goal_changes or invalid_before:
        return result("replan", "goal_changed" if goal_changes else "source_resolved")
    if changed:
        return result("refresh", "dependency_changed")
    return result("skip", "unchanged")
