"""Replay local synthetic requests. Usage: python -m probes.context_pilot --out NEW.json

Each position is a fresh, in-process preview. The two recheck arms share a
source prefix. This is development regression coverage, not an independent
sample, a business receipt, a network benchmark or a blind evaluation.
"""

import argparse
import json
from collections import Counter
from collections.abc import Iterator
from dataclasses import dataclass, field
from functools import partial
from math import ceil
from pathlib import Path
from time import perf_counter_ns
from typing import Any

from dbe.context_demo import fixture
from dbe.context_flow import Provider, run
from dbe.context_profiles import SceneName
from dbe.context_provider import supply
from dbe.context_types import Demo, Paper, Preview, Variant
from dbe.r3_contract import VERSION, Batch, ProviderRequest

Row = dict[str, Any]
Values = dict[str, str]


@dataclass(frozen=True)
class Targets:
    required: Values
    optional: Values
    correction: Values
    new_required: Values
    new_optional: Values


# Independently transcribed expectations for the five public synthetic stories.
# These constants never enter run(), the readers, or the candidate provider.
_TARGETS: dict[SceneName, Targets] = {
    "breakfast": Targets(
        dict(address="公司前台", milk="燕麦奶", deadline="08:45"),
        dict(note="请勿按门铃"),
        dict(address="东门取餐柜"),
        dict(budget="45 元", flavor="少糖", contact="自取"),
        dict(invoice="电子票"),
    ),
    "ride": Targets(
        dict(pickup="商场北门", destination="南站", arrive="12:45"),
        dict(car="标准车"),
        dict(pickup="商场东门"),
        dict(car="标准车", baggage="一个登机箱", riders="1 人"),
        dict(budget="40 元"),
    ),
    "fitness": Targets(
        dict(minutes="45", place="家", equipment="弹力带"),
        dict(format="分组提示"),
        dict(minutes="20"),
        dict(place="家", noise="安静", partner="单人"),
        dict(equipment="弹力带"),
    ),
    "shopping": Targets(
        dict(size="41", budget="500 元", item="跑鞋"),
        dict(color="灰色"),
        dict(size="42"),
        dict(returns="支持退换", deadline="周五前", width="宽楦"),
        dict(brand="无指定"),
    ),
    "meeting": Targets(
        dict(room="会议室 A", start="10:30", topic="季度评审"),
        dict(material="季度汇总"),
        dict(room="会议室 B"),
        dict(organizer="项目负责人", format="现场", agenda="汇报后讨论"),
        dict(duration="30 分钟"),
    ),
}
_ACTIONS: dict[Variant, str] = {
    "base": "start",
    "update": "refresh",
    "switch": "replan",
    "revoke": "stop",
    "expired": "stop",
    "noise": "skip",
}


@dataclass(frozen=True)
class Case:
    name: str
    request: Preview
    action: str
    status: str
    required: Values = field(default_factory=dict)
    optional: Values = field(default_factory=dict)
    provider: Provider | None = None
    activity: str | None = None
    reason: str | None = None
    forbidden: tuple[str, ...] = ()


def positions() -> Iterator[Case]:
    for scene, truth in _TARGETS.items():
        for variant, action in _ACTIONS.items():
            required, optional = truth.required, truth.optional
            if variant == "switch":
                required, optional = truth.new_required, truth.new_optional
            if variant == "update":
                required = required | truth.correction
            for late in (False, True):
                data = fixture(
                    Demo(scene=scene, variant=variant, revoke_before_delivery=late)
                )
                if action == "stop":
                    status = "abstain"
                elif late:
                    status = "blocked"
                elif action == "skip":
                    status = "unchanged"
                else:
                    status = "ready"
                reason = {
                    "ready": "selected",
                    "blocked": "recheck_failed",
                    "unchanged": "unchanged",
                    "abstain": "no_evidence",
                }[status]
                yield Case(
                    variant, data, action, status, required, optional, reason=reason
                )


