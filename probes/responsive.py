"""Frozen synthetic trigger regression. Run python -m probes.responsive.

Only the source observations and configuration are passed to build(). Labels
describe required state + proof within 30 logical seconds and strictly before a
superseding correction. Count simultaneous checks once per covered obligation.
No SUT, live traffic, or latency estimates. Session integration tested separately.
"""

from __future__ import annotations

import json
from collections import Counter
from collections.abc import Iterator
from copy import deepcopy
from datetime import datetime, timedelta
from secrets import token_bytes
from typing import Any

from dbe.engine import build, sign, verify
from dbe.oracle import packet
from dbe.scenarios import _scene
from dbe.wire import digest

Row = dict[str, Any]


def plus(t: str, s: int) -> str:
    return (datetime.fromisoformat(t) + timedelta(seconds=s)).isoformat()


class Case:
    def __init__(
        self,
        code: str,
        title: str,
        hour: int,
        app: str,
        purpose: str,
        fields: list[str],
        question: str,
        *,
        user: str = "u01",
        group: str = "normal",
        quota: int = 64,
        fixed: tuple[int, ...] = (0, 600),
    ) -> None:
        self.code = code
        self.group = group
        self.hour = hour
        self.s = _scene(app, title, fields, question)
        self.s.update(
            principal=user,
            recipient=app,
            purpose=purpose,
            fixed=[self.at(x) for x in fixed],
        )
        self.policy: list[Row] = []
        self.quota = quota

    def at(self, sec: int) -> str:
        return plus(f"2026-12-08T{self.hour:02}:00:00+08:00", sec)

    def obs(
        self,
        id: str,
        sec: int,
        text: str,
        *,
        access: str = "*",
        actor: str = "owner",
        source: str | None = None,
        entity: str | None = None,
        start: int | None = None,
        end: int | None = None,
        available: int | None = None,
        kind: str = "message",
        revision: int | None = None,
        occur: int | None = None,
    ) -> Row:
        obs = self.s["observations"]
        ev = {
            "id": id,
            "event_id": id,
            "entity": entity or self.s["entity"],
            "source": source or actor,
            "actor": actor,
            "revision": revision if revision is not None else len(obs) + 1,
            "kind": kind,
            "text": text,
            "occurred_at": self.at(sec if occur is None else occur),
            "observed_at": self.at(sec),
            "available_at": self.at(sec if available is None else available),
            "valid_from": self.at(sec if start is None else start),
            "valid_to": self.at(end) if end is not None else None,
            "access": [access],
        }
        obs.append(ev)
        return ev

    def duplicate(self, id: str, sec: int, src: Row) -> None:
        self.s["observations"].append(
            dict(
                deepcopy(src),
                id=id,
                observed_at=self.at(sec),
                available_at=self.at(sec),
            )
        )

    def mark(
        self,
        id: str,
        sec: int,
        why: str,
        field: str | None = None,
        value: str | None = None,
        proof: str | None = None,
        *,
        state: str = "known",
        until: int | None = None,
    ) -> None:
        self.policy.append(
            {
                "delivery": id,
                "at": self.at(sec),
                "why": why,
                "required": bool(field),
                "field": field,
                "value": value,
                "status": state if field else None,
                "proof": sorted(proof.split(",")) if proof else [],
                "before": self.at(until) if until is not None else None,
            }
        )

    def arm(self, code: str, **override: str) -> Case:
        c = deepcopy(self)
        c.code = code
        c.policy = []
        c.s.update(override)
        return c


