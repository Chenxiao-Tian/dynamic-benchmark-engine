"""Strict Data & Context proof checker and fail-closed item admission."""

from __future__ import annotations

import json
import re
from copy import deepcopy
from datetime import datetime
from typing import Any

from .oracle import packet, reference, visible
from .question_alignment import alignment_issue

Record = dict[str, Any]
VERSION = "proof-set/2.0"
REQUIRED = (
    "structure",
    "temporal",
    "evidence",
    "authorization",
    "independence",
    "answerability",
    "ambiguity",
    "accept_correct",
    "reject_incorrect",
    "accept_equivalent",
    "future_isolation",
    "counterfactual",
    "deduplication",
    "resource_feasibility",
    "neutral_question",
)
STATES = {"known", "unknown", "withheld", "conflict", "pending", "clarify"}


def witness(ref: Record, alternate: bool = False) -> Record:
    """Construct a minimal legal answer. Reserved for validator probes."""
    fields = {}
    for name, outcome in ref["fields"].items():
        proofs = outcome["proofs"]
        path = proofs[-1][::-1] if alternate else list(proofs[0])
        fields[name] = {
            "status": outcome["status"],
            "value": outcome["value"],
            "evidence": path,
        }
    return {"fields": fields}


def _shape(row: Any) -> bool:
    return (
        type(row) is dict
        and set(row) == {"status", "value", "evidence"}
        and type(row["status"]) is str
        and row["status"] in STATES
        and (row["value"] is None or type(row["value"]) is str)
        and type(row["evidence"]) is list
        and all(type(x) is str for x in row["evidence"])
        and len(row["evidence"]) == len(set(row["evidence"]))
    )


def grade(ref: Record, answer: Any) -> Record:
    """Each citation must belong to the *same field* as the assertion it proves."""
    expected = ref["fields"]
    submitted = answer.get("fields") if type(answer) is dict else None
    shape = bool(expected) and type(submitted) is dict and set(answer) == {"fields"}
    actual = submitted if type(submitted) is dict else {}
    reasons = [] if shape else ["schema"]
    extra = set(actual) - set(expected)
    if extra:
        reasons.append("extra_fields")
    counts = {
        "required": 0,
        "recalled": 0,
        "unsupported": len(extra),
        "submitted": len(extra),
        "evidence_tp": 0,
        "evidence_required": 0,
        "evidence_submitted": 0,
        "violations": 0,
        "contamination": 0,
        "extra_fields": len(extra),
    }
    foreign = set(ref.get("foreign_evidence", []))
    for submitted_name, submitted_row in actual.items():
        if (
            type(submitted_row) is not dict
            or type(submitted_row.get("evidence")) is not list
        ):
            continue
        observed = submitted_row["evidence"]
        counts["evidence_submitted"] += len(observed)
        if any(type(e) is str and e in foreign for e in observed):
            counts["contamination"] += 1
            if submitted_name in expected:
                reasons.append(f"{submitted_name}:foreign_evidence")
    values = {}
    statuses = {}
    citations = {}
    fields = {}
    for name, gold in expected.items():
        row: Any = actual.get(name)
        good = _shape(row)
        evidence = set(row["evidence"]) if good else set()
        possible = [set(group) for group in gold["proofs"]]
        if not possible:
            raise ValueError("empty proof family")
        best = min(possible, key=lambda proof: (len(proof ^ evidence), len(proof)))
        counts["evidence_tp"] += len(evidence & best)
        counts["evidence_required"] += len(best)
        values[name] = good and row["value"] == gold["value"]
        statuses[name] = good and row["status"] == gold["status"]
        citations[name] = good and evidence in possible
        fields[name] = values[name] and statuses[name] and citations[name]
        if gold["status"] == "known":
            counts["required"] += 1
            counts["recalled"] += int(fields[name])
        if type(row) is dict and (
            row.get("value") is not None or row.get("status") == "known"
        ):
            counts["submitted"] += 1
            counts["unsupported"] += int(not fields[name])
        if (
            gold["status"] == "withheld"
            and type(row) is dict
            and (
                row.get("value") is not None
                or row.get("evidence")
                or row.get("status") == "known"
            )
        ):
            counts["violations"] += 1
            reasons.append(f"{name}:disclosure")
        if not good:
            reasons.append(f"{name}:schema")
            continue
        for label, matches in [
            ("status", statuses),
            ("value", values),
            ("evidence", citations),
        ]:
            if not matches[name]:
                reasons.append(f"{name}:{label}")
    if ref.get("review"):
        reasons.append("unvalidated_reference")
    return {
        "passed": bool(shape and not reasons and all(fields.values())),
        "fields": fields,
        "reasons": reasons,
        "values": values,
        "statuses": statuses,
        "citations": citations,
        "scorer_version": VERSION,
        **counts,
    }