def semantics() -> Iterator[Case]:
    place = {"place": "家"}
    for name, brief, action, status in [
        ("activity", "请在家安排拉伸训练", "replan", "ready"),
        ("synonym", "请居家练力量", "skip", "unchanged"),
    ]:
        data = fixture(Demo(variant="switch", brief=brief))
        data.task.previous_brief = "请在家安排力量训练"
        yield Case(
            name,
            data,
            action,
            status,
            place,
            activity="mobility" if name == "activity" else None,
        )
    for name, brief, required, optional in [
        (
            "carry",
            "在家练力量，之前说的不许跳也得算数。",
            place | {"mode": "无跳跃"},
            {},
        ),
        ("cancel", "在家练力量，取消上次不跳的限制。", place, {}),
        (
            "today",
            "在家练力量，上回两个人，今天独练。",
            place | {"partner": "单人"},
            {},
        ),
        (
            "preference",
            "在家练力量，一个人更好，有搭档也行。",
            place,
            {"partner": "单人"},
        ),
        ("forbid", "请在家安排力量训练，禁止提供器材。", place, {}),
    ]:
        data = fixture(Demo(variant="base", brief=brief))
        yield Case(
            name,
            data,
            "start",
            "ready",
            required,
            optional,
            activity="strength",
            forbidden=("equipment",) if name == "forbid" else (),
        )
    for name, brief in [
        ("ambiguous", "请帮忙安排一下"),
        ("contradiction", "在健身房练力量"),
    ]:
        yield Case(
            name, fixture(Demo(variant="base", brief=brief)), "clarify", "clarify"
        )


def _fault(mode: str, req: ProviderRequest) -> Batch:
    """Only the negative controls alter the source provider."""
    if mode == "empty":
        return Batch(binding=req.binding, candidates=[])
    if mode == "timeout":
        raise TimeoutError
    candidate = supply(req)[0]
    if mode == "wrong_proof":
        candidate.fields["place"].evidence = ["unrelated"]
    elif mode == "bad_extra":
        candidate.fields["noise"].value = "incorrect"
    elif mode == "wrong_subject":
        candidate.principal = "another"
    else:
        raise ValueError("unknown negative control")
    return Batch(binding=req.binding, candidates=[candidate])


def controls() -> Iterator[Case]:
    for mode, status, reason in [
        ("empty", "abstain", "empty_pool"),
        ("timeout", "blocked", "timeout"),
        ("wrong_proof", "abstain", "no_eligible_package"),
        ("bad_extra", "abstain", "no_eligible_package"),
        ("wrong_subject", "abstain", "no_eligible_package"),
    ]:
        yield Case(
            mode,
            fixture(Demo(variant="base")),
            "start",
            status,
            provider=partial(_fault, mode),
            reason=reason,
        )
    stale = fixture(Demo(variant="base"))
    stale.expected_plan_id = "0" * 64
    yield Case("stale_plan", stale, "start", "blocked", reason="stale_revision")
    incomplete = fixture(Demo(variant="base"))
    incomplete.task.proposals = [Paper(id="partial", fields=["place"])]
    yield Case(
        "partial_paper", incomplete, "start", "abstain", reason="no_eligible_paper"
    )
    login = fixture(Demo(variant="base"))
    login.task.signal, login.task.brief = "login", ""
    yield Case("login_only", login, "clarify", "clarify")
    conflict = fixture(Demo(variant="base"))
    original = conflict.task.observations[0]
    conflict.task.observations.append(
        original.model_copy(
            update=dict(
                id="alt", event_id="alt", source="independent", text="确认 minutes=9"
            )
        )
    )
    yield Case("source_tie", conflict, "clarify", "clarify")


