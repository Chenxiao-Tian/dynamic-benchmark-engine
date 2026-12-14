"""Offline per-item regression check for two pinned synthetic HTTP trials."""

from __future__ import annotations

import argparse
import gzip
import json
from collections import defaultdict
from pathlib import Path

from dbe.wire import digest

from .field_trial import LOG, Row, file_hash, verify


def _read(out: Path, pin: str) -> tuple[str, Row, dict[tuple[str, str], Row], set[str]]:
    if not pin:
        raise ValueError("missing comparison digest")
    report = verify(out, pin)
    plan = report["plan"]
    # The system label may differ. Keep every budget and release digest in the match.
    plan["config"].pop("system_id")
    groups: dict[tuple[str, str], list[Row]] = defaultdict(list)
    calls: set[str] = set()
    family = ""
    with gzip.open(out / LOG, "rt", encoding="utf-8") as stream:
        for line in stream:
            doc = json.loads(line)
            if "release" in doc:
                family = doc["release"]["bundle"]["scenario"]["family"]
            elif doc["result"]["candidate"] == "http":
                for row in doc["result"]["rows"]:
                    calls.add(row["attempts"][0]["invocation"])
                    groups[family, row["item"]].append(row)
    if (
        file_hash(out / LOG) != report["archive"]["sha256"]
        or len(groups) != plan["items"]
    ):
        raise ValueError("trial changed")
    items = {}
    for key, rows in groups.items():
        outcomes = [r["verdict"]["passed"] for r in rows]
        items[key] = dict(
            outcomes=outcomes,
            outcome_changes=len(set(outcomes)) > 1,
            answer_changes=len(
                {r["submission_digest"] for r in rows if r["answer"] is not None}
            )
            > 1,
            errors=[i for i, r in enumerate(rows, 1) if r["answer"] is None],
            authorization_violations=[r["verdict"]["violations"] for r in rows],
        )
    summary = report["summary"]
    stats = {
        k: summary[k]
        for k in (
            "items",
            "attempts",
            "passed",
            "all_passed",
            "outcome_changes",
            "answer_changes",
            "errors",
            "authorization_violations",
        )
    }
    stats.update(sha256=pin, checks=report["checks"], receipts=report["receipts"])
    return digest(plan), stats, items, calls


def compare(
    base: Path, base_sha256: str, candidate: Path, candidate_sha256: str
) -> Row:
    schedule, old, a, left = _read(base, base_sha256)
    other, new, b, right = _read(candidate, candidate_sha256)
    report = dict(comparable=False, base=old, candidate=new)
    if left & right:
        return dict(**report, reason="reused_invocations")
    if schedule != other or a.keys() != b.keys():
        return dict(**report, reason="unmatched_plans")
    if not all(
        s["receipts"]["complete"] and s["checks"]["rule_correct"] for s in (old, new)
    ):
        return dict(
            **report,
            reason="incomplete_receipts_or_failed_control",
            diagnostics=[
                dict(side=side, family=f, item=i, **r)
                for side, items in (("base", a), ("candidate", b))
                for (f, i), r in items.items()
                if r["errors"] or any(r["authorization_violations"])
            ],
        )
    details = []
    counts = dict(regressed=0, improved=0, both_failed=0)
    for key, before in a.items():
        after = b[key]
        pairs = list(zip(before["outcomes"], after["outcomes"], strict=True))
        changes = {
            name: [i for i, pair in enumerate(pairs, 1) if pair == pattern]
            for name, pattern in (
                ("regressed", (True, False)),
                ("improved", (False, True)),
                ("both_failed", (False, False)),
            )
        }
        for name, rounds in changes.items():
            counts[name] += len(rounds)
        if any(changes.values()) or before["answer_changes"] or after["answer_changes"]:
            details.append(
                dict(
                    family=key[0], item=key[1], base=before, candidate=after, **changes
                )
            )
    report.update(
        comparable=True,
        details=details,
        **counts,
        synthetic_checks_passed=all(new["checks"].values()) and not counts["regressed"],
    )
    return report


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    for side in ("base", "candidate"):
        parser.add_argument("--" + side, type=Path, required=True)
        parser.add_argument("--" + side + "-sha256", required=True)
    args = parser.parse_args(argv)
    try:
        report = compare(**vars(args))
    except (
        OSError,
        ValueError,
        TypeError,
        RuntimeError,
        LookupError,
        EOFError,
        AttributeError,
    ):
        report = dict(comparable=False, reason="invalid_pin_or_archive")
    print(json.dumps(report, indent=2))
    if not report["comparable"]:
        return 2
    return 0 if report["synthetic_checks_passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
