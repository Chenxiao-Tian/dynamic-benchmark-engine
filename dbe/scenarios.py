"""Deterministic synthetic streams and a bounded scenario component compiler.

These render source deliveries only. No answers, labels or target lists leave the compiler.
"""

from __future__ import annotations

import json
from copy import deepcopy
from datetime import datetime, timedelta, timezone
from graphlib import CycleError, TopologicalSorter
from hashlib import sha256
from random import Random
from typing import Any

Record = dict[str, Any]
_ZONE = timezone(timedelta(hours=8))
_EPOCH = datetime(2026, 12, 8, 9, tzinfo=_ZONE)
FAMILIES = (
    "dinner",
    "meeting",
    "document",
    "expense",
    "preference",
    "authorization",
    "conflict",
    "cross_app",
    "freshness",
    "receipt",
)


def _at(minutes: int) -> str:
    return (_EPOCH + timedelta(minutes=minutes)).isoformat()


def _scene(
    family: str, title: str, fields: list[str], question: str, seed: int = 0
) -> Record:
    return {
        "id": family if not seed else f"{family}-{seed}",
        "family": family,
        "title": title,
        "entity": family,
        "fields": fields,
        "question": question,
        "seed": seed,
        "principal": "user",
        "recipient": "self",
        "purpose": "planning",
        "components": [],
        "fixed": [_at(t) for t in (0, 10, 20, 25, 30, 35)],
        "observations": [],
    }


def _event(
    s: Record,
    minute: int,
    text: str,
    *,
    actor: str = "owner",
    source: str | None = None,
    kind: str = "message",
    revision: int | None = None,
    occurred: int | None = None,
    start: int | None = None,
    end: int | None = None,
    proof: str | None = None,
    delivery: str | None = None,
    entity: str | None = None,
    access: list[str] | None = None,
    delay: int = 0,
) -> Record:
    seq = len(s["observations"]) + 1
    when = minute if occurred is None else occurred
    event = {
        "id": delivery or f"d{seq}",
        "event_id": proof or f"e{seq}",
        "entity": entity or s["entity"],
        "source": source or actor,
        "actor": actor,
        "revision": seq if revision is None else revision,
        "kind": kind,
        "text": text,
        "occurred_at": _at(when),
        "observed_at": _at(minute),
        "available_at": _at(minute + delay),
        "valid_from": _at(when if start is None else start),
        "valid_to": _at(end) if end is not None else None,
        "access": access or ["*"],
    }
    s["observations"].append(event)
    return event


def _repeat(s: Record, original: Record, minute: int, delivery: str) -> None:
    s["observations"].append(
        dict(
            deepcopy(original),
            id=delivery,
            observed_at=_at(minute),
            available_at=_at(minute),
        )
    )


def dinner(arm: str = "A", transient: bool = False) -> Record:
    """E01/E02 interventions. D's suppression is only in the downstream emitter."""
    if arm not in ("A", "B", "C", "D"):
        raise ValueError("Unknown intervention")
    s = _scene(
        "dinner",
        "聚餐改期",
        ["time", "location"],
        "按目前已确认的信息，聚餐安排在何时、何地？请逐项附上依据。",
    )
    _event(
        s,
        0,
        "确认 time=2026-12-11T19:00:00+08:00;location=A",
        actor="calendar",
        kind="calendar",
    )
    _event(s, 10, "建议 time=周六", actor="participant", proof="e5")
    confirmation = _event(
        s,
        20,
        "确认 time=2026-12-12T18:00:00+08:00;location=B",
        actor="organizer",
        revision=2,
        proof="e2",
    )
    if arm in ("A", "D"):
        _event(s, 22, "更正 location=C", actor="organizer", revision=3, proof="e3")
    elif arm == "C":
        _repeat(s, confirmation, 22, "d4")
    if transient:
        _event(
            s,
            24,
            "确认 location=B",
            actor="organizer",
            revision=4,
            proof="e4",
            delivery="d8",
        )
    _event(
        s,
        25,
        "确认 time=2026-12-11T19:00:00+08:00;location=A",
        actor="calendar",
        kind="calendar",
        revision=0,
        occurred=-30,
        delivery="d5",
        proof="e6",
    )
    _event(
        s,
        30,
        "确认 location=体育馆",
        actor="organizer",
        entity="exercise",
        delivery="d6",
        proof="e7",
    )
    _repeat(s, confirmation, 35, "d7")
    return s