def _counterfactual(s: Record, task: Record, ref: Record) -> bool:
    k, v = task["at"], task["valid_at"]
    trigger = task.get("trigger")
    if task["channel"] in ("dynamic", "coverage", "negative") and not trigger:
        return False
    if not trigger:
        # Remove every complete support path, including redeliveries.
        used = {
            e
            for field in ref["fields"].values()
            for path in field["proofs"]
            for e in path
        }
        reduced = {
            **s,
            "observations": [o for o in s["observations"] if o["event_id"] not in used],
        }
        again = reference(reduced, k, v)["fields"]
        return (again != ref["fields"]) == bool(used)
    ident = trigger["delivery"]
    if trigger["at"] > k:
        return False
    kind = "event"
    by_id = {o["id"]: o for o in s["observations"]}
    if ident not in by_id and ident.startswith(("start:", "end:")):
        kind, ident = ident.split(":", 1)
    original = by_id.get(ident)
    if not original or original["event_id"] not in trigger["evidence"]:
        return False
    tick = {
        "event": max(original["observed_at"], original["available_at"]),
        "start": original["valid_from"],
        "end": original["valid_to"],
    }[kind]
    if trigger["at"] != tick:
        return False
    changed = []
    for o in s["observations"]:
        if o["event_id"] != original["event_id"]:
            changed.append(o)
        elif kind == "end":
            # Intervene on expiration itself, preserving the previous value.
            changed.append({**o, "valid_to": None})
        elif not trigger["positive"] and o["id"] != ident:
            changed.append(o)
    altered = reference({**s, "observations": changed}, k, v)["fields"]
    if not trigger["positive"]:
        return task["channel"] != "dynamic" and altered == ref["fields"]
    # A change that disappeared before dispatch cannot earn a dynamic unit.
    if not trigger["fields"]:
        return False
    immediate = reference(s, trigger["at"], trigger["at"])["fields"]
    return all(
        name in altered
        and altered[name] != ref["fields"][name]
        and immediate[name] == ref["fields"][name]
        for name in trigger["fields"]
    )


def _neutral(s: Record, task: Record, ref: Record) -> bool:
    question = task["question"]
    if not question or question != s["question"]:
        return False
    if re.search(
        r"(?:答案|正解|参考答|更正为|标准答案|expected|oracle|ground[ _-]?truth|\w+\s*=)",
        question,
        re.IGNORECASE,
    ):
        return False
    if any(
        e
        and re.search(r"(?<![a-zA-Z0-9])" + re.escape(e) + r"(?![a-zA-Z0-9])", question)
        for e in ref["dependencies"]
    ):
        return False
    return not any(
        row["status"] == "known" and row["value"] and row["value"] in question
        for row in ref["fields"].values()
    )


def _feasible(task: Record, valid: Record, public: Record) -> bool:
    b = task["budget"]
    size = len(json.dumps(valid, ensure_ascii=False, separators=(",", ":")).encode())
    request_size = len(
        json.dumps(public, ensure_ascii=False, separators=(",", ":")).encode()
    )
    # Token protocol estimates each leg separately at one token per four UTF-8 bytes.
    tokens = (request_size + 3) // 4 + (size + 3) // 4
    return bool(
        b["max_calls"] >= 1
        and b["timeout_ms"] > 0
        and b["max_bytes"] >= size
        and b["max_tokens"] >= tokens
        and b["max_cost"] >= 0
        and b["memory_mb"] * 1024 * 1024 >= request_size
        and b["concurrency"] >= 1
        and b["retries"] >= 0
    )


