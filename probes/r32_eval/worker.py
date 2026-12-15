"""Subprocess adapter. Inputs only contain source events and ordered packets."""

import json
import sys
from hashlib import sha256
from pathlib import Path
from random import Random
from time import perf_counter_ns
from typing import Any

Row = dict[str, Any]


def anchor(obj: Any) -> str:
    return sha256(
        json.dumps(
            obj,
            sort_keys=True,
            ensure_ascii=False,
            separators=(",", ":"),
            allow_nan=False,
        ).encode()
    ).hexdigest()


def natural(task: Any, exam: Any) -> Row:
    from dbe.context_flow import run
    from dbe.context_provider import provide
    from dbe.context_types import Preview

    started = perf_counter_ns()
    pool = []

    def capture(request: Any) -> Any:
        response = provide(request)
        pool.extend(x.model_dump() for x in response.candidates)
        return response

    result = run(
        Preview(task=task, candidates=[], recheck_at=task.at),
        provider=capture,
        **({"expected_exam": exam} if exam else {}),
    )
    info = result.internal
    if len(pool) > 24:
        raise ValueError("natural provider out of budget")
    packet = result.permit.packet if result.permit else None
    projection = {k: [v, packet.fields[k].evidence] for k, v in info["preview"].items()}
    return dict(
        pool=pool,
        winner=packet.id if packet else None,
        output=projection,
        status=info["status"],
        plan_id=info.get("plan_id"),
        reason=info["reason"],
        called="supply" in info,
        duration_ms=(perf_counter_ns() - started) / 1e6,
    )


def stage(task: Any, *, old: bool = False) -> tuple:
    """Version-specific binding. Old-interpreter control changes only C1."""
    from dbe.context_types import Paper
    from dbe.wire import digest
    from probes.context_eval_next import predict as f31

    start = perf_counter_ns()
    goal, audit, trigger = f31._read(task, old)
    read_ms = f31.elapsed(start)
    has_exam = (Path(sys.argv[1]) / "dbe/exam.py").exists()
    if not has_exam:
        proposals, plan = f31._plan(task, goal, audit, trigger)
        return goal, audit, trigger, proposals, plan, None, read_ms, f31.elapsed(start)
    from dbe.exam import _assemble, _policy, freeze

    if not old:
        start = perf_counter_ns()
        exam = freeze(task)
    else:
        data = dict(
            goal=goal, audit=audit, trigger=trigger, audit_id=digest(audit.model_dump())
        )
        exam = _assemble(task, _policy(task, None), data, lambda *_: None)
    duration = f31.elapsed(start)
    record = exam.inspect()
    if record["trigger"]["action"] != trigger["action"]:
        raise ValueError("trigger drift")
    proposals = [Paper.model_validate(item) for item in record["questions"]]
    plan = dict(record["plan"] or {"papers": [], "selected": []})
    plan.update(status=record["status"], reason=record["reason"])
    if record["plan"] is not None:
        plan["forbidden"] = sorted(set(goal.forbidden + audit.forbidden))
    return goal, audit, trigger, proposals, plan, exam, read_ms, duration


def witness(task: Any, batch: list, expected: Row, plan: Row, exam: Any) -> Row:
    from dbe.context_flow import run
    from dbe.context_types import Preview
    from dbe.r3_contract import Batch

    def supplied(request: Any) -> Any:
        return Batch(binding=request.binding, candidates=batch)

    preview = Preview(task=task, candidates=batch, recheck_at=task.at)
    observed = run(
        preview, provider=supplied, **({"expected_exam": exam} if exam else {})
    ).internal
    drift = bool(
        exam and plan["status"] == "waiting" and observed.get("exam_id") != exam.exam_id
    )
    return dict(
        status_differs=observed["status"] != expected["status"],
        preview_differs=observed["preview"]
        != {k: pair[0] for k, pair in expected["output"].items()},
        winner_differs=observed.get("winner") != expected["winner"],
        plan_differs=drift or observed.get("plan_id") != plan.get("plan_id"),
    )