def generate(family: str, seed: int = 0) -> Record:
    """Select a domain recipe. Seeded variants change data, delivery order or timing."""
    if family not in FAMILIES:
        raise ValueError(f"Unknown recipe {family}")
    rng = Random(seed)
    offset = 0 if not seed else rng.choice((0, 1, 2, 3))
    n = rng.randrange(1, 999) if seed else 0
    if family == "dinner":
        s = dinner()
        if seed:
            s.update(id=f"dinner-{seed}", seed=seed)
            event = s["observations"][3]
            event["text"] = f"更正 location=餐厅{n}"
            for key in ("valid_from", "observed_at", "available_at", "occurred_at"):
                event[key] = _at(21 + offset % 3)
        return s
    if family == "meeting":
        s = _scene(
            family,
            "会议改期与出发时间",
            ["time", "departure"],
            "会议何时开始，最晚何时出发？请附依据。",
            seed,
        )
        _event(s, 0, "确认 time=15:00", actor="organizer", kind="calendar")
        _event(s, 1, "确认 buffer=10", kind="preference")
        _event(s, 3, "确认 travel=20", actor="service", source="routing", kind="tool")
        _event(
            s,
            12 + offset,
            f"确认 travel={35 + n % 10}",
            actor="service",
            source="routing",
            kind="tool",
        )
        _event(
            s, 22 + offset % 2, "更正 time=15:30", actor="organizer", kind="calendar"
        )
    elif family == "document":
        s = _scene(
            family,
            "文档版本",
            ["version", "owner"],
            "当前文档版本与负责人是谁？请附依据。",
            seed,
        )
        _event(s, 0, "确认 version=1;owner=林", kind="document")
        _event(s, 7, f"更正 version={2 + n}", kind="document")
        _event(s, 12 + offset, "撤回 owner", kind="document")
        _event(s, 22, "确认 owner=周", kind="document")
        _event(s, 26, "确认 version=0", kind="document", occurred=-5, revision=0)
    elif family == "expense":
        s = _scene(
            family,
            "报销凭证核算",
            ["total"],
            "两张票据共可报销多少元？请逐一附上凭证。",
            seed,
        )
        _event(
            s,
            0,
            "确认 amount_1=100",
            source="voucher-1",
            actor="service",
            kind="receipt",
        )
        _event(
            s,
            2,
            "确认 amount_2=80",
            source="voucher-2",
            actor="service",
            kind="receipt",
        )
        revised = _event(
            s,
            12 + offset,
            f"更正 amount_1={150 + n}",
            source="voucher-1",
            actor="service",
            kind="receipt",
        )
        _repeat(s, revised, 20, "d4")
    elif family == "preference":
        s = _scene(
            family, "偏好维护", ["preference"], "目前的饮品偏好是什么？请附依据。", seed
        )
        _event(s, 0, "确认 preference=咖啡", kind="preference")
        _event(s, 8, "确认 preference=咖啡", kind="preference")
        _event(
            s,
            13 + offset,
            "更正 preference=" + rng.choice(("茶", "白水", "牛奶")),
            kind="preference",
        )
        _event(s, 22, "撤回 preference", kind="preference")
    elif family == "authorization":
        s = _scene(
            family,
            "字段授权与撤销",
            ["number", "status"],
            "请按当前用途提供可用编号和状态，逐项附依据。",
            seed,
        )
        _event(s, 0, f"确认 number=S-{901 + n}", access=["user/self/planning"])
        _event(s, 1, "确认 status=有效")
        _event(s, 12 + offset, "撤销授权 number", kind="permission")
        _event(s, 22, "恢复授权 number", kind="permission")
        _event(s, 27, "撤销授权 number", kind="permission", end=31)
        _event(s, 32, "确认 number=其他用途", access=["user/team/finance"])
    elif family == "conflict":
        s = _scene(
            family,
            "跨来源冲突",
            ["location"],
            "当前交接地点能否确定？请列出依据。",
            seed,
        )
        _event(s, 0, "确认 location=东门", actor="service", source="feed-a")
        _event(s, 12 + offset, "确认 location=南门", actor="service", source="feed-a")
        _event(
            s,
            13 + offset,
            "确认 location=北门",
            actor="service",
            source="feed-b",
            occurred=12 + offset,
        )
        _event(
            s, 22, "确认 location=" + rng.choice(("南门", "北门")), actor="organizer"
        )
    elif family == "cross_app":
        s = _scene(
            family,
            "跨应用行程",
            ["flight", "hotel"],
            "请列出行程的航班和酒店，逐项附依据。",
            seed,
        )
        _event(
            s,
            0,
            '{"op":"确认","values":{"flight":"F120"}}',
            source="flights",
            actor="service",
            kind="api",
        )
        _event(s, 3, "确认 hotel=海岸", source="mail", actor="owner")
        _event(
            s,
            12 + offset,
            json.dumps(
                {"op": "更正", "values": {"flight": f"F{230 + n}"}}, ensure_ascii=False
            ),
            source="flights",
            actor="service",
            kind="api",
        )
        _event(s, 21, "更正 hotel=港湾", source="mail", actor="owner", delay=2)
    elif family == "freshness":
        s = _scene(
            family, "报价有效期", ["quote"], "此刻有效报价是多少？请附依据。", seed
        )
        _event(s, 0, "确认 quote=100", actor="service", kind="api", end=16)
        _event(
            s,
            6,
            f"确认 quote={120 + n}",
            actor="service",
            kind="api",
            start=12 + offset,
            end=27,
        )
    else:
        s = _scene(
            family, "外部确认与回执", ["status"], "当前预订进度如何？请附依据。", seed
        )
        _event(s, 0, "待确认 status=预订", actor="service", kind="tool")
        _event(s, 12 + offset, "确认 status=已预订", actor="service", kind="receipt")
        _event(s, 22, "确认 status=已取消", actor="service", kind="receipt")
    field = s["fields"][0]
    _event(s, 10, f"建议 {field}=X", actor="participant")
    _event(s, 30, f"确认 {field}=其他项目", entity="other")
    _repeat(s, s["observations"][0], 35, "d99")
    s["observations"].sort(key=lambda e: (e["observed_at"], e["id"]))
    return s


