"""Paired synthetic regression experiment. Run from the root, into a new directory."""

from __future__ import annotations

import argparse
import json
from collections import Counter
from datetime import datetime
from hashlib import sha256
from itertools import pairwise
from pathlib import Path
from typing import Any

from dbe.archive import LocalArchive
from dbe.evidence import write
from dbe.experiments import study_arm
from dbe.runtime import defects
from dbe.scenarios import generate
from dbe.study import interval
from dbe.wire import digest

Row = dict[str, Any]
CAPS = (6, 7, 8, 9, 11)
SPENDING = (
    "tasks",
    "calls",
    "tokens",
    "input_bytes",
    "output_bytes",
    "errors",
    "control_failures",
    "false_rejections",
)


def densify(s: Row, *, late: bool = False) -> Row:
    """Split a widest predeclared interval; no access to event times."""
    ticks = [datetime.fromisoformat(t) for t in s["fixed"]]
    intervals = list(pairwise(ticks))
    if late:
        intervals.reverse()
    a, b = max(intervals, key=lambda p: p[1] - p[0])
    mid = a + (b - a) / 2
    return dict(s, fixed=sorted([*s["fixed"], mid.isoformat()]))


class Capture:
    """Keep the reference run's dispatch ledger while archiving every attempt."""

    def __init__(self, archive: LocalArchive):
        self.archive = archive
        self.fixed: set[tuple[str, str, str]] = set()
        self.quality: Row = {}

    def append(self, release: Row, result: Row) -> None:
        self.archive.append(release, result)
        if result["candidate"] == "rule":
            self.fixed = {
                (t["id"], t["public_digest"], t["reference_digest"])
                for t in release["bundle"]["tasks"]
                if t["channel"] == "fixed"
            }
            q = result["quality"]
            self.quality = dict(
                targets=q["targets"],
                scored=q["stages"]["scored"],
                gaps=q["gaps"],
            )


def run_stream(s: Row, archive: LocalArchive) -> Row:
    arms: Row = {}
    base = set()
    for mode, cap in [
        ("fixed", 6),
        ("fixed", 7),
        ("fixed-late", 7),
        *((mode, cap) for cap in CAPS for mode in ("dynamic", "reserved")),
    ]:
        capture = Capture(archive)
        strategy = "fixed" if mode == "fixed-late" else mode
        scene = (
            densify(s, late=mode == "fixed-late")
            if strategy == "fixed" and cap == 7
            else s
        )
        arm = study_arm(scene, strategy, cap, sink=capture)
        if (
            arm["errors"]
            or arm["false_rejections"]
            or arm["control_failures"]
            or arm["calls"] != arm["tasks"] * (1 + len(defects()))
        ):
            raise ValueError("unclean budget comparison")
        if mode == "fixed" and cap == 6:
            base = capture.fixed
            if len(base) != 6:
                raise ValueError("expected six regression checkpoints")
        if mode != "dynamic" and not base <= capture.fixed:
            raise ValueError("missing or changed regression checkpoint")
        if mode == "reserved" and (
            arm["calls"] != arms[f"dynamic-{cap}"]["calls"]
            or (cap <= 7 and arm["calls"] != arms[f"fixed-{cap}"]["calls"])
            or (cap == 7 and arm["calls"] != arms["fixed-late-7"]["calls"])
        ):
            raise ValueError("unequal per-stream call counts")
        q = capture.quality
        if q["targets"] != q["scored"] + len(q["gaps"]):
            raise ValueError("unaccounted target")
        arm.pop("elapsed_ms")
        arms[f"{mode}-{cap}"] = dict(
            **arm,
            **capture.quality,
            retained=len(base & capture.fixed),
        )
    return dict(family=s["family"], seed=s["seed"], arms=arms)


def summarize(records: list[Row], config: Row) -> Row:
    families = config["families"]
    mutations = defects()
    totals: Row = {}
    hits: dict[str, dict[str, set[str]]] = {}
    for name in records[0]["arms"]:
        groups: dict[str, set[str]] = {f: set() for f in families}
        counts: Counter[str] = Counter()
        gaps: Counter[str] = Counter()
        for r in records:
            a = r["arms"][name]
            groups[r["family"]].update(a["defects"])
            counts.update(
                {k: a[k] for k in (*SPENDING, "retained", "targets", "scored")}
            )
            gaps.update(g["reason"] for g in a["gaps"])
        hits[name] = groups
        totals[name] = dict(
            **counts,
            gaps=dict(gaps),
            detected=len(set().union(*groups.values())),
            family_mutant_hits=sum(len(group) for group in groups.values()),
        )

    def compare(left: str, right: str) -> Row:
        a, b = hits[left], hits[right]

        def only(x: dict[str, set[str]], y: dict[str, set[str]]) -> list[str]:
            return [f"{f}/{m}" for f in families for m in sorted(x[f] - y[f])]

        return dict(
            left=left,
            right=right,
            gained=only(b, a),
            lost=only(a, b),
            additional_calls=totals[right]["calls"] - totals[left]["calls"],
            additional_tokens=totals[right]["tokens"] - totals[left]["tokens"],
            paired_difference=interval(
                [(len(b[f]) - len(a[f])) / len(mutations) for f in families],
                config["bootstrap"],
            ),
        )

    return dict(
        scope="Public synthetic development. Local snapshot adapters; byte-based token estimates, no vendor usage.",
        streams=len(records),
        families=len(families),
        mutations=len(mutations),
        family_mutant_total=len(families) * len(mutations),
        baseline_checkpoints=len(records) * 6,
        strategies=totals,
        matched_calls=[
            *(compare(f"dynamic-{cap}", f"reserved-{cap}") for cap in CAPS),
            compare("fixed-7", "reserved-7"),
            compare("fixed-late-7", "reserved-7"),
        ],
        against_fixed=[compare("fixed-6", f"reserved-{cap}") for cap in CAPS],
        streams_digest=digest(records),
    )


def development_config() -> Row:
    pre = Path("engineering/preregistration.json").read_bytes()
    if (
        sha256(pre).hexdigest()
        != Path("evidence/preregistration.sha256").read_text().split()[0]
    ):
        raise ValueError("base study configuration drift")
    return json.loads(pre)


def benchmark(out: Path) -> Row:
    config = development_config()
    out.mkdir(parents=True, exist_ok=False)
    archive = LocalArchive(out / "executions.jsonl.gz")
    try:
        records = [
            run_stream(generate(family, seed), archive)
            for family in config["families"]
            for seed in config["development_seeds"]
        ]
    finally:
        manifest = archive.seal()
    report = summarize(records, config)
    write(out / "streams.json", records)
    write(out / "summary.json", report)
    write(
        out / "comparison.json", dict(archive=manifest, summary_digest=digest(report))
    )
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", required=True, type=Path)
    args = parser.parse_args()
    print(json.dumps(benchmark(args.out), indent=2))