def predict(source: Row) -> Row:
    from dbe.context import _scenario, _snapshot
    from dbe.context_types import Candidate, Task
    from dbe.paper_review import review
    from probes.context_eval_next import predict as f31

    if set(source) != {"task", "pools"}:
        raise ValueError("unknown input")
    task = Task.model_validate(source["task"])
    if (
        task.count != 50
        or task.proposals
        or task.requirements
        or task.previous_requirements
    ):
        raise ValueError("free text only")
    goal, audit, trigger, proposals, plan, exam, read_ms, multi_ms = stage(task)
    # Freeze this alternative before accessing student material. Sample only
    # within the same admitted pool. Require the native verification again.
    eligible = sorted(p["id"] for p in plan["papers"] if p["eligible"])
    random_plan = plan
    if eligible and plan["status"] == "waiting":
        rng = Random(32015 + int(anchor(source["task"]), 16))
        selected = rng.choice(eligible)
        paper = next(p for p in proposals if p.id == selected)
        random_plan = review(task, audit, [paper])
        if random_plan["status"] != "waiting":
            raise ValueError("failed to revalidate admitted paper")
        random_plan["forbidden"] = sorted(set(goal.forbidden + audit.forbidden))
    one_task = task.model_copy(update={"count": 1})
    _, _, _, singles, one, one_exam, _, single_ms = stage(one_task)
    _, _, _, _, old, _, _, _ = stage(task, old=True)
    if len(proposals) > 50 or len(singles) > 1:
        raise ValueError("paper budget")
    current_scene = _scenario(task)
    state = _snapshot(current_scene, task.at)
    available = {k for k, v in state["fields"].items() if v["status"] == "known"}
    denied = sorted(set(goal.forbidden + audit.forbidden))
    basis = dict(audit.model_dump(), status=f31._status(trigger), forbidden=denied)
    # Share B, scope and the release's pre-proposal clarification condition
    # with direct screening. Never require the direct arm to find a paper.
    if (
        exam
        and trigger["emit"]
        and not proposals
        and plan["reason"] in ("goal_ambiguous", "policy_denied")
    ):
        basis["status"] = plan["status"]
    matrix = f31._matrix(
        task, current_scene, available, goal, audit, trigger, proposals, plan
    )
    matrix["uniform"] = f31._paper_log(proposals, random_plan)
    matrix["single"] = f31._paper_log(singles, one)

    frozen = anchor([plan, one, random_plan])
    batches = [
        [Candidate.model_validate(item) for item in batch] for batch in source["pools"]
    ]
    forecast = dict(
        scene=task.scene,
        action=trigger["action"],
        emit=trigger["emit"],
        route=plan["reason"],
        detect_ms=read_ms,
        multi_ms=multi_ms,
        single_ms=single_ms,
        readers=dict(proposer=goal.required, reviewer=audit.required, denied=denied),
        matrix=matrix,
        pools=[],
        natural={},
        plan_id=plan.get("plan_id"),
        exam_id=exam.exam_id if exam else None,
        rejection_codes=plan.get("stats", {}).get("reasons", {}),
    )
    for batch in batches:
        started = perf_counter_ns()
        winner = f31._d2(task, plan, batch)
        elapsed = multi_ms + f31.elapsed(started)
        arms = dict(
            multi=winner,
            single=f31._d2(one_task, one, batch),
            hard=f31._direct(task, current_scene, state, batch, basis, "hard", 0),
            locked_hard=f31._direct(task, current_scene, state, batch, plan, "hard", 0),
            direct30=f31._direct(
                task, current_scene, state, batch, basis, "direct30", 30
            ),
            matched=f31._direct(
                task, current_scene, state, batch, basis, "matched", 30
            ),
            fixed=f31._direct(task, current_scene, state, batch, basis, "fixed", 0),
            old_interpreter=f31._d2(task, old, batch),
            uniform=f31._d2(task, random_plan, batch),
        )
        forecast["pools"].append(
            dict(
                arms=arms,
                decision_ms=elapsed,
                shadow=witness(task, batch, winner, plan, exam),
            )
        )
    for arm, request, chosen, reference in [
        ("multi", task, plan, exam),
        ("single", one_task, one, one_exam),
    ]:
        observed = natural(request, reference)
        forecast["natural"][arm] = dict(
            observed, plan_changed=observed["plan_id"] != chosen.get("plan_id")
        )
    if anchor([plan, one, random_plan]) != frozen:
        raise ValueError("plan drift")
    forecast["input_digest"] = anchor(source)
    return forecast


def main() -> None:
    root = Path(sys.argv[1]).resolve(strict=True)
    sys.path.insert(0, str(root))
    import dbe

    if Path(dbe.__file__).resolve().parent != root / "dbe":
        raise RuntimeError("wrong release imported")
    records = json.load(sys.stdin)
    if len(records) != 120:
        raise ValueError("incorrect input count")
    json.dump(
        [predict(row) for row in records],
        sys.stdout,
        ensure_ascii=False,
        allow_nan=False,
    )


if __name__ == "__main__":
    main()
