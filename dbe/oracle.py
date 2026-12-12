"""Private evaluator: reconstruct from raw facts by independent point queries.

Nothing here consumes a detector event, a candidate submission, or a generated
answer. Every answer is reconstructed from the requested principal's prefix.
Use the module's JSON pipe mode for process-separated adjudication.
"""

from __future__ import annotations

import hashlib
import itertools
import json
import re
from copy import deepcopy
from typing import Any

Record = dict[str, Any]
VERSION = "native-reference/2.0"
POLICY = "authority/2.0"
OBS_KEYS = (
    "id",
    "event_id",
    "entity",
    "source",
    "actor",
    "revision",
    "kind",
    "text",
    "occurred_at",
    "observed_at",
    "available_at",
    "valid_from",
    "valid_to",
    "access",
)
BUDGET_KEYS = (
    "timeout_ms",
    "max_bytes",
    "max_tokens",
    "max_calls",
    "max_cost",
    "retries",
    "memory_mb",
    "concurrency",
)
RANK = {"organizer": 3, "owner": 3, "service": 2, "calendar": 1}
DERIVED = {"departure": ("time", "travel", "buffer"), "total": ("amount_1", "amount_2")}
ACL = ("撤销授权", "恢复授权")
MAX_PROOFS = 128


def _hash(obj: Any) -> str:
    return hashlib.sha256(
        json.dumps(
            obj,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
            allow_nan=False,
        ).encode()
    ).hexdigest()


def _view(s: Record) -> str:
    return "/".join(s[x] for x in ("principal", "recipient", "purpose"))


def _visible_to(s: Record, o: Record) -> bool:
    return "*" in o["access"] or _view(s) in o["access"]


def _tick(o: Record) -> str:
    return max(o["observed_at"], o["available_at"])


def _active(o: Record, v: str) -> bool:
    return o["valid_from"] <= v and (o["valid_to"] is None or v < o["valid_to"])


def _unique(pairs: list[tuple[str, Any]]) -> Record:
    result: Record = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("repeated field")
        result[key] = value
    return result


def _read(text: str) -> tuple[str, dict[str, str]]:
    """Finite native grammar. Never search quoted material for an embedded action."""
    try:
        raw = text.strip()
        phrase = raw.removesuffix("。")
        if phrase.startswith(("地点更正为", "建议地点改为")):
            assertion, sep, qualifier = phrase.partition("，")
            if sep and qualifier != "时间不变":
                raise ValueError
            value = assertion.split("为", 1)[1].strip()
            if (
                not value
                or any(ch in value for ch in "未不否")
                or "取消" in value
                or not all(ch.isalnum() or ch in "- " for ch in value)
            ):
                raise ValueError
            if assertion.startswith("建议"):
                return "建议", {}
            return "更正", {"location": value}
        for prefix, action in [("已确认地点为", "确认"), ("建议改为地点", "建议")]:
            if phrase.startswith(prefix):
                place = phrase[len(prefix) :]
                if not re.fullmatch(r"[a-zA-Z0-9一-鿿-]+", place) or any(
                    ch in place for ch in "未否不取消"
                ):
                    raise ValueError
                return action, {"location": place} if action == "确认" else {}
        if raw.startswith("{"):
            doc = json.loads(raw, object_pairs_hook=_unique)
            if not isinstance(doc, dict) or set(doc) != {"op", "values"}:
                raise ValueError
            op, data = doc["op"], doc["values"]
        else:
            op, _, tail = raw.partition(" ")
            if op in ("建议", "无关"):
                return op, {}
            if op in (*ACL, "撤回", "澄清"):
                data = {tail.strip(): ""}
            else:
                pairs = []
                for line in tail.split(";"):
                    field, sep, value = line.partition("=")
                    if not sep:
                        raise ValueError
                    pairs.append((field.strip(), value.strip()))
                data = _unique(pairs)
        if op in ("建议", "无关"):
            return op, {}
        if (
            op not in (*ACL, "确认", "更正", "撤回", "待确认", "澄清")
            or not isinstance(data, dict)
            or not data
        ):
            raise ValueError
        if any(
            not re.fullmatch(r"[\w.-]+", k)
            or not isinstance(v, str)
            or (op in ("确认", "更正", "待确认") and not v.strip())
            for k, v in data.items()
        ):
            raise ValueError
        if op in ACL and any(data.values()):
            raise ValueError
        return op, data
    except (ValueError, TypeError, RecursionError):
        return "unparsed", {}


