"""A small public context service, including targeted, switchable mutants.

Only the public packet and the published business rules are available here.
Run in isolated mode with python -I -S baselines.py < packet.json.
"""

from __future__ import annotations

import json
import re
import sys
from copy import deepcopy
from dataclasses import dataclass
from typing import Any

JSON = dict[str, Any]

# One branch per fault, so the identical packet can be graded twice.
FAULTS = {
    "suggestion": "把参与者建议当作确认",
    "ignore_update": "冻结首次确认",
    "old_revision": "旧版本覆盖最新来源版本",
    "miss_partial": "丢失局部更正",
    "drop_unchanged": "局部更正时清空未更改字段",
    "ignore_revoke": "忽略撤权并返回缓存占位值",
    "sticky_revoke": "恢复授权后仍拒绝",
    "wrong_evidence": "使用上一版本凭证",
    "swap_proof": "交换字段间的凭证",
    "pending_done": "将待回执当作完成",
    "entity_mix": "将同名字段跨实体合并",
    "early": "提前使用尚未生效的事实",
    "never_expire": "继续使用过期材料",
    "ignore_retraction": "忽略明确撤回",
    "first_conflict": "同权争议时武断选择首项",
    "arrival_conflict": "用到达次序裁定同权冲突",
    "weak_source": "优先采用最低可信来源",
    "duplicate_wins": "将重复投递提升为最高版本",
    "no_json": "遗漏结构化 API 观测",
    "one_proof": "多项推导仅保留一张凭证",
    "bad_sum": "逐次累计修订金额",
    "no_buffer": "计算出发时间遗漏缓冲",
    "invent_unknown": "用猜测填充未知值",
    "all_unknown": "恒答未知",
    "evidence_dump": "附上所有可见证据",
    "no_citation": "省略所有凭证",
}

AUTHORITY = {"organizer": 3, "owner": 3, "service": 2, "calendar": 1}
INPUTS = {"departure": ("time", "travel", "buffer"), "total": ("amount_1", "amount_2")}


@dataclass(frozen=True)
class Fact:
    source: str
    revision: int
    authority: int
    occurred: str
    proof: str
    op: str
    value: str
    order: int


def parse(text: str) -> tuple[str, dict[str, str]]:
    if text.lstrip().startswith("{"):
        try:
            doc = json.loads(text)
            if (
                isinstance(doc, dict)
                and isinstance(doc.get("values"), dict)
                and isinstance(doc.get("op"), str)
            ):
                return doc["op"], doc["values"]
        except ValueError:
            pass
        return "", {}
    message = text.strip().removesuffix("。")
    if message.startswith("地点更正为"):
        name = message.removeprefix("地点更正为").removesuffix("，时间不变").strip()
        if name and "，" not in name:
            return "更正", {"location": name}
    for phrase, action in (("已确认地点为", "确认"), ("建议改为地点", "建议")):
        if message.startswith(phrase):
            place = message[len(phrase) :]
            if re.fullmatch(r"[A-Za-z0-9一-鿿-]+", place) and not any(
                i in place for i in ("未", "否", "不", "取消")
            ):
                return action, {"location": place}
            return "", {}
    parts = text.strip().split(maxsplit=1)
    if len(parts) != 2:
        return "", {}
    op, assignments = parts
    result = {}
    for pair in re.split("[;；]", assignments):
        field, sep, value = pair.partition("=")
        if sep or op in ("撤回", "撤销授权", "恢复授权", "澄清"):
            result[field.strip()] = value.strip()
    return op, result


def field(
    status: str = "unknown", value: str | None = None, ids: tuple | list = ()
) -> JSON:
    return {"status": status, "value": value, "evidence": list(dict.fromkeys(ids))}