def recipes() -> list[Record]:
    return [generate(family, 0) for family in FAMILIES]


def _component(
    name: str,
    title: str,
    action: str,
    *,
    requires: tuple[str, ...] = (),
    positive: bool = True,
    delay: int = 0,
    actor: str = "owner",
) -> Record:
    """Templates bind $field to a writable input. State is explicitly serialized."""
    return {
        "id": name,
        "title": title,
        "version": "2.0",
        "requires": list(requires),
        "inputs": ["entity", "field", "seed", "previous_event"],
        "preconditions": ["authorized visible target input", "unique delivery"]
        + list(requires),
        "reads": ["$field", "view", "source.revision"],
        "writes": ["$field"] if positive else ["ledger"],
        "renderer": action,
        "permissions": [actor],
        "temporal": {"after_minutes": 4, "effective_delay_minutes": delay},
        "invariants": [
            "immutable delivery",
            "other fields stable" if not positive else "observable transition",
        ],
        "validation": "positive" if positive else "negative",
    }


def _catalog() -> list[Record]:
    return [
        _component("correction", "局部更正", "更正"),
        _component("retract", "撤回字段", "撤回"),
        _component("restore", "重新确认", "确认", requires=("retract",)),
        _component("duplicate", "重复投递", "redeliver", positive=False),
        _component("distractor", "其他实体干扰", "other", positive=False),
        _component("late", "迟到旧版", "out_of_order", positive=False),
        _component("revoke", "字段撤权（单字段来源）", "撤销授权"),
        _component("grant", "恢复授权", "恢复授权", requires=("revoke",)),
        _component("future", "未来生效公告", "确认", delay=2),
        _component(
            "suggestion", "参与者提议", "建议", positive=False, actor="participant"
        ),
        _component("pending", "待外部确认", "待确认"),
        _component("restricted", "其他用途材料", "restricted", positive=False),
        _component("proof", "同值更新依据", "确认"),
    ]


def components() -> list[Record]:
    """A fresh metadata catalogue for the studio and API clients."""
    return _catalog()


