"""Streaming raw-text / structured extraction and causal change prediction.

No reference, task, synthesis or SUT imports. Only authority policy and native
wire semantics are shared conceptually. The detector keeps its own update index.
"""

from __future__ import annotations

import heapq
import json
import re
from collections import defaultdict
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from hashlib import sha256
from typing import Any

Record = dict[str, Any]
Parser = Callable[[str], tuple[str, dict[str, str]]]
_VERSION = "incremental-2.0"
_RANK = {"calendar": 1, "service": 2, "organizer": 3, "owner": 3}
_FACT = {"确认", "更正", "待确认", "撤回", "澄清"}
_ACL = {"撤销授权", "恢复授权"}
_FIELD = re.compile(r"[A-Za-z_][\w.-]*\Z")


def _unique(pairs: list[tuple[str, Any]]) -> Record:
    output: Record = {}
    for key, value in pairs:
        if key in output:
            raise ValueError("ambiguous JSON object")
        output[key] = value
    return output


def _parse_object(text: str) -> tuple[str, dict[str, str]]:
    try:
        obj = json.loads(text, object_pairs_hook=_unique)
        op, values = obj["op"], obj["values"]
        if (
            set(obj) == {"op", "values"}
            and isinstance(op, str)
            and isinstance(values, dict)
            and values
            and all(
                _FIELD.fullmatch(k)
                and isinstance(v, str)
                and (v.strip() or op in _ACL | {"撤回", "澄清"})
                for k, v in values.items()
            )
        ):
            return op, values
    except (TypeError, KeyError, ValueError, RecursionError):
        pass
    return "", {}


def _parse_text(text: str) -> tuple[str, dict[str, str]]:
    match = re.fullmatch(
        r"(确认|更正|待确认|撤回|澄清|撤销授权|恢复授权|建议|无关)\s+([^\r\n]+)",
        text.strip(),
    )
    if not match:
        return "", {}
    op, body = match.groups()
    if op in {"无关", "建议"}:
        return op, {}
    if op in _ACL | {"撤回", "澄清"}:
        return (op, {body: ""}) if _FIELD.fullmatch(body) else ("", {})
    result: dict[str, str] = {}
    for assignment in body.replace("；", ";").split(";"):
        key, sep, value = assignment.partition("=")
        if not sep or not _FIELD.fullmatch(key) or key in result or not value.strip():
            return "", {}
        result[key] = value.strip()
    return op, result


def _semantic(text: str) -> tuple[str, dict[str, str]]:
    # A deliberately bounded semantic grammar. Quoted text and negations abstain.
    update = re.fullmatch(
        r"(地点更正为|建议地点改为) *([A-Za-z0-9一-鿿-]+(?: [A-Za-z0-9一-鿿-]+)*)(?:，时间不变)?。?",
        text.strip(),
    )
    if update and not any(w in update[2] for w in ("未", "不", "否", "取消")):
        return ("更正" if update[1] == "地点更正为" else "建议"), {
            "location": update[2]
        }
    match = re.fullmatch(r"(已确认地点为|建议改为地点)([A-Za-z0-9一-鿿-]+)。?", text)
    if not match or any(x in text for x in ("未", "否", "不", "取消")):
        return _parse_text(text)
    action, value = match.groups()
    return ("建议" if action == "建议改为地点" else "确认"), {"location": value}


def _hybrid(text: str) -> tuple[str, dict[str, str]]:
    return _parse_object(text) if text.lstrip().startswith("{") else _semantic(text)


PARSERS: dict[str, Parser] = {
    "hybrid": _hybrid,
    "structured": _parse_object,
    "semantic": _semantic,
    "rule": _parse_text,
    "raw": _parse_text,
}


@dataclass(frozen=True)
class Claim:
    source: str
    revision: int
    rank: int
    occurred: str
    event_id: str
    op: str
    value: str


@dataclass(frozen=True)
class Cell:
    status: str = "unknown"
    value: str | None = None
    evidence: tuple[str, ...] = ()
    rank: int = 0


def _resolve(claims: dict[str, Claim]) -> list[Claim]:
    # Each source supersedes its own earlier versions, never another source's.
    buckets: dict[str, list[Claim]] = defaultdict(list)
    for claim in claims.values():
        buckets[claim.source].append(claim)
    heads: list[Claim] = []
    for group in buckets.values():
        revision = max(x.revision for x in group)
        heads.extend(c for c in group if c.revision == revision)
    if not heads:
        return []
    best = max((c.rank, c.occurred) for c in heads)
    return [c for c in heads if (c.rank, c.occurred) == best]


