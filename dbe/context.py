"""Two-stage Context shadow review. Never sends anything to an end user."""

from typing import Any

from . import grading, oracle
from .context_profiles import PROFILES
from .context_types import Candidate, Preview, Requirements, Task
from .engine import build
from .intent_v2 import check_constraints, parse_intent
from .paper_pool import rank_pool
from .question_alignment import alignment_issue, render_context_question
from .scenarios import compile_scenario
from .selection import POLICY, make_plan, package_key
from .wire import digest

Row = dict[str, Any]
SCOPE = ("principal", "recipient", "purpose", "entity")


def _scenario(task: Task) -> Row:
    p = PROFILES[task.scene]
    s = task.model_dump(include=set(SCOPE))
    s.update(
        id=task.entity,
        family=task.scene,
        title=p.title,
        seed=0,
        components=[],
        fields=list(p.labels),
        fixed=[task.at],
        observations=[o.model_dump() for o in task.observations],
    )
    s["question"] = render_context_question(s)
    return compile_scenario(s)


def _snapshot(s: Row, at: str) -> Row:
    return oracle.reference(s, at, at)


def _delta(task: Task, prev: Row, now: Row, prior: Row, needs: Row) -> Row:
    p = PROFILES[task.scene]
    watched = set(needs["required"] + needs["optional"])
    changed = [
        f
        for f in p.labels
        if f in watched and now["fields"][f] != prev["fields"].get(f)
    ]
    source = {
        "task_start": "应用任务",
        "login": "会话入口",
        "event": "来源更新",
        "goal": "用户指令",
        "timer": "有效期计时",
    }[task.signal]

    def reason(action: str, text: str, emit: bool) -> Row:
        return dict(
            action=action, reason=text, source=source, changed=changed, emit=emit
        )

    if not needs["required"] or needs["unclear"]:
        return reason(
            "等待确认", "没有明确的当前必需项，或指令存在冲突。请补充本次任务。", False
        )
    if task.signal in {"login", "task_start"}:
        return reason(
            "创建首卷", "已给出任务、接收方和用途，按当前授权快照建立考点。", True
        )
    if prior.get("expected") != needs.get("expected") or any(
        prior[k] != needs[k] for k in ("required", "optional", "forbidden", "unclear")
    ):
        return reason("重新组卷", "本次目标或允许使用的字段发生变化。", True)
    if changed:
        names = "、".join(p.labels[f] for f in changed)
        blocked = any(now["fields"][f]["status"] == "withheld" for f in changed)
        return reason(
            "立即停用" if blocked else "更新参考",
            names + "的值、可用状态或依据已变化。",
            True,
        )
    return reason(
        "无需重出", "本次任务依赖的已授权事实、依据与字段要求保持不变。", False
    )


def _facts(s: Row, at: str, prev: Row, now: Row, forbidden: set[str]) -> list[Row]:
    sources = {
        o["event_id"]: o["source"]
        for o in oracle.visible(s, at, at)
        if o["entity"] == s["entity"]
    }
    result = []
    for f, label in PROFILES[s["family"]].labels.items():
        item = now["fields"][f]
        status = "withheld" if f in forbidden else item["status"]
        ok = status == "known"
        proofs = item["proofs"][0] if ok else []
        result.append(
            dict(
                key=f,
                label=label,
                before=prev["fields"].get(f, {}).get("value")
                if status != "withheld"
                else None,
                value=item["value"] if ok else None,
                status=status,
                evidence=proofs,
                source="、".join(sorted({sources[k] for k in proofs})) or "—",
            )
        )
    return result


def _result(out: Row, status: str, msg: str) -> Row:
    out.update(status=status, message=msg)
    return dict(out, decision_id=digest(out))


def _question(s: Row, fields: list[str]) -> Row:
    scoped = dict(s, fields=fields)
    scoped["question"] = render_context_question(scoped)
    if alignment_issue(scoped, scoped["question"]) is not None:
        raise ValueError("unaligned prompt")
    return scoped