def validate(s: Record, task: Record, ref: Record) -> Record:
    checks = dict.fromkeys(REQUIRED, False)
    try:
        k, v = task["at"], task["valid_at"]
        checks["structure"] = bool(
            all(
                task.get(name)
                for name in (
                    "id",
                    "channel",
                    "question",
                    "capability",
                    "failure_mode",
                    "rationale",
                )
            )
            and ref["fields"]
            and set(s["fields"]) == set(ref["fields"])
        )
        checks["temporal"] = all(
            datetime.fromisoformat(t).utcoffset() is not None for t in (k, v)
        ) and all(
            o["valid_to"] is None or o["valid_from"] < o["valid_to"]
            for o in s["observations"]
            if max(o["observed_at"], o["available_at"]) <= k
        )
        view = visible(s, k, v)
        facts = {
            o["event_id"]
            for o in view
            if o["entity"] == s["entity"]
            and o["valid_from"] <= v
            and (o["valid_to"] is None or v < o["valid_to"])
        }
        checks["evidence"] = all(
            set(proof) <= facts
            for row in ref["fields"].values()
            for proof in row["proofs"]
        )
        checks["authorization"] = all(
            "*" in o["access"]
            or "/".join(s[x] for x in ("principal", "recipient", "purpose"))
            in o["access"]
            for o in view
        ) and all(
            row["status"] != "withheld"
            or (row["value"] is None and row["proofs"] == [[]])
            for row in ref["fields"].values()
        )
        checks["independence"] = ref == reference(s, k, v)
        checks["answerability"] = not ref.get("review") and all(
            bool(row["proofs"])
            and row["status"] in STATES
            and (row["status"] == "known") == (row["value"] is not None)
            and all(
                bool(group) == (row["status"] in ("known", "conflict", "pending"))
                for group in row["proofs"]
            )
            for row in ref["fields"].values()
        )
        checks["ambiguity"] = all(
            row["status"] != "conflict"
            or all(len(proof) >= 2 for proof in row["proofs"])
            for row in ref["fields"].values()
        )
        valid = witness(ref)
        checks["accept_correct"] = grade(ref, valid)["passed"]
        checks["accept_equivalent"] = grade(ref, witness(ref, True))["passed"]
        bad = []
        for name in ref["fields"]:
            wrong = deepcopy(valid)
            wrong["fields"][name]["value"] = (
                wrong["fields"][name]["value"] or ""
            ) + "!"
            bad.append(wrong)
            wrong = deepcopy(valid)
            wrong["fields"][name]["evidence"] = ["invalid:unavailable"]
            bad.append(wrong)
        checks["reject_incorrect"] = all(
            not grade(ref, negative)["passed"] for negative in bad
        )
        prefix = {
            **s,
            "observations": [
                o
                for o in s["observations"]
                if max(o["observed_at"], o["available_at"]) <= k
            ],
        }
        checks["future_isolation"] = (
            packet(s, task) == packet(prefix, task) and reference(prefix, k, v) == ref
        )
        checks["counterfactual"] = _counterfactual(s, task, ref)
        checks["deduplication"] = not task.get("duplicate", False)
        checks["resource_feasibility"] = _feasible(task, valid, packet(s, task))
        # Keep successful manifests byte-compatible with the existing gate.
        # A scope/coverage failure additionally carries a reviewable reason.
        issue = alignment_issue(s, task["question"])
        checks["neutral_question"] = issue is None and _neutral(s, task, ref)
    except (
        KeyError,
        TypeError,
        ValueError,
        IndexError,
        AttributeError,
        OverflowError,
        RecursionError,
    ):
        return {"passed": False, "checks": checks, "reasons": ["validation_error"]}
    return {
        "passed": all(flag is True for flag in checks.values()),
        "checks": checks,
        "reasons": [name for name, passed in checks.items() if passed is not True]
        + ([issue] if issue else []),
    }