class Tracker:
    def __init__(self, s: Record, parser: Parser):
        self.entity = s["entity"]
        self.scope = "/".join(s[k] for k in ("principal", "recipient", "purpose"))
        self.fields = s["fields"]
        self.parser = parser
        self.facts: dict[str, dict[str, Claim]] = defaultdict(dict)
        self.policies: dict[str, dict[str, Claim]] = defaultdict(dict)
        self.seen: set[str] = set()
        self.side_protected: set[str] = set()
        self.parsed: dict[str, tuple[str, dict[str, str]]] = {}

    def cell(self, field: str) -> Cell:
        if any(c.op == "撤销授权" for c in _resolve(self.policies[field])):
            return Cell("withheld")
        if field in ("total", "departure"):
            parts = [
                self.cell(p)
                for p in (
                    ("amount_1", "amount_2")
                    if field == "total"
                    else ("time", "travel", "buffer")
                )
            ]
            if any(p.status == "withheld" for p in parts):
                return Cell("withheld")
            if any(p.status != "known" for p in parts):
                return Cell()
            try:
                vals = [str(p.value) for p in parts]
                if field == "total":
                    val = str(sum(map(int, vals)))
                else:
                    departure = datetime.strptime(vals[0], "%H:%M") - timedelta(
                        minutes=sum(map(int, vals[1:]))
                    )
                    val = departure.strftime("%H:%M")
            except (ValueError, OverflowError):
                return Cell()
            return Cell(
                "known", val, tuple(sorted({e for p in parts for e in p.evidence}))
            )
        leaders = _resolve(self.facts[field])
        if not leaders:
            return Cell()
        evidence = tuple(sorted(c.event_id for c in leaders))
        states = {
            ("known" if c.op in ("确认", "更正") else c.op, c.value) for c in leaders
        }
        if len(states) > 1:
            return Cell("conflict", None, evidence)
        c = leaders[0]
        if c.op == "撤回":
            return Cell()
        if c.op == "澄清":
            return Cell("clarify")
        if c.op == "待确认":
            return Cell("pending", None, evidence, c.rank)
        return Cell("known", c.value, evidence, c.rank)

    def apply(self, e: Record, t: str, phase: str, queue: list) -> str:
        """Ingest first. Suppress controls on hidden data even while indexing for later grants."""
        if "*" not in e["access"] and self.scope not in e["access"]:
            return "restricted"
        if e["event_id"] not in self.parsed:
            self.parsed[e["event_id"]] = self.parser(e["text"])
        op, values = self.parsed[e["event_id"]]
        if e["entity"] != self.entity:
            if op in _ACL or e["kind"] == "permission":
                self.side_protected.add(e["entity"])
            if e["entity"] in self.side_protected:
                return "restricted"
            return "irrelevant" if op else "unrecognized"
        reason = self._index(e, t, phase, queue, op, values)
        if op not in _ACL:
            fields = values.keys() if values else self.policies.keys()
            for f in fields:
                if any(c.op == "撤销授权" for c in _resolve(self.policies[f])):
                    return "restricted"
        return reason

    def _index(
        self,
        e: Record,
        t: str,
        phase: str,
        queue: list,
        op: str,
        values: dict[str, str],
    ) -> str:
        if phase == "arrival":
            if e["event_id"] in self.seen:
                return "duplicate"
            self.seen.add(e["event_id"])
            if e["valid_to"] and e["valid_to"] <= t:
                return "stale"
            for bound, step in (("valid_from", "start"), ("valid_to", "end")):
                if e[bound] and e[bound] > t:
                    heapq.heappush(queue, (e[bound], 0, step + ":" + e["id"], step, e))
        if op == "建议":
            return "suggestion"
        rank = _RANK.get(e["actor"], 0)
        if not rank or op == "无关":
            return "irrelevant"
        if op not in _FACT | _ACL:
            return "unrecognized"
        if op in _ACL and rank < 3:
            return "restricted"
        if phase == "arrival" and e["valid_from"] > t:
            return "future_effective"
        for field, value in values.items():
            index = self.policies if op in _ACL else self.facts
            if phase == "end":
                index[field].pop(e["id"], None)
            else:
                index[field][e["id"]] = Claim(
                    e["source"],
                    e["revision"],
                    rank,
                    e["occurred_at"],
                    e["event_id"],
                    op,
                    value,
                )
        if phase == "end":
            return "masked_expiry"
        if any(
            key in values
            for key in ("time", "travel", "buffer", "amount_1", "amount_2")
        ) and set(self.fields) & {"departure", "total"}:
            return "partial"
        return "stale"