def _prepare(t: Task) -> tuple[Row, Row, Row, Row]:
    """Freeze candidate-independent paper and reference before reading any package."""
    s = _scenario(t)
    p = PROFILES[t.scene]
    now = _snapshot(s, t.at)
    prev = _snapshot(s, t.previous_at) if t.previous_at else {"fields": {}}

    def resolve(brief: str, spec: Requirements | None) -> Row:
        if spec is None:
            return parse_intent(brief, p.aliases)
        return dict(
            required=spec.required,
            optional=spec.optional,
            forbidden=spec.forbidden,
            unclear=[],
            reasons={
                k: "上游确认 · " + spec.source
                for k in spec.required + spec.optional + spec.forbidden
            },
            expected=spec.expected,
        )

    needs = resolve(t.brief, t.requirements)
    prior = (
        resolve(t.previous_brief or "", t.previous_requirements)
        if t.previous_brief is not None or t.previous_requirements
        else needs
    )
    for key, value in needs.get("expected", {}).items():
        fact = now["fields"][key]
        if fact["status"] == "known" and fact["value"] != value:
            needs["unclear"].append(key)
            needs["reasons"][key] = "已确认的条件与当前凭证不一致，等待澄清。"
    if t.scene == "fitness" and not t.requirements:
        facts = {
            k: f["value"]
            for k, f in now["fields"].items()
            if f["status"] == "known" and k not in needs["forbidden"]
        }
        for field, issue in check_constraints(t.brief, facts).items():
            if field not in needs["unclear"]:
                needs["unclear"].append(field)
            needs["reasons"][field] = issue
    trigger = _delta(t, prev, now, prior, needs)
    allowed = {k for k, v in now["fields"].items() if v["status"] == "known"}
    out: Row = dict(
        scene=t.scene,
        title=p.title,
        at=t.at,
        brief=t.brief,
        trigger=trigger,
        policy=POLICY,
        interpretation="confirmed" if t.requirements else "zh-bounded/2",
        labels=p.labels,
        **{k: v for k, v in needs.items() if k != "expected"},
        previous_required=prior["required"] if t.previous_at else [],
        facts=_facts(s, t.at, prev, now, set(needs["forbidden"])),
        papers=[],
        packages=[],
        delivery={},
        status="waiting",
        message="请提供候选 Context。",
        selected=[],
        reference={},
        snapshot_id=digest([s["id"], t.scene, t.at, now["view_digest"], needs]),
    )
    if now["review"] or prev.get("review") or needs["unclear"] or not needs["required"]:
        out.update(status="clarify", message="目的、限制或来源记录有歧义，暂不交付。")
        if now["review"] or prev.get("review"):
            out.update(
                facts=[],
                trigger=dict(
                    trigger, emit=False, action="等待复核", reason="来源记录需要复核。"
                ),
            )
        return out, s, now, {}
    if not trigger["emit"]:
        out.update(
            status="unchanged", message="没有相关变化，不重复组卷。此回放不复用旧交付。"
        )
        return out, s, now, {}
    if t.proposals:
        plan = rank_pool(s, t.proposals, needs, allowed, p.labels)
        out.update(policy=plan["policy"], assessed_optional=plan["optional"])
    else:
        plan = make_plan(needs, p.labels, allowed, t.count)
        for row in plan["papers"]:
            row["question"] = _question(s, row["fields"])["question"]
    out.update(
        papers=plan["papers"], selected=plan["selected"], weights=plan["weights"]
    )
    if not plan["selected"]:
        missing = set(needs["required"]) - allowed
        out.update(
            status="abstain",
            message="所提交试卷均不满足条件，需重新组卷。"
            if not missing
            else "必需信息缺少有效授权或证据，无法选卷。请核实"
            + "、".join(p.labels[f] for f in p.labels if f in missing)
            + "。",
        )
        return out, s, now, plan
    # A selected proposal must pass the same native, exact-time gates as a
    # regular task. A failed gate can never be silently replaced by an easier test.
    chosen = _question(s, plan["selected"])
    check = build(chosen, strategy="static", detector=False)["tasks"][0]
    if check["status"] != "VALIDATED" or check["reference"]["fields"] != {
        f: now["fields"][f] for f in plan["selected"]
    }:
        out.update(
            status="blocked",
            message="卷面未通过原生检查，本次停止交付。",
            validation=check["validation"]["reasons"],
        )
        return out, s, now, plan
    out.update(
        reference=check["reference"]["fields"], paper_digest=check["public_digest"]
    )
    return out, s, now, plan


