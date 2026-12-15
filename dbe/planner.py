"""Causal, gold-free proposals. Coverage selection is a separate frozen batch step."""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

from .wire import digest

Row = dict[str, Any]
RULES = {
    "new": ("事实建立", "缺少首次可信确认"),
    "update": ("增量更新", "保留旧值或覆盖未改字段"),
    "retract": ("撤回处理", "已撤回的信息仍被引用"),
    "revoked": ("授权撤销", "撤权后继续披露"),
    "restored": ("授权恢复", "旧禁令残留"),
    "conflict": ("冲突识别", "同权冲突时武断给出单一答案"),
    "resolved": ("冲突消解", "新确认后仍报告冲突"),
    "expired": ("有效期", "沿用过期版本"),
    "future_effective": ("生效时点", "提前或遗漏新版本"),
    "pending": ("回执状态", "把待确认当成完成"),
    "evidence": ("证据刷新", "值不变时继续引用旧证据"),
    "preference": ("偏好维护", "忽略新偏好"),
    "reliability": ("来源可信度", "沿用低可信凭证"),
    "requirements": ("需求变化", "没有调整所需字段"),
}


def shift(at: str, seconds: int) -> str:
    return (datetime.fromisoformat(at) + timedelta(seconds=seconds)).isoformat()


def _revokes(change: Row) -> bool:
    """Include scheduled revocations and expired grants."""
    return any(
        change["after_status"][field] == "withheld"
        and change["before_status"][field] != "withheld"
        for field in change["fields"]
    )


def _revocation(task: Row) -> bool:
    return task["channel"] == "dynamic" and _revokes(task["trigger"])


def branch(s: Row, t: Row) -> Row:
    """Only test-world transformations. Never copy a reference into the branch."""
    if t["channel"] not in ("counterfactual", "metamorphic"):
        return s
    records = list(s["observations"])
    if t["channel"] == "counterfactual":
        proof = t["trigger"]["evidence"][0]
        records = [e for e in records if e["event_id"] != proof]
    else:
        original = next(e for e in records if e["id"] == t["trigger"]["delivery"])
        records.append(
            dict(
                original,
                id="dup" + digest(t["id"])[:18],
                observed_at=t["at"],
                available_at=t["at"],
            )
        )
    return dict(s, observations=records)