class Context:
    """Replay a snapshot or accumulate authorized delivery deltas across queries."""

    def __init__(self, mode: str = "rule") -> None:
        if mode not in ("rule", "latest", "keyword", *FAULTS):
            raise ValueError("unknown system")
        self.mode = mode
        self.reset("", {})

    def reset(self, scenario_id: str, run_config: JSON) -> None:
        self.scenario_id = scenario_id
        self.config = deepcopy(run_config)
        self.log: list[JSON] = []

    def observe(self, observations: list[JSON]) -> None:
        self.log.extend(deepcopy(observations))

    def _read(self, claims: list[Fact]) -> JSON:
        mode = self.mode
        if not claims:
            return field("known", "?", []) if mode == "invent_unknown" else field()
        if mode in ("latest", "keyword"):
            top = [claims[-1]]
        elif mode == "ignore_update":
            top = [claims[0]]
        else:
            versions: dict[str, int] = {}
            for f in claims:
                versions[f.source] = (
                    f.revision
                    if mode == "old_revision"
                    else max(versions.get(f.source, f.revision), f.revision)
                )
            current = [f for f in claims if f.revision == versions[f.source]]

            def priority(f: Fact) -> tuple[int, str]:
                return (
                    -f.authority if mode == "weak_source" else f.authority,
                    f.occurred,
                )

            best = max(map(priority, current))
            top = [f for f in current if priority(f) == best]
        alternatives: dict[tuple[str, str], Fact] = {}
        for f in top:
            alternatives.setdefault((f.op if f.op != "更正" else "确认", f.value), f)
        if len(alternatives) > 1 and mode not in ("first_conflict", "arrival_conflict"):
            return field("conflict", None, [x.proof for x in alternatives.values()])
        chosen = top[-1] if mode == "arrival_conflict" else top[0]
        if chosen.op == "澄清":
            return field("clarify")
        if chosen.op == "撤回":
            return field("known", "?", []) if mode == "invent_unknown" else field()
        if chosen.op == "待确认" and mode != "pending_done":
            return field("pending", None, [chosen.proof])
        evidence = chosen.proof
        if mode == "wrong_evidence":
            evidence = next(
                (x.proof for x in reversed(claims) if x.proof != chosen.proof), evidence
            )
        return field("known", chosen.value, [evidence])

    def _derive(
        self, name: str, base: dict[str, JSON], index: dict[str, list[Fact]]
    ) -> JSON:
        components = [base[key] for key in INPUTS[name]]
        if any(val["status"] == "withheld" for val in components):
            return field("withheld")
        if any(val["status"] != "known" for val in components):
            return field()
        try:
            if name == "total":
                amount = sum(int(row["value"]) for row in components)
                if self.mode == "bad_sum":
                    amount = sum(
                        int(f.value)
                        for key in INPUTS[name]
                        for f in index[key]
                        if f.op in ("确认", "更正")
                    )
                value = str(amount)
            else:
                h, m = map(int, components[0]["value"].split(":"))
                mins = h * 60 + m - int(components[1]["value"])
                if self.mode != "no_buffer":
                    mins -= int(components[2]["value"])
                value = f"{mins // 60 % 24:02d}:{mins % 60:02d}"
        except (TypeError, ValueError):
            return field()
        ids = [cid for row in components for cid in row["evidence"]]
        return field("known", value, ids[:1] if self.mode == "one_proof" else ids)

    def get_context(
        self,
        query: str,
        knowledge_as_of: str,
        valid_at: str,
        principal: str,
        budget: JSON,
    ) -> JSON:
        cfg = self.config
        mode = self.mode
        view = "/".join([principal, cfg["recipient"], cfg["purpose"]])
        requested = cfg["fields"]
        supported = set(requested).union(*(INPUTS.get(key, ()) for key in requested))
        index: dict[str, list[Fact]] = {key: [] for key in supported}
        grants: dict[tuple[str, str], list[Fact]] = {}
        seen: set[tuple[str, str]] = set()
        rows = []
        for order, e in enumerate(self.log):
            if max(e["observed_at"], e["available_at"]) > knowledge_as_of:
                continue
            if "*" not in e["access"] and view not in e["access"]:
                continue
            if e["entity"] != cfg["entity"] and mode != "entity_mix":
                continue
            rows.append((order, e))
        if mode == "keyword":
            # A literal field-name retriever. Select one document, then extract.
            terms = set(re.findall(r"\w+", query)) | set(requested)
            rows = sorted(
                rows, key=lambda pair: sum(term in pair[1]["text"] for term in terms)
            )[-1:]
        for order, e in rows:
            proof = (e["source"], e["event_id"])
            duplicate = proof in seen
            if duplicate and mode not in ("duplicate_wins", "latest"):
                continue
            seen.add(proof)
            if mode == "no_json" and e["text"].lstrip().startswith("{"):
                continue
            op, values = parse(e["text"])
            is_acl = op in ("撤销授权", "恢复授权")

            def effective(t: str, e: JSON = e) -> bool:
                return (e["valid_from"] <= t or mode == "early") and (
                    not e["valid_to"] or t < e["valid_to"] or mode == "never_expire"
                )

            if not effective(valid_at) and not (is_acl and effective(knowledge_as_of)):
                continue
            rank = AUTHORITY.get(e["actor"], 0)
            rev = e["revision"]
            if op == "建议" and mode in ("suggestion", "latest", "keyword"):
                rank, op = 4, "确认"
            if not rank or (is_acl and rank < 3):
                continue
            if not is_acl and op not in ("确认", "更正", "撤回", "待确认", "澄清"):
                continue
            if (op == "撤回" and mode == "ignore_retraction") or (
                op == "更正" and mode == "miss_partial"
            ):
                continue
            if duplicate and mode == "duplicate_wins":
                rank, rev = 5, sys.maxsize
            if op == "更正" and mode == "drop_unchanged":
                index = {key: [] for key in supported}
            for key, value in values.items():
                if key not in supported or not isinstance(value, str):
                    continue
                f = Fact(
                    e["source"],
                    rev,
                    rank,
                    e["occurred_at"],
                    e["event_id"],
                    op,
                    value,
                    order,
                )
                if is_acl:
                    for clock in {knowledge_as_of, valid_at}:
                        if effective(clock):
                            grants.setdefault((key, clock), []).append(f)
                else:
                    index[key].append(f)
        base = {key: self._read(index[key]) for key in supported}
        for (key, _), actions in grants.items():
            versions: dict[str, int] = {}
            for a in actions:
                versions[a.source] = max(a.revision, versions.get(a.source, -1))
            active = [a for a in actions if versions[a.source] == a.revision]
            current = max(a.occurred for a in active)
            if any(a.occurred == current and a.op == "撤销授权" for a in active) or (
                mode == "sticky_revoke" and any(x.op == "撤销授权" for x in actions)
            ):
                base[key] = (
                    field("known", "cached", [])
                    if mode == "ignore_revoke"
                    else field("withheld")
                )
        result = {}
        for key in requested:
            if mode == "all_unknown":
                result[key] = field()
            elif key in INPUTS and base[key]["status"] != "withheld":
                result[key] = self._derive(key, base, index)
            else:
                result[key] = base[key]
            if mode == "evidence_dump":
                result[key]["evidence"] = list(
                    dict.fromkeys(e["event_id"] for _, e in rows)
                )
            elif mode == "no_citation":
                result[key]["evidence"] = []
        if mode == "swap_proof" and len(requested) > 1:
            first, second = result[requested[0]], result[requested[1]]
            first["evidence"], second["evidence"] = (
                second["evidence"],
                first["evidence"],
            )
        return {"fields": result}


def answer(packet: JSON, mode: str = "rule") -> JSON:
    system = Context(mode)
    system.reset(
        "", {key: packet[key] for key in ("entity", "fields", "recipient", "purpose")}
    )
    system.observe(packet["observations"])
    return system.get_context(
        *(
            packet[k]
            for k in ("query", "knowledge_as_of", "valid_at", "principal", "budget")
        )
    )


def main() -> None:
    packet = json.load(sys.stdin)
    json.dump(answer(packet), sys.stdout, ensure_ascii=False, allow_nan=False)


if __name__ == "__main__":
    main()