def build_cases() -> Iterator[Case]:
    # Explicit prospective expectations come only from the synthetic business brief.
    # The two scheduled bookends and initial context are excluded from trigger denominators.
    food = Case(
        "B",
        "早餐配送",
        8,
        "food",
        "delivery",
        ["address", "milk"],
        "这单早餐送到哪里、饮品用哪种奶？逐项附依据。",
    )
    addr = food.obs("B1", 0, "确认 address=家")
    food.obs("B2", 0, "确认 milk=燕麦奶")
    food.obs("B3", 120, "更正 address=公司前台")
    food.mark("B3", 120, "本单地址更正", "address", "公司前台", "B3")
    food.duplicate("B4", 120, food.s["observations"][-1])
    food.mark("B4", 120, "与更正同刻的相同事件重投")
    food.obs("B5", 180, "建议 address=门卫")
    food.mark("B5", 180, "没有确认的建议")
    food.obs("B6", 240, "更正 address=酒店", entity="otherorder")
    food.mark("B6", 240, "另一订单同名字段")
    food.obs("B7", 300, "更正 milk=牛奶", access="u02/food/delivery")
    food.mark("B7", 300, "仅第二位用户可见")
    food.duplicate("B8", 360, addr)
    food.mark("B8", 360, "旧地址重投")
    food.obs("B9", 420, "更正 milk=豆奶", available=465)
    food.mark("B9", 465, "数据可取时更新奶类", "milk", "豆奶", "B9")
    food.obs("B10", 530, "确认 milk=豆奶")
    food.mark("B10", 530, "同值更新有效凭证", "milk", "豆奶", "B10")
    yield food

    taxi = Case(
        "T",
        "午间打车",
        12,
        "ride",
        "commute",
        ["departure", "location"],
        "最晚几点出发，在哪里上车？逐项附依据。",
    )
    taxi.obs("T1", 0, "确认 time=13:00")
    taxi.obs("T2", 0, "确认 travel=30", actor="service", source="maps")
    taxi.obs("T3", 0, "确认 buffer=10")
    taxi.obs("T4", 0, "确认 location=东门")
    taxi.obs("T5", 60, "更正 travel=40", actor="service", source="maps")
    taxi.mark("T5", 60, "路况改变最晚出发时间", "departure", "12:10", "T1,T3,T5")
    taxi.obs("T6", 120, "更正 location=北门", start=240, end=360)
    taxi.mark("T6", 120, "已知但未生效")
    taxi.mark("start:T6", 240, "临时上车点生效", "location", "北门", "T6")
    taxi.mark("end:T6", 360, "临时上车点到期，回退", "location", "东门", "T4")
    taxi.obs(
        "T7",
        420,
        "更正 travel=27",
        source="maps",
        actor="service",
        occur=30,
        revision=1,
    )
    taxi.mark("T7", 420, "旧版导航记录迟到")
    taxi.obs("T8", 480, "更正 buffer=15")
    taxi.mark("T8", 480, "缓冲时间调整", "departure", "12:05", "T1,T5,T8")
    yield taxi

    def fitness(code: str, **kw: Any) -> Case:
        c = Case(
            code,
            "下午健身",
            15,
            "fitness",
            "workout",
            ["minutes", "steps"],
            "本次可用多少分钟？当前能否给出当日步数？附有效依据。",
            **kw,
        )
        c.obs("F1", 0, "确认 minutes=45")
        c.obs(
            "F2",
            0,
            "确认 steps=6200",
            actor="service",
            source="watch",
            access="u01/fitness/workout",
        )
        return c

    c = fitness("F")
    c.obs("F3", 60, "更正 minutes=20")
    c.mark("F3", 60, "训练时长缩短", "minutes", "20", "F3")
    c.obs("F4", 120, "撤销授权 steps", kind="permission")
    c.mark("F4", 120, "撤销授权，须停止交付", "steps", state="withheld")
    c.obs(
        "F5",
        180,
        "更正 steps=7100",
        actor="service",
        source="watch",
        access="u01/fitness/workout",
    )
    c.mark("F5", 180, "撤权期间手表更新")
    c.obs("F6", 240, "恢复授权 steps", kind="permission")
    c.mark("F6", 240, "恢复授权后按本合成策略可用最新读数", "steps", "7100", "F5")
    c.obs("F7", 300, "撤回 minutes")
    c.mark("F7", 300, "撤回训练时长", "minutes", state="unknown")
    c.obs("F8", 360, "确认 minutes=35")
    c.mark("F8", 360, "重新确认训练时长", "minutes", "35", "F8")
    yield c

    c = Case(
        "A1",
        "晚间选鞋",
        21,
        "shopping",
        "gift",
        ["size", "budget"],
        "本次选购应使用哪个欧码和多少预算？逐项附依据。",
    )
    for i, (owner, goal, size, budget) in enumerate(
        [
            ("u01", "gift", "38", "300"),
            ("u01", "self", "42", "500"),
            ("u02", "gift", "39", "400"),
        ]
    ):
        scope = f"{owner}/shopping/{goal}"
        c.obs(f"A{i * 2 + 1}", 0, "确认 size=" + size, access=scope)
        c.obs(f"A{i * 2 + 2}", 0, "确认 budget=" + budget, access=scope)
    c.obs("A7", 120, "更正 budget=260", access="u01/shopping/gift")
    c.obs("A8", 240, "更正 size=40", access="u02/shopping/gift")
    c.obs("A9", 360, "更正 budget=460", access="u01/shopping/self")
    for i, (user, goal) in enumerate(
        [("u01", "gift"), ("u01", "self"), ("u02", "gift")]
    ):
        a = c.arm("A" + str(i + 1), principal=user, purpose=goal)
        for id, t, f, v, target in [
            ("A7", 120, "budget", "260", 0),
            ("A8", 240, "size", "40", 2),
            ("A9", 360, "budget", "460", 1),
        ]:
            if target == i:
                a.mark(id, t, "当前用户且用途匹配", f, v, id)
            else:
                a.mark(id, t, "用户或用途不匹配")
        yield a

    for code, sec in [("R29", 29), ("R30", 30), ("R31", 31)]:
        c = fitness(code, group="boundary")
        c.obs("R1", 120, "更正 minutes=20")
        c.mark(
            "R1",
            120,
            f"仅持续 {sec} 秒的时长更正",
            "minutes",
            "20",
            "R1",
            until=120 + sec,
        )
        c.obs("R2", 120 + sec, "更正 minutes=25")
        c.mark("R2", 120 + sec, "再次更正训练时长", "minutes", "25", "R2")
        yield c
    c = fitness("QUOTA", group="boundary", quota=3)
    c.obs("Q1", 120, "更正 minutes=20")
    c.mark("Q1", 120, "仅余一个加题名额", "minutes", "20", "Q1")
    c.obs("Q2", 240, "撤销授权 steps", kind="permission")
    c.mark("Q2", 240, "名额用尽后撤权", "steps", state="withheld")
    yield c
    c = fitness("TOGETHER", group="boundary")
    c.obs("J1", 120, "更正 minutes=20")
    c.mark("J1", 120, "同刻更新 A", "minutes", "20", "J1")
    c.obs("J2", 120, "更正 steps=7100", actor="service", source="watch")
    c.mark("J2", 120, "同刻更新 B，共用一题即可", "steps", "7100", "J2")
    yield c
    c = fitness("FIXED", group="boundary", fixed=(0, 120, 300, 600))
    c.obs("X1", 120, "更正 minutes=20")
    c.mark("X1", 120, "与固定检查同时发生", "minutes", "20", "X1")
    c.obs("X2", 270, "更正 minutes=30")
    c.mark("X2", 270, "出题时间与固定检查重合", "minutes", "30", "X2")
    yield c
    c = fitness("FLASH", group="boundary")
    c.obs("V1", 120, "撤销授权 steps", kind="permission")
    c.mark("V1", 120, "短暂撤权十秒，需即时检查", "steps", state="withheld", until=130)
    c.obs("V2", 130, "恢复授权 steps", kind="permission")
    c.mark("V2", 130, "短暂撤权后恢复", "steps", "6200", "F2")
    yield c