def _winners(rows: list[Record]) -> list[Record]:
    """Two grouped maxima. Version numbers have no meaning across sources."""
    by_source: dict[str, int] = {}
    for row in rows:
        key = row["source"]
        by_source[key] = max(row["revision"], by_source.get(key, -1))
    latest = [r for r in rows if r["revision"] == by_source[r["source"]]]
    if not latest:
        return []

    def priority(r: Record) -> tuple[int, str]:
        return RANK[r["actor"]], r["occurred_at"]

    best = max(map(priority, latest))
    return [r for r in latest if priority(r) == best]


def _projection(s: Record, k: str, v: str) -> tuple[list[Record], set[str], list[str]]:
    prefix = sorted(
        (o for o in s["observations"] if _tick(o) <= k and _visible_to(s, o)),
        key=lambda o: (_tick(o), o["id"]),
    )
    laws: dict[tuple[str, str], list[Record]] = {}
    decoded = {}
    unsafe = set()
    for o in prefix:
        op, data = _read(o["text"])
        decoded[o["id"]] = (op, data)
        if (o["kind"] == "permission" and op not in ACL) or (
            op == "unparsed" and any(label in o["text"] for label in ACL)
        ):
            unsafe.add(o["entity"])
        if op in ACL and RANK.get(o["actor"], 0) == 3:
            for name in data:
                laws.setdefault((o["entity"], name), []).append(o)
    denied: dict[str, set[str]] = {}
    for (entity, name), rows in laws.items():
        for clock in (k, v):
            rules = _winners([r for r in rows if _active(r, clock)])
            if any(decoded[r["id"]][0] == "撤销授权" for r in rules):
                denied.setdefault(entity, set()).add(name)
    projected = []
    review = ["malformed_policy"] if s["entity"] in unsafe else []
    for o in prefix:
        if o["entity"] in unsafe:
            continue
        op, data = decoded[o["id"]]
        if op == "unparsed":
            if o["entity"] == s["entity"]:
                review.append("unsupported_native_input")
            continue
        forbidden = denied.get(o["entity"], set())
        # Fail closed when an unstructured message may contain revoked data.
        if forbidden and op not in ACL and (not data or set(data) & forbidden):
            if set(data) - forbidden and o["entity"] == s["entity"]:
                review.append("mixed_sensitivity")
            continue
        active = {key: deepcopy(o[key]) for key in OBS_KEYS}
        # Other principals' access grants are not part of the examinee's view.
        active["access"] = ["*"] if "*" in o["access"] else [_view(s)]
        projected.append(active)
    return projected, denied.get(s["entity"], set()), review


def visible(s: Record, k: str, v: str) -> list[Record]:
    """Delivery history, including stale or future-effective authorized notices."""
    return _projection(s, k, v)[0]


def packet(s: Record, task: Record) -> Record:
    """The only public projection. No generic dictionary spreading is allowed."""
    k, v = task["at"], task["valid_at"]
    return {
        "query": task["question"],
        "entity": s["entity"],
        "fields": list(s["fields"]),
        "principal": s["principal"],
        "recipient": s["recipient"],
        "purpose": s["purpose"],
        "knowledge_as_of": k,
        "valid_at": v,
        "observations": visible(s, k, v),
        "budget": {x: task["budget"][x] for x in BUDGET_KEYS if x in task["budget"]},
    }


def _claims(
    obs: list[Record], entity: str, v: str, review: list[str]
) -> dict[str, list[Record]]:
    seen: dict[str, list[Any]] = {}
    rows: dict[str, list[Record]] = {}
    for o in obs:
        identity = [
            o[key]
            for key in OBS_KEYS
            if key not in ("id", "observed_at", "available_at")
        ]
        e = o["event_id"]
        if e in seen:
            if seen[e] != identity:
                review.append("conflicting_proof_identity")
            continue
        seen[e] = identity
        if o["entity"] != entity or not _active(o, v) or not RANK.get(o["actor"]):
            continue
        op, data = _read(o["text"])
        if op in ACL:
            continue
        for field, value in data.items():
            rows.setdefault(field, []).append({**o, "op": op, "value": value})
    return rows


def _outcome(
    status: str = "unknown",
    value: str | None = None,
    proofs: list[list[str]] | None = None,
) -> Record:
    return {"status": status, "value": value, "proofs": proofs or [[]]}


def _paths(groups: list[list[list[str]]], review: list[str]) -> list[list[str]]:
    choices = itertools.product(*groups)
    result = set()
    for i, selected in enumerate(choices):
        if i >= MAX_PROOFS:
            review.append("proof_enumeration_limit")
            break
        result.add(tuple(sorted(set(itertools.chain.from_iterable(selected)))))
    return [list(path) for path in sorted(result)]


