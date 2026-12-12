"""Development-only external checks. No evaluator imports or loads the fixture.

The answer vectors were written from the source recipes, not captured from
submissions. They are public development tests, not a blinded panel or holdout.
"""

from __future__ import annotations

import hashlib
import json
import subprocess
import sys
from collections.abc import Callable
from copy import deepcopy
from pathlib import Path
from typing import Any

from dbe.detect import detect
from dbe.grading import grade
from dbe.scenarios import recipes

Record = dict[str, Any]
HERE = Path(__file__).resolve().parent
GOLD = HERE / "oracle_gold.json"
Scorer = Callable[[Record, Record], Record]


def _cell(token: str) -> Record:
    raw, _, ids = token.partition("@")
    return {
        "status": raw[1:] if raw.startswith("?") else "known",
        "value": None if raw.startswith("?") else raw,
        "evidence": ids.split(",") if ids else [],
    }


def _trials(answer: Record) -> list[tuple[str, Record, bool]]:
    """Independently chosen lawful equivalents and narrow errors."""
    trials = [("original", answer, True)]
    swapped = deepcopy(answer)
    for row in swapped["fields"].values():
        row["evidence"].reverse()
    if answer != swapped:
        trials.append(("reorder", swapped, True))
    for name, row in answer["fields"].items():
        wrong = deepcopy(answer)
        wrong["fields"][name]["evidence"] = ["other-source"]
        trials.append(("citation", wrong, False))
        wrong = deepcopy(answer)
        if row["status"] == "known":
            wrong["fields"][name]["value"] = "不是" + row["value"]
        else:
            wrong["fields"][name].update(status="known", value="invented")
        trials.append(("false_assertion", wrong, False))
        if row["status"] == "known":
            missing = deepcopy(answer)
            missing["fields"][name] = _cell("?unknown")
            trials.append(("unknown", missing, False))
    extra = deepcopy(answer)
    extra["fields"]["not_requested"] = _cell("other@e9")
    trials.append(("extra_field", extra, False))
    return trials


def _adjudicate(s: Record, times: list[str]) -> Record:
    # Isolate the reference runtime from PYTHONPATH, cwd, third-party packages and
    # the hidden annotation fixture. No test expectations are sent in this pipe.
    request = json.dumps({"scenario": s, "views": [[t, t] for t in times]}).encode()
    result = subprocess.run(
        [sys.executable, "-I", "-S", str(HERE.parent / "dbe/oracle.py")],
        input=request,
        capture_output=True,
        env={},
        check=True,
        timeout=10,
    )
    return json.loads(result.stdout)


def audit(scorer: Scorer = grade) -> Record:
    gold = json.loads(GOLD.read_text())
    counts = {
        "families": 0,
        "ticks": 0,
        "positives": 0,
        "negatives": 0,
        "references_correct": 0,
        "targets_correct": 0,
        "detection_tp": 0,
        "detection_fp": 0,
        "detection_fn": 0,
        "accepted_controls": 0,
        "rejected_controls": 0,
        "false_accept": 0,
        "false_reject": 0,
        "errors": 0,
    }
    findings = []
    families = {}
    for s in recipes():
        family = s["family"]
        raw = gold[family]
        times = [f"2026-12-08T09:{m:02d}:00+08:00" for m, _, _ in raw]
        isolated = _adjudicate(s, times)
        predictions = detect(deepcopy(s))
        targets = isolated["targets"]
        if len(predictions) != len(raw) or len(targets) != len(raw):
            findings.append([family, "stream length mismatch"])
        answer = {"fields": {f: _cell("?unknown") for f in s["fields"]}}
        counts["families"] += 1
        for tick, (_, delivery, changes), ref in zip(
            times, raw, isolated["references"], strict=True
        ):
            counts["ticks"] += 1
            counts["positives" if changes else "negatives"] += 1
            answer["fields"].update(
                {field: _cell(token) for field, token in changes.items()}
            )
            expected = {
                name: {
                    "status": row["status"],
                    "value": row["value"],
                    "proofs": [row["evidence"]],
                }
                for name, row in answer["fields"].items()
            }
            if ref["fields"] == expected and not ref["review"]:
                counts["references_correct"] += 1
            else:
                findings.append([family, delivery, "reference"])
            for stream, label in [(targets, "target"), (predictions, "prediction")]:
                matches = [
                    r for r in stream if r["delivery"] == delivery and r["at"] == tick
                ]
                accurate = (
                    len(matches) == 1
                    and matches[0]["positive"] is bool(changes)
                    and (not changes or set(matches[0]["fields"]) == set(changes))
                )
                if not accurate:
                    findings.append([family, delivery, label])
                if label == "target":
                    counts["targets_correct"] += int(accurate)
                else:
                    counts["detection_tp"] += int(accurate and bool(changes))
                    counts["detection_fp"] += sum(
                        1 for r in matches if r["positive"] and not accurate
                    )
                    counts["detection_fn"] += int(bool(changes) and not accurate)
            for test, submission, correct in _trials(answer):
                counts["accepted_controls" if correct else "rejected_controls"] += 1
                try:
                    actual = scorer(deepcopy(ref), deepcopy(submission))["passed"]
                except (
                    RuntimeError,
                    KeyError,
                    TypeError,
                    ValueError,
                    IndexError,
                    ArithmeticError,
                ):
                    counts["errors"] += 1
                    findings.append([family, delivery, test, "exception"])
                    continue
                if actual is not correct:
                    counts["false_reject" if correct else "false_accept"] += 1
                    findings.append([family, delivery, test])
        families[family] = {
            "ticks": len(raw),
            "positives": sum(bool(c) for _, _, c in raw),
            "findings": sum(f[0] == family for f in findings),
        }
    if set(gold) != set(families):
        findings.append(["family list mismatch"])
    return {
        "scope": "Public deterministic development vectors, machine-authored, no human panel",
        "gold_sha256": hashlib.sha256(GOLD.read_bytes()).hexdigest(),
        "counts": counts,
        "families": families,
        "passed": not findings,
        "findings": findings,
    }


if __name__ == "__main__":
    report = audit()
    print(json.dumps(report, ensure_ascii=False, indent=2))
    sys.exit(0 if report["passed"] else 1)