def prepare(t: Task) -> Row:
    out, _, _, _ = _prepare(t)
    return _result(out, out["status"], out["message"])


def _gate(candidate: Candidate, s: Row, ref: Row, plan: Row) -> str:
    if any(getattr(candidate, k) != s[k] for k in SCOPE):
        return "用户、任务、接收方或用途不匹配"
    if set(candidate.fields) - set(ref["fields"]) or set(plan["forbidden"]) & set(
        candidate.fields
    ):
        return "含场景外或明确禁止的字段"
    if ref["review"] or any(
        ref["fields"][k]["status"] != "known" for k in candidate.fields
    ):
        return "含未确认、过期或无权使用的字段"
    expected = dict(ref, fields={k: ref["fields"][k] for k in candidate.fields})
    verdict = grading.grade(
        expected, {"fields": {k: c.model_dump() for k, c in candidate.fields.items()}}
    )
    if not verdict["passed"]:
        return "值或证据不符，涉及" + "、".join(
            PROFILES[s["family"]].labels[k]
            for k, v in verdict["fields"].items()
            if not v
        )
    return ""


def evaluate(request: Preview) -> Row:
    t = request.task
    out, s, now, plan = _prepare(t)
    out["plan_id"] = digest(out)
    if request.expected_plan_id and request.expected_plan_id != out["plan_id"]:
        raise ValueError("stale or mismatched plan")
    # Recheck every exit path, including insufficient evidence, no matching
    # package and fields outside the winner. Suppress retired facts in audit views.
    updated = compile_scenario(
        dict(
            s,
            observations=s["observations"] + [o.model_dump() for o in request.updates],
        )
    )
    current = _snapshot(updated, request.recheck_at)
    out["recheck_at"] = request.recheck_at
    if current["review"]:
        out.update(facts=[], reference={})
        return _result(out, "blocked", "交付前的授权或记录需要复核。")
    for fact in out["facts"]:
        key = fact["key"]
        if current["fields"][key] != now["fields"][key]:
            out["reference"].pop(key, None)
            fact.update(
                before=None,
                value=None,
                status="withheld"
                if current["fields"][key]["status"] == "withheld"
                else "unknown",
                source="—",
                evidence=[],
            )
    if out["status"] != "waiting":
        return _result(out, out["status"], out["message"])
    candidates = {c.id: c for c in request.candidates}
    for c in candidates.values():
        problem = _gate(c, s, now, plan)
        missing = [f for f in plan["selected"] if f not in c.fields]
        keys = tuple(c.fields)
        score = 0
        if not problem:
            score = -package_key(plan, keys)[0]
            if missing:
                problem = "缺少必需项" + "、".join(out["labels"][f] for f in missing)
        hit = len(set(c.fields) & set(plan["optional"]))
        out["packages"].append(
            dict(
                id=c.id,
                fields=sorted(set(c.fields) & set(out["labels"])),
                score=score,
                eligible=not problem,
                selected=False,
                reason=problem or f"全部必需项通过，另满足 {hit} 项偏好（+{2 * hit}）",
            )
        )
    out["packages"].sort(
        key=lambda r: (
            not r["eligible"],
            -r["score"],
            len(r["fields"]),
            r["fields"],
            r["id"],
        )
    )
    if not out["packages"] or not out["packages"][0]["eligible"]:
        return _result(out, "abstain", "没有同时满足全部硬性条件和整包校验的 Context。")
    winner = out["packages"][0]
    winner["selected"] = True
    package = candidates[winner["id"]]
    # A separate proof and access check at handoff, including all unasked fields.
    issue = _gate(package, updated, current, plan)
    if issue:
        out["reference"] = {}
        out["facts"] = []
        out["packages"][0].update(
            eligible=False, selected=False, reason="交付前复核未通过"
        )
        return _result(
            out, "blocked", "交付前来源或授权发生变化，已拦截。" + issue + "。"
        )
    wanted = set(plan["selected"] + plan["optional"])
    out["delivery"] = {
        k: package.fields[k].value
        for k in s["fields"]
        if k in wanted and k in package.fields
    }
    return _result(out, "ready", "已通过整包及交付前复核。仅预览本次所需内容，未发送。")