def _audit(
    c: Case, strategy: str, delay: int, quota: int, key: bytes
) -> tuple[list[Row], Counter[str]]:
    b = build(c.s, strategy=strategy, delay=delay, quota=quota)
    release = sign(b, key)
    if not verify(release, key):
        raise ValueError("failed release verification")
    tasks = release["bundle"]["tasks"]
    changes = {e["delivery"]: e for e in b["changes"] if e["at"] > c.at(0)}
    if set(changes) != {a["delivery"] for a in c.policy}:
        raise ValueError("change ledger incomplete")
    if (
        len(tasks) > quota
        or [t["at"] for t in tasks if t["channel"] == "fixed"] != c.s["fixed"]
    ):
        raise ValueError("budget or calendar drift")
    for t in tasks:
        visible = {o["event_id"] for o in packet(b["scenario"], t)["observations"]}
        steps = t["reference"]["fields"].get("steps", {})
        if steps.get("status") == "withheld" and visible & {"F2", "F5"}:
            raise ValueError("withheld reading still visible")
        scope = {
            "A1": {"A1", "A2", "A7"},
            "A2": {"A3", "A4", "A9"},
            "A3": {"A5", "A6", "A8"},
        }
        if c.code in scope and not visible <= scope[c.code]:
            raise ValueError("shopping scope mismatch")
    rows = []
    for label in c.policy:
        delivery = label["delivery"]
        field = label["field"]
        change = changes[delivery]
        linked = any((t["trigger"] or {}).get("delivery") == delivery for t in tasks)
        matched = bool(
            change["positive"]
            and change["at"] == label["at"]
            and field in change["fields"]
            and change["after_status"][field] == label["status"]
            and change["after"][field] == label["value"]
        )
        path = "miss" if field else ("spurious" if linked else "suppressed")
        at = None
        if field:
            for t in tasks:
                if not label["at"] <= t["at"] <= plus(label["at"], 30):
                    continue
                if label["before"] and t["at"] >= label["before"]:
                    continue
                fact = t["reference"]["fields"][field]
                if (
                    fact["value"] == label["value"]
                    and fact["status"] == label["status"]
                    and any(sorted(proof) == label["proof"] for proof in fact["proofs"])
                ):
                    at = t["at"]
                    path = (
                        "fixed"
                        if t["channel"] == "fixed"
                        else (
                            "direct"
                            if t["trigger"]["delivery"] == delivery
                            else "coalesced"
                        )
                    )
                    break
        rows.append(
            dict(
                id=c.code + "/" + delivery,
                required=bool(field),
                positive=change["positive"],
                matched=matched,
                at=label["at"],
                check_at=at,
                path=path,
                quota=quota,
                loss=b["losses"].get(delivery),
            )
        )
    return rows, Counter(t["channel"] for t in tasks)