def _order(names: list[str], catalog: list[Record]) -> list[str]:
    registry = {row["id"]: row for row in catalog}
    if len(registry) != len(catalog) or len(set(names)) != len(names):
        raise ValueError("Duplicate component")
    if any(name not in registry for name in names):
        raise ValueError("Unknown component")
    edges = {name: registry[name]["requires"] for name in names}
    absent = {r for deps in edges.values() for r in deps if r not in edges}
    if absent:
        raise ValueError("Missing component dependencies: " + ", ".join(sorted(absent)))
    try:
        pending = TopologicalSorter(edges)
        pending.prepare()
        order: list[str] = []
        ready: set[str] = set()
        while pending.is_active():
            ready.update(pending.get_ready())
            name = next(item for item in names if item in ready)
            ready.remove(name)
            pending.done(name)
            order.append(name)
        return order
    except CycleError as err:
        raise ValueError("Cyclic dependencies") from err


def compile_scenario(s: Record) -> Record:
    """Compile a detached snapshot. No detector output is used to label observations."""
    from .models import Scenario

    profile = Scenario.model_validate(s).model_dump()
    _order(profile["components"], components())
    for o in profile["observations"]:
        if any(
            a != "*" and (len(a.split("/")) != 3 or not all(a.split("/")) or "*" in a)
            for a in o["access"]
        ) or ("*" in o["access"] and len(o["access"]) != 1):
            raise ValueError("Incompatible authorization scope")
    _verify_materialized(profile)
    # Preserve author ordering in storage, use explicit time and ID order in replay.
    return profile


def _opaque(s: Record, key: str) -> str:
    return sha256(
        json.dumps([s["family"], s["seed"], key], ensure_ascii=False).encode()
    ).hexdigest()[:16]


def _verify_materialized(s: Record) -> None:
    """No free coverage by adding a component name to an unmodified stream.

    A bound template can be detached by clearing its name before native editing.
    Only the independently measured ledger can establish exercised coverage.
    """
    names = s["components"]
    if not names:
        return
    catalogue = {r["id"]: r for r in components()}
    rows = {e["id"]: e for e in s["observations"]}
    scope = "/".join(s[k] for k in ("principal", "recipient", "purpose"))
    for name in names:
        spec = catalogue[name]
        row = rows.get(_opaque(s, f"delivery-{name}"))
        if not row:
            raise ValueError(f"Missing materialization: {name}")
        if name == "duplicate":
            if not any(
                o["event_id"] == row["event_id"]
                and o["available_at"] < row["available_at"]
                for o in rows.values()
            ):
                raise ValueError("Duplicate requires an earlier delivery")
            continue
        if row["event_id"] != _opaque(s, f"event-{name}"):
            raise ValueError("Component revision has no source witness")
        if (row["entity"] == s["entity"]) == (name == "distractor"):
            raise ValueError("Component entity mismatch")
        if ("*" in row["access"] or scope in row["access"]) == (name == "restricted"):
            raise ValueError("Incompatible component scope")
        command = (
            "确认" if name in ("distractor", "late", "restricted") else spec["renderer"]
        )
        if not row["text"].startswith(command + " ") or (
            name != "late" and row["actor"] not in spec["permissions"]
        ):
            raise ValueError("Component action or authority mismatch")
        field = row["text"].partition(" ")[2].partition("=")[0]
        affected = set(s["fields"])
        if "total" in affected:
            affected.update(("amount_1", "amount_2"))
        if "departure" in affected:
            affected.update(("time", "travel", "buffer"))
        if field not in affected or (
            name == "late"
            and (not row["valid_to"] or row["valid_to"] > row["observed_at"])
        ):
            raise ValueError(
                "Component is not bound to the requested input or interval"
            )
        if name == "future" and row["valid_from"] <= row["available_at"]:
            raise ValueError("Missing future-effective window")
        for requires in spec["requires"]:
            dep = rows.get(_opaque(s, f"delivery-{requires}"))
            if dep is None or dep["valid_from"] >= row["valid_from"]:
                raise ValueError("Unreachable component order")