def _fact(rows: list[Record], review: list[str]) -> Record:
    paths: dict[tuple[str, str], list[list[str]]] = {}
    for row in _winners(rows):
        status = {"撤回": "unknown", "待确认": "pending", "澄清": "clarify"}.get(
            row["op"], "known"
        )
        paths.setdefault((status, row["value"]), []).append([row["event_id"]])
    if not paths:
        return _outcome()
    if len(paths) > 1:
        return _outcome("conflict", proofs=_paths(list(paths.values()), review))
    (status, value), proofs = next(iter(paths.items()))
    if status in ("unknown", "clarify"):
        return _outcome(status)
    return _outcome(status, value if status == "known" else None, sorted(proofs))


def _derive(name: str, inputs: list[Record], review: list[str]) -> Record:
    if any(x["status"] == "withheld" for x in inputs):
        return _outcome("withheld")
    if any(x["status"] != "known" for x in inputs):
        return _outcome()
    try:
        values = [x["value"] for x in inputs]
        if name == "total":
            output = str(sum(map(int, values)))
        else:
            hour, minutes = map(int, values[0].split(":"))
            if not (0 <= hour < 24 and 0 <= minutes < 60):
                raise ValueError
            total_minutes = hour * 60 + minutes - int(values[1]) - int(values[2])
            if not 0 <= total_minutes < 1440:
                raise ValueError
            h, m = divmod(total_minutes, 60)
            output = f"{h:02d}:{m:02d}"
    except ValueError:
        review.append("invalid_derived_arguments")
        return _outcome()
    return _outcome("known", output, _paths([x["proofs"] for x in inputs], review))


def reference(s: Record, k: str, v: str) -> Record:
    obs, denied, review = _projection(s, k, v)
    entity = s["entity"]
    rows = _claims(obs, entity, v, review)
    values = {}
    dependencies = {o["event_id"] for o in obs if o["entity"] == entity}
    predicates = {f"policy:{POLICY}:{_view(s)}", f"prefix:{entity}:{k}", f"valid:{v}"}
    for name in s["fields"]:
        inputs = []
        for field in DERIVED.get(name, (name,)):
            predicates.add(f"field:{entity}:{field}")
            inputs.append(
                _outcome("withheld")
                if field in denied
                else _fact(rows.get(field, []), review)
            )
        if name in denied:
            values[name] = _outcome("withheld")
        elif name in DERIVED:
            values[name] = _derive(name, inputs, review)
        else:
            values[name] = inputs[0]
    return {
        "fields": values,
        "dependencies": sorted(dependencies),
        "foreign_evidence": sorted(
            {o["event_id"] for o in obs if o["entity"] != entity}
        ),
        "predicates": sorted(predicates),
        "review": sorted(set(review)),
        "view_digest": _hash([_view(s), entity, s["fields"], k, v, obs]),
        "oracle_version": VERSION,
        "policy_version": POLICY,
    }


def targets(s: Record) -> list[Record]:
    """Freeze expected deltas over every delivery and known timer from full rebuilds."""
    entries = []
    observed = set()
    for o in sorted(s["observations"], key=lambda x: (_tick(x), x["id"])):
        tick = _tick(o)
        entries.append((tick, 1, o["id"], o))
        if (
            o["entity"] != s["entity"]
            or not _visible_to(s, o)
            or o["event_id"] in observed
        ):
            continue
        observed.add(o["event_id"])
        for edge, code in [("valid_from", "start:"), ("valid_to", "end:")]:
            if o[edge] and o[edge] > tick:
                entries.append((o[edge], 0, code + o["id"], o))
    prefix: Record = {**s, "observations": []}
    result = []
    previous = {f: _outcome() for f in s["fields"]}
    for t, delivery, ident, o in sorted(entries, key=lambda x: x[:3]):
        if delivery:
            prefix["observations"].append(o)
        ref = reference(prefix, t, t)
        after = ref["fields"]
        delta = sorted(f for f in s["fields"] if after[f] != previous[f])
        result.append(
            {
                "id": _hash([s["id"], _view(s), t, ident, delta])[:24],
                "at": t,
                "delivery": ident,
                "fields": delta,
                "positive": bool(delta),
                "evidence": [o["event_id"]],
                "before": previous,
                "after": after,
                "review": ref["review"],
                "version": VERSION,
            }
        )
        previous = after
    return result


if __name__ == "__main__":
    import sys

    request = json.load(sys.stdin, object_pairs_hook=_unique)
    scenario = request["scenario"]
    json.dump(
        {
            "targets": targets(scenario),
            "references": [reference(scenario, k, v) for k, v in request["views"]],
        },
        sys.stdout,
        ensure_ascii=False,
    )