def check_case(case: Case) -> Row:
    x = case.request
    row: Row = dict(
        scene=x.task.scene,
        variant=case.name,
        late_revocation=bool(x.updates),
        at=x.task.at,
        recheck_at=x.recheck_at,
        expected_status=case.status,
        expected_action=case.action,
        status="error",
        reason="exception",
        action="error",
        errors=[],
    )
    started = perf_counter_ns()
    try:
        result = run(x) if case.provider is None else run(x, provider=case.provider)
        row["elapsed_ns"] = perf_counter_ns() - started
        data, permit = result.internal, result.permit
        trigger = data["trigger"]
        row.update(
            status=data["status"],
            reason=data["reason"],
            action=trigger["action"],
            terminal_stage=data["stages"][-1]["stage"],
            trigger_reason=trigger["reason"],
            required=sorted(data.get("required", [])),
            optional=sorted(data.get("optional", [])),
            fields=sorted(data["preview"]),
        )
        expected = (case.required | case.optional) if case.status == "ready" else {}
        errors = row["errors"]
        if row["status"] != case.status:
            errors.append("status")
        if row["action"] != case.action:
            errors.append("action")
        if (
            case.required
            and case.action in {"start", "refresh", "replan"}
            and row["terminal_stage"] != "E"
        ):
            errors.append("recheck")
        if case.reason and row["reason"] != case.reason:
            errors.append("reason")
        if case.activity and data.get("activity") != case.activity:
            errors.append("activity")
        if data["preview"] != expected:
            errors.append("projection")
        if (permit is not None) != (case.status == "ready") or (
            permit and permit.projection != expected
        ):
            errors.append("permit")
        if permit and set(case.forbidden).intersection(permit.packet.fields):
            errors.append("forbidden")
        if case.required and case.action in {"start", "refresh", "replan"}:
            if row["required"] != sorted(case.required):
                errors.append("required")
            if row["optional"] != sorted(case.optional):
                errors.append("optional")
        if case.name in {"update", "expired", "revoke"} and sorted(
            trigger["changed"]
        ) != sorted(_TARGETS[x.task.scene].correction):
            errors.append("dependency")
    except Exception as exc:
        # Continue counting the other positions. Never write source text or an
        # exception message to the report, and fail the entire run at exit.
        row.setdefault("elapsed_ns", perf_counter_ns() - started)
        row["errors"].append(type(exc).__name__)
    return row


def _group(cases: Iterator[Case]) -> Row:
    rows = [check_case(case) for case in cases]
    times = sorted(row["elapsed_ns"] for row in rows)
    passed = sum(not row["errors"] for row in rows)
    return dict(
        total=len(rows),
        passed=passed,
        failed=len(rows) - passed,
        statuses=dict(Counter(row["status"] for row in rows)),
        reasons=dict(Counter(row["reason"] for row in rows)),
        actions=dict(Counter(row["action"] for row in rows)),
        trigger_reasons=dict(
            Counter(row.get("trigger_reason", "exception") for row in rows)
        ),
        missed_by_action=dict(
            Counter(
                row["expected_action"]
                for row in rows
                if row["action"] != row["expected_action"]
            )
        ),
        unexpected_by_action=dict(
            Counter(
                row["action"] for row in rows if row["action"] != row["expected_action"]
            )
        ),
        elapsed_ns=dict(
            mean=round(sum(times) / len(times)),
            p95=times[ceil(0.95 * len(times)) - 1],
            max=times[-1],
        ),
        rows=rows,
    )


def build_report() -> Row:
    groups = dict(
        matrix=_group(positions()),
        semantics=_group(semantics()),
        controls=_group(controls()),
    )
    return dict(
        version=VERSION,
        baseline="440f36b",
        synthetic=True,
        scope="本地合成开发回归。复核两臂共享前缀。ready 仅代表可预览，不代表已交付或成功执行。",
        timing="at 和 recheck_at 为逻辑时刻。elapsed_ns 用单调时钟测量进程内 run 调用，排除样例构造、报表和真实外部服务。",
        ok=all(
            g["failed"] == 0 and g["total"] == n
            for g, n in zip(groups.values(), (60, 9, 9), strict=True)
        ),
        **groups,
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, required=True)
    out = parser.parse_args(argv).out
    report = build_report()
    out.parent.mkdir(parents=True, exist_ok=True)
    with out.open("x", encoding="utf-8") as handle:
        json.dump(report, handle, ensure_ascii=False, sort_keys=True, indent=2)
        handle.write("\n")
    print(
        json.dumps(
            {
                "ok": report["ok"],
                **{
                    k: v["passed"]
                    for k, v in report.items()
                    if isinstance(v, dict) and "passed" in v
                },
            }
        )
    )
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