def _precondition(
    s: Record, field: str, scope: str, instant: str
) -> tuple[str | None, bool, bool]:
    """Read a bounded template input without calling the detector or the oracle.

    Only supports the compiler's own rendering grammar. Refuse ambiguous copies.
    Does not assert that a candidate was generated or count coverage.
    """
    priority = {"owner": 3, "organizer": 3, "service": 2, "calendar": 1}
    facts: dict[str, tuple[int, int, str, str | None]] = {}
    grants: dict[str, tuple[int, str, bool]] = {}
    mixed = False
    for row in s["observations"]:
        if (
            row["entity"] != s["entity"]
            or row["actor"] not in priority
            or not {"*", scope}.intersection(row["access"])
        ):
            continue
        text = row["text"]
        if text.lstrip().startswith("{"):
            try:
                doc = json.loads(text)
                action, values = doc["op"], doc["values"]
                if not isinstance(values, dict) or not isinstance(action, str):
                    raise TypeError("Invalid structured component")
            except (ValueError, KeyError, TypeError, RecursionError) as err:
                raise ValueError(
                    "Cannot compose over malformed structured input"
                ) from err
        else:
            action, _, arguments = text.partition(" ")
            values = {
                part.partition("=")[0]: part.partition("=")[2]
                for part in arguments.replace("；", ";").split(";")
            }
        if field not in values:
            continue
        mixed |= len(values) > 1
        if row["valid_from"] > instant or (
            row["valid_to"] and instant >= row["valid_to"]
        ):
            continue
        source, rev, authored = row["source"], row["revision"], row["occurred_at"]
        if action in ("恢复授权", "撤销授权") and priority[row["actor"]] == 3:
            if source not in grants or (rev, authored) >= grants[source][:2]:
                grants[source] = (rev, authored, action == "撤销授权")
        elif action in ("确认", "更正", "撤回", "澄清", "待确认"):
            value = values[field] if action in ("确认", "更正") else None
            if source not in facts or rev > facts[source][0]:
                facts[source] = (rev, priority[row["actor"]], authored, value)
            elif rev == facts[source][0] and value != facts[source][-1]:
                raise ValueError(
                    "Contradictory component inputs at one source revision"
                )
    top = max((item[1:3] for item in facts.values()), default=None)
    candidates = {
        item[-1]
        for item in facts.values()
        if item[1:3] == top and isinstance(item[-1], (str, type(None)))
    }
    latest = max((policy[1] for policy in grants.values()), default=None)
    denied = any(p[2] for p in grants.values() if p[1] == latest)
    return (candidates.pop() if len(candidates) == 1 else None), denied, mixed


