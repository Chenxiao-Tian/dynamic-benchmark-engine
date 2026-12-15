"""Re-run the actual preview, then independently filter *pre-validated* pools."""

from dbe.context import prepare
from dbe.context_demo import fixture
from dbe.context_types import Demo, Task
from dbe.wire import digest
from probes.context_confirm import _labels, _sources
from probes.context_controls import context_pools
from probes.context_handoff import run_brief
from probes.context_study import POOL_SHA

from .audit import (
    Row,
    inspect_papers,
    outcome,
    paired,
    papers_summary,
    threshold,
    totals,
)


def _plan(brief: str) -> Row:
    task = fixture(Demo()).task.model_dump()
    return prepare(
        Task.model_validate(
            dict(
                task,
                signal="task_start",
                brief=brief,
                previous_at=None,
                previous_brief=None,
                count=50,
            )
        )
    )


def _rank(plan: Row, pool: list, hard: bool) -> tuple:
    # These synthetic packages all carry correct claims. Never use on untrusted pools.
    if plan["status"] != "waiting":
        return (), None
    req = set(plan["required"]) if hard else set()
    soft = set(plan["optional"])

    def score(keys: tuple) -> int:
        return 10 * len(set(keys) & set(plan["required"])) + 2 * len(set(keys) & soft)

    options = [p for p in pool if req <= set(p) and not set(p) & set(plan["forbidden"])]
    pick = min(options, key=lambda p: (-score(p), len(p), sorted(p)), default=())
    return pick, score(pick) if pick else None


def calibrate() -> Row:
    pools = context_pools()
    if digest(pools) != POOL_SHA:
        raise ValueError("pool drift")
    scores = []
    target = 0
    for label in _labels("development"):
        plan = _plan(label["brief"])
        for pool in pools:
            # Original best paper is exactly the inferred hard requirements.
            if plan["selected"] and set(plan["selected"]) != set(plan["required"]):
                raise ValueError("development selector changed")
            target += bool(_rank(plan, pool, True)[0])
            scores.append(_rank(plan, pool, False)[1])
    t = threshold(scores, target)
    return dict(
        arm="R2 development",
        threshold=t,
        target=target,
        actual=sum(s is not None and s >= t for s in scores),
        n=len(scores),
    )


def run() -> Row:
    pin = digest(_sources())
    calibration = calibrate()
    pools = context_pools()
    rows = []
    papers = []
    raw_complete = 0
    mismatched = 0
    multi_missing = 0
    actual = []
    for label in _labels("confirm"):
        needed = set(label["must"])
        plan = _plan(label["brief"])
        values = {r["key"]: [r["value"], r["evidence"]] for r in plan["facts"]}
        stat = inspect_papers(
            [r["fields"] for r in plan["papers"]],
            [r["fields"] for r in plan["papers"] if r["eligible"]],
            plan["selected"],
            needed,
        )
        multi_missing += stat["eligible_count"] > 1 and stat["missing_hard"]
        papers.append(stat)
        for pool, r in zip(pools, run_brief(label["brief"]), strict=True):
            actual.append(r)
            raw_complete += needed <= set(r["package"])
            hard, _ = _rank(plan, pool, True)
            free, score = _rank(plan, pool, False)
            allowed = set(plan["required"] + plan["optional"])
            h = set(hard) & allowed
            mismatched += set(hard) != set(r["package"]) or h != set(r["delivery"])
            projected = set(free) & allowed
            if projected != set(r["direct"]) or (
                projected if (score or 0) >= 30 else set()
            ) != set(r["threshold"]):
                raise ValueError("direct reconstruction mismatch")
            row = dict(group=label["id"], scene="fitness")
            for key, fields in [
                ("multi", r["delivery"]),
                ("hard", h),
                ("direct30", r["threshold"]),
                (
                    "matched",
                    projected
                    if score is not None and score >= calibration["threshold"]
                    else set(),
                ),
            ]:
                status = (
                    r["status"]
                    if key == "multi"
                    else "ready"
                    if fields
                    else "clarify"
                    if r["status"] == "clarify"
                    else "abstain"
                )
                row[key] = outcome(
                    {k: values[k] for k in fields}, needed <= set(fields), status
                )
            rows.append(row)
    if digest(_sources()) != pin:
        raise ValueError("R2 changed during run")
    return dict(
        scope="R2 synthetic fitness, prevalidated only. Values and proofs inferred from common fixture. No dispatch.",
        source_pin=pin,
        pool_sha256=POOL_SHA,
        preview_digest=digest(actual),
        calibration=calibration,
        papers=papers_summary(papers),
        multi_missing=multi_missing,
        package_complete=raw_complete,
        same_package_and_projection=len(rows) - mismatched,
        projection_losses=raw_complete - sum(r["multi"]["complete"] for r in rows),
        arms={
            k: totals([r[k] for r in rows])
            for k in ("multi", "hard", "direct30", "matched")
        },
        multi_minus={
            k: paired(rows, "multi", k) for k in ("hard", "direct30", "matched")
        },
    )