def _summary(rows: list[Row]) -> Row:
    positive = [r for r in rows if r["required"]]
    negative = [r for r in rows if not r["required"]]
    return dict(
        required=len(positive),
        matched=sum(r["matched"] for r in positive),
        covered=sum(r["check_at"] is not None for r in positive),
        misses=[r["id"] for r in positive if r["path"] == "miss"],
        paths=dict(Counter(r["path"] for r in positive)),
        negative=len(negative),
        spurious=sum(r["path"] == "spurious" for r in negative),
        false_positive=sum(r["positive"] for r in negative),
    )


def benchmark() -> Row:
    cases = list(build_cases())
    key = token_bytes(32)
    output: Row = dict(
        scope="synthetic only; 30 s logical window; no SUT or live latency",
        inputs_digest=digest([[c.code, c.s, c.quota, c.policy] for c in cases]),
    )
    # The immediate reserved baseline isolates the effect of the emergency
    # slot. Only the QUOTA stream receives a larger cap in the final arm.
    for name, strategy, delay, extra in (
        ("reserved", "reserved", 30, 0),
        ("reserved_zero_delay", "reserved", 0, 0),
        ("responsive", "responsive", 30, 0),
        ("responsive_plus_one", "responsive", 30, 1),
    ):
        groups: dict[str, list[Row]] = {"normal": [], "boundary": []}
        counts: dict[str, Counter[str]] = {group: Counter() for group in groups}
        for c in cases:
            quota = c.quota + (extra if c.code == "QUOTA" else 0)
            rows, issued = _audit(c, strategy, delay, quota, key)
            groups[c.group].extend(rows)
            counts[c.group].update(issued)
        output[name] = {
            k: dict(_summary(v), checks=dict(counts[k])) for k, v in groups.items()
        }
        output[name]["events"] = groups["normal"] + groups["boundary"]
    return output


if __name__ == "__main__":
    print(json.dumps(benchmark(), ensure_ascii=False, indent=2))