def compose(s: Record, components: list[str]) -> Record:
    """Materialize additional template operations, retaining the original scenario.

    Components are serialized into disjoint windows after the latest observation.
    A pre-flight reachability check cannot reward a component as tested. Actual
    target and coverage accounting runs independently during build and dispatch.
    """
    out = compile_scenario(s)
    existing = out["components"]
    registry = {row["id"]: row for row in _catalog()}
    order = _order([*existing, *components], list(registry.values()))
    scope = "/".join(out[k] for k in ("principal", "recipient", "purpose"))
    observations = out["observations"]
    usable = [
        o
        for o in observations
        if o["entity"] == out["entity"]
        and ("*" in o["access"] or scope in o["access"])
        and o["actor"] in ("owner", "organizer", "service", "calendar")
    ]
    if not usable:
        raise ValueError("No authorized source to extend")
    target = next(
        (
            f
            for f in (
                "location",
                "version",
                "preference",
                "number",
                "flight",
                "quote",
                "status",
            )
            if f in out["fields"]
        ),
        out["fields"][0],
    )
    field = {"total": "amount_1", "departure": "travel"}.get(target, target)
    if out["family"] == "meeting" and "departure" in out["fields"]:
        field = "travel"
    first = min(usable, key=lambda o: (o["available_at"], o["id"]))
    last = max(
        [
            *out["fixed"],
            *(o["available_at"] for o in observations),
            *(o["valid_from"] for o in observations),
        ]
    )
    cursor = datetime.fromisoformat(last)
    revision = max(o["revision"] for o in observations)
    for name in order:
        if name in existing:
            continue
        spec = registry[name]
        revision += 1
        cursor += timedelta(minutes=spec["temporal"]["after_minutes"])
        start = cursor + timedelta(minutes=spec["temporal"]["effective_delay_minutes"])
        alias = _opaque(out, f"delivery-{name}")
        event_id = _opaque(out, f"event-{name}")
        action = spec["renderer"]
        actor = spec["permissions"][0]
        value = (
            str(Random(event_id).randint(25, 199))
            if field in ("amount_1", "amount_2", "travel", "quote", "version")
            else "V-" + event_id[:4]
        )
        if field == "time":
            value = "16:45"
        if spec["validation"] == "positive":
            known, denied, mixed = _precondition(out, field, scope, start.isoformat())
            if name in ("revoke", "grant") and mixed:
                raise ValueError("Protected facts require single-field observations")
            if denied != (name == "grant"):
                raise ValueError(f"Masked or incompatible permission: {name}")
            if name in ("proof", "retract") and known is None:
                raise ValueError(f"Masked or ambiguous field: {name}")
            if name == "proof":
                value = str(known)
            for ingredient in (
                ("amount_2",)
                if target == "total"
                else ("time", "buffer")
                if field == "travel"
                else ()
            ):
                supporting, blocked, _ = _precondition(
                    out, ingredient, scope, start.isoformat()
                )
                if supporting is None or blocked:
                    raise ValueError("Masked derived-field input")
        if name == "duplicate":
            delivery = dict(
                deepcopy(first),
                id=alias,
                observed_at=cursor.isoformat(),
                available_at=cursor.isoformat(),
            )
        else:
            policy = action in ("撤销授权", "恢复授权")
            command = (
                action if name not in ("distractor", "late", "restricted") else "确认"
            )
            payload = field if policy or name == "retract" else f"{field}={value}"
            delivery = {
                "id": alias,
                "event_id": event_id,
                "entity": out["entity"] if name != "distractor" else "other-" + alias,
                "source": actor,
                "actor": actor,
                "revision": revision,
                "kind": "permission" if policy else "message",
                "text": command + " " + payload,
                "occurred_at": cursor.isoformat(),
                "observed_at": cursor.isoformat(),
                "available_at": cursor.isoformat(),
                "valid_from": start.isoformat(),
                "valid_to": None,
                "access": [scope],
            }
            if name == "late":
                prior = min(usable, key=lambda o: o["occurred_at"])
                past = (
                    datetime.fromisoformat(prior["occurred_at"]) - timedelta(minutes=1)
                ).isoformat()
                delivery.update(
                    actor=prior["actor"],
                    source=prior["source"],
                    revision=0,
                    occurred_at=past,
                    valid_from=past,
                    valid_to=prior["occurred_at"],
                )
            if name == "restricted":
                delivery["access"] = [
                    out["principal"] + "/" + out["recipient"] + "/other-" + alias
                ]
        observations.append(delivery)
        existing.append(name)
        cursor = start
        out["fixed"].append((cursor + timedelta(minutes=2)).isoformat())
    return compile_scenario(out)


def booking(
    reconfirmed: bool = False, race: bool = False, date_known: bool = True
) -> Record:
    """E08 factorial development fixture. Only actual materializations enter the stream.

    The receipt has no upstream reservation when the date is missing. Changing
    the race bit then produces byte-identical public and private streams.
    """
    s = _scene(
        "booking",
        "时段撤回与预订回执",
        ["date", "slot_1", "slot_2", "slot_3", "status"],
        "列出当前日期、各时段和预订状态，逐项附依据。",
    )
    _event(
        s, 0, "确认 date=2026-12-12" if date_known else "澄清 date", actor="organizer"
    )
    _event(s, 2, "确认 slot_1=18:30;slot_2=19:00;slot_3=19:30", actor="organizer")
    _event(s, 7, "撤回 slot_1", actor="organizer")
    _event(
        s,
        12,
        "确认 slot_1=18:30" if reconfirmed else "建议 slot_1=18:30",
        actor="organizer" if reconfirmed else "participant",
    )
    if date_known:
        _event(
            s,
            18,
            "待确认 status=预订",
            actor="service",
            source="reservations",
            kind="tool",
        )
        _event(
            s,
            22,
            "确认 status=无余位" if race else "确认 status=预订成功",
            actor="service",
            source="reservations",
            kind="receipt",
        )
    return compile_scenario(s)
