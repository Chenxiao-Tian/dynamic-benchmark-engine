"""Prediction only. No evaluative labels, registration IDs or feedback here."""

from time import perf_counter_ns

from dbe.context import _gate, _scenario, _snapshot
from dbe.context_profiles import PROFILES
from dbe.context_types import Candidate, Paper, Preview, Task
from dbe.intent_v2 import parse_intent
from dbe.package_review import select_package
from dbe.paper_pool import rank_pool
from dbe.r3_contract import Batch, Goal, ProviderRequest
from dbe.selection import make_plan
from dbe.wire import digest

from .audit import Row

ARMS = (
    "multi",
    "single",
    "hard",
    "locked_hard",
    "fixed",
    "direct30",
    "matched",
    "old_interpreter",
)


def elapsed(start: int) -> float:
    return round((perf_counter_ns() - start) / 1_000_000, 4)


def _interpret(task: Task, old: bool) -> Goal:
    from dbe.goal_interpreter import interpret

    if not old:
        return interpret(task)
    needs = parse_intent(task.brief, PROFILES[task.scene].aliases)
    return Goal(
        **{k: needs[k] for k in ("required", "optional", "forbidden", "unclear")}
    )


def _read(task: Task, old: bool = False) -> tuple[Goal, Goal, Row]:
    from dbe.requirement_review import inspect_goal
    from dbe.task_trigger import decide

    audit = inspect_goal(task)
    goal = _interpret(task, old)
    previous_goal = previous_audit = None
    if task.previous_at:
        previous = Task.model_validate(
            dict(
                task.model_dump(),
                signal="task_start",
                at=task.previous_at,
                previous_at=None,
                previous_brief=None,
                brief=task.previous_brief or task.brief,
                observations=[
                    ev.model_dump()
                    for ev in task.observations
                    if ev.available_at <= task.previous_at
                ],
            )
        )
        previous_audit = inspect_goal(previous)
        previous_goal = _interpret(previous, old)
    trigger = decide(task, goal, audit, previous_goal, previous_audit)
    denied = set(goal.forbidden + audit.forbidden)
    permitted = set(PROFILES[task.scene].labels) - denied
    if trigger["emit"] and not set(goal.required + audit.required) <= permitted:
        trigger = dict(trigger, policy_block=True)
    goal.optional = [k for k in goal.optional if k in permitted]
    return goal, audit, trigger


def _status(trigger: Row) -> str:
    if trigger.get("policy_block"):
        return "abstain"
    return (
        "waiting"
        if trigger["emit"]
        else {"skip": "unchanged", "stop": "abstain"}.get(
            str(trigger["action"]), str(trigger["action"])
        )
    )


def _plan(task: Task, goal: Goal, audit: Goal, trigger: Row) -> tuple[list[Paper], Row]:
    from dbe.paper_builder import propose
    from dbe.paper_review import review

    if _status(trigger) != "waiting":
        return [], dict(
            status=_status(trigger), reason="policy_denied", papers=[], selected=[]
        )
    papers = propose(task, goal)
    if not papers:
        return [], dict(
            status="abstain", reason="no_eligible_paper", papers=[], selected=[]
        )
    plan = review(task, audit, papers)
    return papers, dict(plan, forbidden=sorted(set(goal.forbidden + audit.forbidden)))


def _paper_log(papers: list[Paper], plan: Row) -> Row:
    return dict(
        generated=[x.fields for x in papers],
        eligible=[x["fields"] for x in plan["papers"] if x["eligible"]],
        selected=plan["selected"],
        bonus=plan.get("optional", []) if plan["selected"] else [],
    )


def _old_rank(
    task: Task, scene: Row, allowed: set[str], audit: Goal, papers: list[Paper]
) -> Row:
    """R2 submitted-paper reviewer. Both generators see one identical audit."""
    if not papers:
        return _paper_log([], dict(papers=[], selected=[]))
    plan = rank_pool(
        scene, papers, audit.model_dump(), allowed, PROFILES[task.scene].labels
    )
    return _paper_log(papers, plan)


def _matrix(
    task: Task,
    scene: Row,
    allowed: set[str],
    goal: Goal,
    audit: Goal,
    trigger: Row,
    papers: list[Paper],
    plan: Row,
) -> Row:
    original = []
    if _status(trigger) == "waiting":
        old = make_plan(
            goal.model_dump(), PROFILES[task.scene].labels, allowed, task.count
        )
        original = [
            Paper(
                id=p["id"],
                fields=p["fields"],
                bonus=[k for k in goal.optional if k not in p["fields"]],
            )
            for p in old["papers"]
        ]
    # R2 generated only hard fields. Preserve its preference list for grading.
    return dict(
        old_generator_old_rank=_old_rank(task, scene, allowed, audit, original),
        new_generator_old_rank=_old_rank(task, scene, allowed, audit, papers),
        new_generator_new_rank=_paper_log(papers, plan),
    )


def _result(
    status: str, winner: Candidate | None = None, projection: Row | None = None
) -> Row:
    if (status == "ready") != bool(winner and projection):
        raise ValueError("incoherent selection result")
    return dict(
        status=status,
        winner=winner.id if winner else None,
        output={
            k: [v, winner.fields[k].evidence] for k, v in (projection or {}).items()
        }
        if winner
        else {},
    )


