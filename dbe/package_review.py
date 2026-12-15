"""R3.2 internal adjudication. No side effects, no hints to the supplier."""

from typing import Any

from .context import _gate, _scenario, _snapshot
from .context_types import Candidate, Task
from .d32_evidence import cites_mixed, mixed_evidence, scoped_prefix

Row = dict[str, Any]


def _exit(status: str, reason: str, packages: list[Row] | None = None) -> Row:
    return dict(
        status=status,
        reason=reason,
        packages=packages or [],
        winner=None,
        projection={},
    )


def select_package(task: Task, plan: Row, candidates: list[Candidate]) -> Row:
    """Use inside a verified binding. Validate even claims outside the rubric."""
    if (
        plan.get("status") != "waiting"
        or not isinstance(plan.get("plan_id"), str)
        or not plan["plan_id"].strip()
    ):
        return _exit("blocked", "invalid_plan")
    if len(candidates) > 80 or len({c.id for c in candidates}) != len(candidates):
        return _exit("blocked", "invalid_batch")
    if not all(
        isinstance(plan.get(k), list) and all(isinstance(x, str) for x in plan[k])
        for k in ("required", "optional", "forbidden")
    ):
        return _exit("blocked", "malformed_plan")
    selected = plan.get("selected", plan["required"])
    if (
        not isinstance(selected, list)
        or not all(isinstance(k, str) for k in selected)
        or len(selected) != len(set(selected))
    ):
        return _exit("blocked", "malformed_plan")
    needed = set(plan["required"])
    bonus = set(plan["optional"])
    keys = plan["required"] + plan["optional"] + plan["forbidden"]
    try:
        scene = _scenario(scoped_prefix(task, task.at))
        current = _snapshot(scene, task.at)
    except ValueError:
        return _exit("blocked", "ambiguous_source")
    fields = current["fields"]
    if (
        not needed
        or len(keys) != len(set(keys))
        or set(keys) - fields.keys()
        or current["review"]
    ):
        return _exit("blocked", "unresolved_scope")
    if (
        any(fields[k]["status"] != "known" for k in needed)
        or {k: fields[k] for k in needed} != plan.get("reference")
        or set(selected) != needed
    ):
        return _exit("blocked", "stale_reference")
    blocked = mixed_evidence(task, set(fields) - set(plan["forbidden"]))
    rows: list[Row] = []
    for c in candidates:
        issue = _gate(c, scene, current, plan)
        if not issue and cites_mixed(c, blocked):
            issue = "凭证原文含本次范围以外的字段"
        actual = set(c.fields)
        missing = sorted(needed - actual)
        optional = sorted(bonus & actual)
        valid = not issue and not missing
        rows.append(
            dict(
                id=c.id,
                fields=sorted(actual & fields.keys()),
                missing=missing,
                matched=[] if issue else sorted(needed & actual),
                bonus=[] if issue else optional,
                eligible=valid,
                selected=False,
                score=(10 * len(needed) + 2 * len(optional)) if valid else None,
                reason=issue or ("缺必需项" if missing else "整包凭证与必需项通过"),
            )
        )
    rows.sort(
        key=lambda r: (
            not r["eligible"],
            -(r["score"] or 0),
            len(r["fields"]),
            r["fields"],
            r["id"],
        )
    )
    if not rows or not rows[0]["eligible"]:
        return _exit("abstain", "no_eligible_package" if rows else "empty_pool", rows)
    win = rows[0]
    win["selected"] = True
    packet = next(c for c in candidates if c.id == win["id"])
    projection = {
        k: packet.fields[k].value
        for k in sorted((needed | bonus) & packet.fields.keys())
    }
    for r in rows[1:]:
        if not r["eligible"]:
            continue
        if win["score"] > r["score"]:
            r["reason"] = (
                f"少命中 {len(win['bonus']) - len(r['bonus'])} 项偏好，低 {win['score'] - r['score']} 分"
            )
        elif len(win["fields"]) < len(r["fields"]):
            r["reason"] = (
                f"同分，入选包少用 {len(r['fields']) - len(win['fields'])} 个字段"
            )
        elif win["fields"] != r["fields"]:
            r["reason"] = "同分且字段数相同，按字段名顺序选择"
        else:
            r["reason"] = "同分且字段相同，按候选包标识顺序选择"
    return dict(
        status="ready",
        reason="selected",
        winner=packet.id,
        projection=projection,
        packages=rows,
    )
