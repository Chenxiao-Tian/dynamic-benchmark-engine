"""Verify normalized v2 four-arm controls, independently of the execution engine.

This program establishes consistency of linked data only. Authenticate the
manifest and regrade the raw requests separately before relying on provenance.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from pathlib import Path
from typing import Any

Record = dict[str, Any]

# The two independent experimental variables are the stream intervention and
# whether an observed correction reaches the generator. Slot times are minutes
# relative to the experiment's 09:00 local origin.
DESIGN = {
    "A": ("correct", True),
    "B": ("omit", True),
    "C": ("redeliver", True),
    "D": ("correct", False),
}
CHECKPOINTS = (0, 10, 20, 25, 30, 35)
CORRECTION_MINUTE = 22
LAG = 1
PIPELINE = ("generated", "validated", "published", "dispatched", "submitted", "scored")
RECEIPT_KEYS = {"run", "item", "invocation", "request_digest", "submission_digest"}


def _guard(ok: bool, reason: str) -> None:
    if not ok:
        raise ValueError(reason)


def _object(pairs: list[tuple[str, Any]]) -> Record:
    record = dict(pairs)
    _guard(len(record) == len(pairs), "JSON key collision")
    return record


def _illegal_number(_value: str) -> None:
    raise ValueError("invalid numeric literal")


def load(path: str | Path) -> Any:
    """Reject ambiguous JSON before checking links. This profile has no floats."""
    return json.loads(
        Path(path).read_text(encoding="utf-8"),
        object_pairs_hook=_object,
        parse_constant=_illegal_number,
        parse_float=_illegal_number,
    )


def _slot(minute: int) -> str:
    return f"09:{minute:02d}"


def _token(value: Any) -> str:
    _guard(
        isinstance(value, str) and bool(value.strip()) and value.strip() == value,
        "invalid identifier",
    )
    return value


def _sha(value: Any) -> str:
    _guard(
        isinstance(value, str) and bool(re.fullmatch("[0-9a-f]{64}", value)),
        "bad SHA-256 encoding",
    )
    return value


def _truth(minute: int, intervention: str) -> list[str]:
    """Authoritative calendar, organizer confirmation and field-local amendment."""
    when, when_source = "2026-12-11T19:00:00+08:00", "e1"
    place, place_source = "A", when_source
    if minute >= 20:
        when, when_source = "2026-12-12T18:00:00+08:00", "e2"
        place, place_source = "B", when_source
    if intervention == "correct" and minute >= CORRECTION_MINUTE:
        place, place_source = "C", "e3"
    return [when, when_source, place, place_source]


def _answer_hash(facts: list[str]) -> str:
    # The synthetic control transports exactly two known fields. Reconstruct
    # the full answer, so coordinated edits to two matching hashes still fail.
    rows = {}
    for index, key in enumerate(("time", "location")):
        rows[key] = {
            "status": "known",
            "value": facts[index * 2],
            "evidence": [facts[index * 2 + 1]],
        }
    encoded = json.dumps(
        {"fields": rows}, sort_keys=True, separators=(",", ":"), ensure_ascii=False
    )
    return hashlib.sha256(encoded.encode()).hexdigest()


def _schedule(case: Record, intervention: str, connected: bool) -> dict[str, str]:
    present = intervention == "correct"
    count = case["eligible"]
    _guard(
        type(count) is int and count == int(present), "independent denominator changed"
    )
    _guard(
        case["loss"] == (None if connected else "emitter_cut"), "wrong loss attribution"
    )
    schedule = {_slot(m): _token(case["fixed_ids"][_slot(m)]) for m in CHECKPOINTS}
    _guard(schedule == case["fixed_ids"], "unexpected checkpoint")
    _guard(
        case["fixed_refs"] == {_slot(m): _truth(m, intervention) for m in CHECKPOINTS},
        "fixed reference drift",
    )
    edges = case["target_stages"]
    _guard(
        type(edges) is dict and set(edges) == set(PIPELINE), "pipeline shape mismatch"
    )
    output = []
    if present and connected:
        item = _token(edges["generated"][0])
        output.append(item)
        schedule[_slot(CORRECTION_MINUTE + LAG)] = item
    _guard(all(edges[stage] == output for stage in PIPELINE), "broken target lineage")
    _guard(
        len(set(schedule.values())) == len(schedule),
        "item collision across checkpoints",
    )
    return schedule


def _verify(doc: Record, receipts: list[Record]) -> int:
    _guard(
        doc["profile"] == "e01-v2" and doc.get("illustrative_only", False) is False,
        "unsupported or illustrative trace",
    )
    experiments = doc["arms"]
    _guard(
        type(experiments) is dict and experiments.keys() == DESIGN.keys(),
        "experimental arms changed",
    )
    _guard(type(receipts) is list, "receipt array required")

    runs = set()
    manifests = set()
    streams: dict[str, str] = {}
    requests: dict[tuple[str, str], str] = {}
    expected: dict[str, Record] = {}
    for label, (intervention, connected) in DESIGN.items():
        case = experiments[label]
        run = _token(case["run"])
        release = _sha(case["release_digest"])
        stream = _sha(case["stream_digest"])
        _guard(run not in runs and release not in manifests, "reused run or release")
        runs.add(run)
        manifests.add(release)
        _guard(
            streams.setdefault(intervention, stream) == stream,
            "unequal input in connected and disconnected arms",
        )
        remaining = _schedule(case, intervention, connected)
        _guard(
            case["fixed_ids"] == experiments["A"]["fixed_ids"],
            "unmatched fixed identifiers",
        )
        _guard(type(case["verdicts"]) is list, "verdict array required")
        for verdict in case["verdicts"]:
            slot = verdict["slot"]
            _guard(
                slot in remaining and remaining.pop(slot) == verdict["item"],
                "unknown, repeated or displaced verdict",
            )
            _guard(
                verdict["pass"] is True and verdict["release_digest"] == release,
                "failed or unbound verdict",
            )
            minute = int(slot[-2:])
            facts = _truth(minute, intervention)
            _guard(
                verdict["reference"] == facts and verdict["answer"] == facts,
                "field value or support mismatch",
            )
            _guard(
                verdict["submission_digest"] == _answer_hash(facts),
                "answer digest disagrees with public schema",
            )
            call = _token(verdict["invocation"])
            _guard(call not in expected, "invocation reused")
            packet = _sha(verdict["request_digest"])
            state = "before" if minute < CORRECTION_MINUTE else intervention
            _guard(
                requests.setdefault((slot, state), packet) == packet,
                "different public packets for matched views",
            )
            expected[call] = {
                "run": run,
                **{key: verdict[key] for key in RECEIPT_KEYS - {"run"}},
            }
        _guard(not remaining, "missing scheduled verdict")
    _guard(
        len(set(streams.values())) == len(streams),
        "distinct interventions share stream digest",
    )
    _guard(
        len(set(requests.values())) == len(requests),
        "distinct views share packet digest",
    )

    # Consume each expected row once, independent of file order. A repeated or
    # unrequested call cannot compensate for an absent one.
    size = len(expected)
    for receipt in receipts:
        call = _token(receipt["invocation"])
        _guard(receipt == expected.pop(call, None), "unmatched service receipt")
    _guard(not expected, "missing service receipt")
    return size


def check(doc: Record, receipts: list[Record]) -> int:
    """Return the number of corroborated invocations. Fail closed on malformed data."""
    try:
        return _verify(doc, receipts)
    except (KeyError, TypeError, IndexError, AttributeError) as exc:
        raise ValueError("incomplete or ill-typed E01 record") from exc


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("trace", type=Path)
    parser.add_argument("receipts", type=Path)
    args = parser.parse_args(argv)
    try:
        trace = load(args.trace)
        _guard(
            type(trace) is dict and trace.get("illustrative_only") is False,
            "missing evidence flag",
        )
        count = check(trace, load(args.receipts))
    except (ValueError, OSError, RecursionError) as exc:
        print(f"E01 FAIL: {exc}", file=sys.stderr)
        return 1
    print(
        json.dumps(
            {"profile": "e01-v2", "passed": True, "linked": count, "scope": "structure"}
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