def _d2(task: Task, plan: Row, pool: list[Candidate]) -> Row:
    if plan["status"] != "waiting":
        return _result(plan["status"])
    result = select_package(task, plan, pool)
    winner = next((x for x in pool if x.id == result["winner"]), None)
    return _result(result["status"], winner, result["projection"])


def _direct(
    task: Task,
    scene: Row,
    current: Row,
    pool: list[Candidate],
    basis: Row,
    kind: str,
    threshold: int,
) -> Row:
    """Separate reference filter, also used for the score threshold controls."""
    if basis["status"] != "waiting":
        return _result(basis["status"])
    required = set(basis["required"])
    bonus = set(basis["optional"])
    if (
        current["review"]
        or not required
        or any(current["fields"][k]["status"] != "known" for k in required)
    ):
        return _result("blocked")
    gate = set(list(PROFILES[task.scene].labels)[:3]) if kind == "fixed" else required

    def score(c: Candidate) -> int:
        return 10 * len(required & c.fields.keys()) + 2 * len(bonus & c.fields.keys())

    valid = [
        c
        for c in pool
        if not _gate(c, scene, current, basis)
        and (kind in ("direct30", "matched") or gate <= c.fields.keys())
    ]
    if not valid:
        return _result("abstain")
    pick = min(valid, key=lambda c: (-score(c), len(c.fields), sorted(c.fields), c.id))
    projection = {k: f.value for k, f in pick.fields.items() if k in required | bonus}
    achieved = score(pick) if projection else None
    result = (
        _result("ready", pick, projection)
        if achieved is not None and achieved >= threshold
        else _result("abstain")
    )
    return dict(result, score=achieved)


def _shadow(task: Task, pool: list[Candidate], expected: Row, plan: Row) -> Row:
    """A separate integration witness. Pin the supplied pool through E, never dispatch."""
    from dbe.context_flow import run

    def supplied(req: ProviderRequest) -> Batch:
        return Batch(binding=req.binding, candidates=pool)

    request = Preview(task=task, candidates=pool, recheck_at=task.at)
    witnessed = run(request, provider=supplied).internal
    return dict(
        status=witnessed["status"],
        status_differs=witnessed["status"] != expected["status"],
        preview_differs=witnessed["preview"]
        != {k: v[0] for k, v in expected["output"].items()},
        winner_differs=witnessed.get("winner") != expected["winner"],
        plan_differs=witnessed.get("plan_id") != plan.get("plan_id"),
    )


def predict(
    task: Task, batches: list[list[Candidate]], cut: int, *, dev: bool = False
) -> Row:
    """Freeze all plans before examining any student. No grader sees arm labels."""
    start = perf_counter_ns()
    goal, audit, trigger = _read(task)
    detection = elapsed(start)
    multi_start = perf_counter_ns()
    papers, plan = _plan(task, goal, audit, trigger)
    multi_ms = elapsed(multi_start)
    single = task.model_copy(update=dict(count=1))
    one_start = perf_counter_ns()
    one, one_plan = _plan(single, goal, audit, trigger)
    single_ms = elapsed(one_start)
    if len(one) > 1 or len(papers) > 50:
        raise ValueError("proposal budget exceeded")
    _, other = _plan(task, *_read(task, True))
    scene = _scenario(task)
    current = _snapshot(scene, task.at)
    allowed = {k for k, r in current["fields"].items() if r["status"] == "known"}
    matrix = _matrix(task, scene, allowed, goal, audit, trigger, papers, plan)
    matrix["single"] = _paper_log(one, one_plan)
    basis = dict(
        audit.model_dump(),
        status=_status(trigger),
        forbidden=sorted(set(goal.forbidden + audit.forbidden)),
    )
    frozen = digest(plan)
    results = []
    for pool in batches:
        started = perf_counter_ns()
        trial = _d2(task, plan, pool)
        decision_ms = elapsed(started) + multi_ms + detection
        direct = _direct(task, scene, current, pool, basis, "matched", cut)
        arms = dict(multi=trial, matched=direct)
        if not dev:
            arms.update(
                single=_d2(single, one_plan, pool),
                old_interpreter=_d2(task, other, pool),
                hard=_direct(task, scene, current, pool, basis, "hard", 0),
                locked_hard=_direct(task, scene, current, pool, plan, "hard", 0),
                fixed=_direct(task, scene, current, pool, basis, "fixed", 0),
                direct30=_direct(task, scene, current, pool, basis, "direct30", 30),
            )
        results.append(
            dict(
                arms=arms,
                decision_ms=decision_ms,
                shadow={} if dev else _shadow(task, pool, trial, plan),
            )
        )
    if digest(plan) != frozen:
        raise ValueError("decision mutated by student")
    return dict(
        scene=task.scene,
        action=trigger["action"],
        route=plan["reason"] if trigger["emit"] else trigger["reason"],
        rejection_codes=plan.get("stats", {}).get("reasons", {}),
        hard_disagreement=set(goal.required) != set(audit.required),
        emit=trigger["emit"],
        detect_ms=detection,
        multi_ms=multi_ms,
        single_ms=single_ms,
        matrix=matrix,
        pools=results,
    )