def _kind(
    fields: list[str], before: dict[str, Cell], after: dict[str, Cell], phase: str
) -> str:
    if phase == "end":
        return "expired"
    if phase == "start":
        return "future_effective"
    if any(after[f].status == "withheld" for f in fields):
        return "revoked"
    if any(before[f].status == "withheld" for f in fields):
        return "restored"
    if any(after[f].status == "conflict" for f in fields):
        return "conflict"
    if any(before[f].status == "conflict" for f in fields):
        return "resolved"
    if any(after[f].status == "clarify" for f in fields):
        return "requirements"
    if any(after[f].status == "pending" for f in fields):
        return "pending"
    if any(after[f].status == "unknown" for f in fields):
        return "retract"
    if all(before[f].status == "unknown" for f in fields):
        return "new"
    if all(before[f].value == after[f].value for f in fields):
        if any(before[f].rank != after[f].rank for f in fields):
            return "reliability"
        return "evidence"
    if "preference" in fields:
        return "preference"
    if set(fields) & {"requirements", "requirement", "recipient", "purpose", "brief"}:
        return "requirements"
    return "update"


_NOTES = {
    "stale": "该版本未取代当前有效依据",
    "partial": "材料已入账，所需派生字段尚无可观测变化",
    "masked_expiry": "过期材料已不再决定当前结果",
    "restricted": "当前身份或用途不获授权",
    "duplicate": "相同来源事件再次送达",
    "irrelevant": "实体无关或来源无确认权",
    "suggestion": "建议没有确认效力",
    "unrecognized": "无法可靠解析，需复核",
    "future_effective": "已收到，等待有效期开始",
}


def detect(
    s: Record, strategy: str = "hybrid", *, parser: Parser | None = None
) -> list[Record]:
    """Replay ingress and due timers. Later suffixes never enter earlier decisions."""
    if not parser and strategy not in PARSERS:
        raise ValueError(f"Unknown detection strategy {strategy}")
    tracker = Tracker(s, parser or PARSERS[strategy])
    queue = [
        (max(e["observed_at"], e["available_at"]), 1, e["id"], "arrival", e)
        for e in s["observations"]
    ]
    heapq.heapify(queue)
    rows: list[Record] = []
    state = {f: Cell() for f in tracker.fields}
    timer_notes: dict[str, str] = {}
    while queue:
        at, priority, delivery, phase, e = heapq.heappop(queue)
        if not priority and delivery not in timer_notes:
            # A half-open boundary has one state. Apply co-due starts and ends
            # before computing the transition, retaining a row per timer.
            timer_notes[delivery] = tracker.apply(e, at, phase, queue)
            for tick, prio, ident, step, record in sorted(queue):
                if tick != at or prio:
                    break
                timer_notes[ident] = tracker.apply(record, tick, step, queue)
        reason = (
            tracker.apply(e, at, phase, queue)
            if priority
            else timer_notes.pop(delivery)
        )
        next_state = {f: tracker.cell(f) for f in state}
        fields = sorted(f for f in state if state[f] != next_state[f])
        kind = _kind(fields, state, next_state, phase) if fields else reason
        evidence = list(
            dict.fromkeys(
                [e["event_id"]] + [p for f in fields for p in next_state[f].evidence]
            )
        )
        key = json.dumps(
            [
                s["id"],
                tracker.scope,
                delivery,
                at,
                fields,
                evidence,
                kind,
                [[next_state[f].status, next_state[f].value] for f in fields],
                strategy,
                _VERSION,
            ],
            ensure_ascii=False,
        )
        rows.append(
            {
                "id": sha256(key.encode()).hexdigest()[:24],
                "scenario_id": s["id"],
                "entity": e["entity"],
                "at": at,
                "delivery": delivery,
                "evidence": evidence,
                "kind": kind,
                "positive": bool(fields),
                "fields": fields,
                "before": {f: c.value for f, c in state.items()},
                "after": {f: c.value for f, c in next_state.items()},
                "before_status": {f: c.status for f, c in state.items()},
                "after_status": {f: c.status for f, c in next_state.items()},
                "observed_at": e["observed_at"],
                "valid_from": e["valid_from"],
                "valid_to": e["valid_to"],
                "confidence": 0.0 if kind == "unrecognized" else 1.0,
                "strategy": strategy,
                "version": _VERSION,
                "rationale": (
                    f"按身份、来源版本和有效期核验，{'、'.join(fields)} 的值、状态或依据变化"
                    if fields
                    else _NOTES[reason]
                ),
            }
        )
        state = next_state
    return rows