def plan(s: Row, changes: list[Row], spec: Row) -> tuple[list[Row], dict[str, str]]:
    strategy = spec["strategy"]
    view = [
        s[k] for k in ("id", "entity", "fields", "principal", "recipient", "purpose")
    ]
    responsive = strategy == "responsive"
    fixed = set(s["fixed"])
    if strategy in ("reserved", "responsive") and spec["quota"] < len(fixed):
        raise ValueError(f"{strategy} quota must cover every fixed checkpoint")
    if responsive:
        # An as-of question about the past cannot stand in for the current state.
        fixed = {at for at in fixed if spec["valid_times"].get(at, at) == at}
    losses: dict[str, str] = {}
    pool: list[Row] = []

    def offer(at: str, channel: str, trigger: Row | None = None) -> None:
        capability, failure = ("时间回放", "当前状态或字段出处错误")
        reason = "预先登记的查询时点，校验授权范围内可知的事实和出处。"
        if trigger:
            capability, failure = RULES.get(
                trigger["kind"], ("稳定性", "无效投递改变已确认结论")
            )
            reason = f"{trigger['rationale']}。检验{capability}，识别{failure}。"
            if channel == "metamorphic":
                reason += "重复投递后结论和出处应保持一致。"
            if channel == "counterfactual":
                reason += "移除决定性证据，重新建立可回答范围。"
        variant = (
            channel if channel in ("metamorphic", "counterfactual") else "observed"
        )
        valid = (
            spec["valid_times"].get(at, at) if channel in ("fixed", "static") else at
        )
        key = digest(
            [
                view,
                at,
                valid,
                variant,
                trigger["delivery"] if trigger and variant != "observed" else "",
            ]
        )
        pool.append(
            dict(
                id=key[:24],
                semantic_key=key,
                at=at,
                valid_at=valid,
                knowledge_as_of=at,
                scenario_id=s["id"],
                principal=s["principal"],
                recipient=s["recipient"],
                purpose=s["purpose"],
                channel=channel,
                trigger=trigger,
                question=s["question"],
                capability=capability,
                failure_mode=failure,
                rationale=reason,
                scope="authorized_prefix",
                output_schema="context.fields/2",
                budget=spec["budget"],
                version="planner/2",
                deduplication="unique",
                difficulty=len(s["fields"]),
            )
        )

    for at in s["fixed"][-1:] if strategy == "static" else s["fixed"]:
        offer(at, "static" if strategy == "static" else "fixed")
    audience = "/".join(s[x] for x in ("principal", "recipient", "purpose"))
    permitted = {
        o["id"]
        for o in s["observations"]
        if "*" in o["access"] or audience in o["access"]
    }
    emissions = [
        c
        for c in changes
        if c["delivery"] not in spec["cut"]
        and c["delivery"].split(":")[-1] in permitted
    ]
    for c in changes:
        if c["delivery"] in spec["cut"]:
            losses[c["delivery"]] = "emitter_cut"
    if strategy in ("dynamic", "coverage", "reserved", "responsive"):
        # Only the last transition of a field at each tick can have a non-empty
        # visibility window. Same-second arrivals are ordered by the detector.
        last = {
            (c["at"], field): c["delivery"]
            for c in changes
            if responsive and c["positive"]
            for field in c["fields"]
        }
        for c in emissions:
            d = c["delivery"]
            # Responsive mode captures the current observation immediately.
            # Only optional negative controls retain their configured delay.
            at = (
                c["at"]
                if responsive and c["positive"]
                else shift(c["at"], spec["delay"])
            )
            if not c["positive"]:
                if (
                    "withheld" in c.get("before_status", {}).values()
                    or "withheld" in c.get("after_status", {}).values()
                ):
                    continue
                if (
                    (strategy == "coverage" or "negative" in spec["channels"])
                    and c["kind"] not in ("restricted", "unrecognized")
                    and at not in fixed
                ):
                    offer(at, "negative", c)
                continue
            if c["at"] in fixed:
                losses[d] = "fixed_at_detection"
                continue
            if responsive and any(last[c["at"], f] != d for f in c["fields"]):
                losses[d] = "superseded_same_tick"
                continue
            # Dispatch-time expiry: only changes visible up to this tick can cancel it.
            if not responsive and any(
                c["at"] < other["at"] <= at and set(c["fields"]) & set(other["fields"])
                for other in emissions
            ):
                losses[d] = "missed_window"
                continue
            if at in fixed:
                losses[d] = "scheduled_overlap"
                continue
            if spec["difficulty"] not in (
                "all",
                "multi" if len(c["fields"]) > 1 else "single",
            ):
                losses[d] = "difficulty"
                continue
            offer(at, "coverage" if strategy == "coverage" else "dynamic", c)
            for channel in spec["channels"]:
                # Dropping a revocation in a diagnostic branch would expose
                # facts the current permission snapshot requires withholding.
                if responsive and channel == "counterfactual" and _revokes(c):
                    continue
                if channel != "negative" and ":" not in d:
                    offer(at, channel, c)
    # Coverage chooses rare capability x changed-field combinations, without seeing gold or performance.
    if strategy == "coverage":
        covered: set[tuple[str, str]] = set()
        ordered: list[Row] = []
        while pool and len(ordered) < spec["quota"]:

            def gain(t: Row) -> tuple[int, int]:
                pairs = {
                    (t["capability"], f)
                    for f in (t["trigger"]["fields"] if t["trigger"] else s["fields"])
                }
                return (int(t["channel"] == "coverage"), len(pairs - covered))

            best = max(pool, key=gain)
            pool.remove(best)
            covered.update(
                (best["capability"], f)
                for f in (best["trigger"]["fields"] if best["trigger"] else s["fields"])
            )
            ordered.append(best)
        pool = ordered + pool
    elif strategy in ("reserved", "responsive"):
        # Only the predeclared calendar may pre-empt a dispatch. Within the
        # surplus, later events cannot displace earlier probes. Break same-tick
        # ties in favor of observed changes over optional diagnostic channels.
        pool.sort(
            key=lambda t: (
                t["channel"] != "fixed",
                t["at"],
                t["channel"] != "dynamic",
                responsive and not _revocation(t),
            )
        )
    else:
        pool.sort(key=lambda t: (t["at"], t["trigger"] is None))
    chosen: dict[str, Row] = {}
    # Ring-fence one surplus slot *before* seeing any events. Never evict a
    # previously dispatched check. The slot can stay unused on quiet streams.
    reserve = responsive and spec["quota"] > len(s["fixed"])
    for t in pool:
        revoke = responsive and _revocation(t)
        reason = ""
        if t["id"] in chosen:
            reason = "coalesced_same_tick" if responsive else "duplicate"
        elif len(chosen) >= spec["quota"]:
            reason = "revocation_quota" if revoke else "quota"
        elif reserve and not revoke and len(chosen) == spec["quota"] - 1:
            reason = "reserved_for_revocation"
        if reason:
            if t["trigger"] and t["channel"] in ("dynamic", "coverage"):
                losses[t["trigger"]["delivery"]] = reason
        else:
            chosen[t["id"]] = t
            if revoke:
                reserve = False
    return sorted(chosen.values(), key=lambda t: (t["at"], t["id"])), losses
