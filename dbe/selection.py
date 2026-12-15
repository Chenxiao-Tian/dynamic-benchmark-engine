"""Deterministic, label-blind paper planning and Context ranking.

Planning reads only the inferred needs and the set of provable field names.
No answer, student, business outcome or hidden value is a planner input.
"""

from itertools import combinations
from typing import Any

from .intent import FITNESS_ALIASES, parse_intent
from .wire import digest

Row = dict[str, Any]
POLICY = "context-constraints/1"
FITNESS_LABELS = {
    "minutes": "可用时长",
    "place": "训练地点",
    "equipment": "可用器材",
    "mode": "动作限制",
    "noise": "音量约束",
    "partner": "参与人数",
    "focus": "训练部位",
    "format": "提示方式",
}


def make_plan(
    needs: Row, labels: dict[str, str], available: set[str], count: int = 50
) -> Row:
    """Generate a targeted proposal and competing subsets, then check every proposal.

    One to eight dimensions. Exact coverage beats all partial papers. Preferences
    break ties on Context, never become hard pass criteria. No sampled fill duplicates.
    """
    if not 1 <= count <= 56 or not 1 <= len(labels) <= 8:
        raise ValueError("invalid paper budget or profile")
    required, optional, forbidden = (
        set(needs[k]) for k in ("required", "optional", "forbidden")
    )
    allowed = set(labels) - forbidden
    weights = {
        key: 10 if key in required else 2 if key in optional else 0 for key in labels
    }
    plan: Row = {
        **needs,
        "policy": POLICY,
        "weights": weights,
        "papers": [],
        "selected": [],
        "status": "clarify",
    }
    if (
        not required
        or needs["unclear"]
        or not required <= allowed
        or (required & optional)
        or (optional & forbidden)
    ):
        return plan
    # Always include the minimal inferred goal. Produce alternatives in a stable,
    # independent order, including smaller/larger scopes when the width is rare.
    fields = tuple(labels)
    proposed = [c for n in range(1, len(fields) + 1) for c in combinations(fields, n)]
    proposed.sort(
        key=lambda c: (set(c) != required, abs(len(c) - len(required)), digest(c))
    )
    options = proposed[:count]
    rows: list[Row] = []
    for proposal in options:
        keys = set(proposal)
        missing = [k for k in fields if k in required - keys]
        extra = keys - required
        excluded = keys & forbidden
        unknown = keys - available - excluded
        hit = len(required) - len(missing)
        penalty = 4 * len(extra)
        score = hit * 10 - penalty
        reasons = [f"必需项 {hit}/{len(required)}（+{hit * 10}）"]
        if extra:
            reasons.append(f"额外考点 −{penalty}")
        if missing:
            reasons.append("遗漏" + "、".join(labels[k] for k in missing))
        if excluded:
            reasons.append("含禁止使用项")
        if unknown:
            reasons.append("缺有效依据")
        rows.append(
            dict(
                id="P" + str(proposed_index(fields, proposal)).zfill(3),
                fields=list(proposal),
                question="请核对"
                + "、".join(labels[k] for k in proposal)
                + "，逐项给出当前值和依据。",
                score=score,
                missing=missing,
                selected=False,
                eligible=not (missing or excluded or unknown),
                reason="，".join(reasons),
            )
        )
    rows.sort(key=lambda r: (not r["eligible"], -r["score"], len(r["fields"]), r["id"]))
    plan["papers"] = rows
    if rows[0]["eligible"]:
        rows[0]["selected"] = True
        plan.update(selected=rows[0]["fields"], status="ready")
    else:
        plan["status"] = "abstain"
    return plan


def proposed_index(fields: tuple[str, ...], proposal: tuple[str, ...]) -> int:
    """Stable subset ID, independent of pool count and competitors."""
    return sum(1 << fields.index(key) for key in proposal)


def plan_fitness(brief: str, goal: str, count: int = 50) -> Row:
    if goal not in {"strength", "mixed", "cardio", "mobility"}:
        raise ValueError("unknown training category")
    # A category alone never invents a personal constraint.
    return make_plan(
        parse_intent(brief, FITNESS_ALIASES), FITNESS_LABELS, set(FITNESS_LABELS), count
    )


def package_key(plan: Row, fields: tuple[str, ...]) -> tuple[int, int, tuple[str, ...]]:
    return (
        -sum(plan["weights"][k] for k in fields),
        len(fields),
        tuple(sorted(fields)),
    )


def choose_fields(
    plan: Row, pool: list[tuple[str, ...]], direct: bool = False
) -> tuple[str, ...] | None:
    """Only for pre-validated packages. The full path first grades every claim."""
    if plan["status"] != "ready":
        return None
    valid = [
        keys
        for keys in pool
        if keys
        and len(keys) == len(set(keys))
        and set(keys) <= set(plan["weights"]) - set(plan["forbidden"])
        and (direct or set(plan["selected"]) <= set(keys))
    ]
    return min(valid, key=lambda x: package_key(plan, x), default=None)
