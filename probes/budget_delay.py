"""Post-hoc sensitivity to logical dispatch delay. No real-time latency claims."""

from __future__ import annotations

import argparse
import json
from collections import Counter
from pathlib import Path
from secrets import token_bytes
from typing import Any

from dbe.archive import LocalArchive
from dbe.engine import build, replay, run, sign
from dbe.evidence import write
from dbe.scenarios import generate
from dbe.wire import digest

from .budget_study import development_config


def benchmark(out: Path) -> dict[str, Any]:
    config = development_config()
    out.mkdir(parents=True, exist_ok=False)
    archive = LocalArchive(out / "executions.jsonl.gz")
    key = token_bytes(32)
    results = []
    baseline: dict[tuple[str, int], str] = {}
    try:
        for cap in (7, 11):
            for delay in (30, 60, 180):
                totals: Counter[str] = Counter()
                gaps: Counter[str] = Counter()
                for family in config["families"]:
                    for seed in config["development_seeds"]:
                        bundle = build(
                            generate(family, seed), "reserved", quota=cap, delay=delay
                        )
                        fixed = [
                            (t["public_digest"], t["reference_digest"])
                            for t in bundle["tasks"]
                            if t["channel"] == "fixed"
                        ]
                        h = digest([bundle["targets"], fixed])
                        if baseline.setdefault((family, seed), h) != h:
                            raise ValueError("changed targets or fixed regressions")
                        release = sign(bundle, key)
                        report = run(release, "rule", key)
                        archive.append(release, report)
                        if replay(report, release, key) != report:
                            raise ValueError("regrade drift")
                        q, m = report["quality"], report["metrics"]
                        if q["targets"] != q["stages"]["scored"] + len(q["gaps"]):
                            raise ValueError("incomplete target ledger")
                        totals.update(
                            calls=m["calls"],
                            tokens=m["tokens"],
                            passed=m["passed"],
                            failures=m["failures"],
                            scored=q["stages"]["scored"],
                            targets=q["targets"],
                        )
                        gaps.update(g["reason"] for g in q["gaps"])
                results.append(
                    dict(quota=cap, delay_s=delay, **totals, gaps=dict(gaps))
                )
    finally:
        manifest = archive.seal()
    summary = dict(
        scope="Exploratory synthetic replay. Logical dispatch only. Rule adapter, no model charges.",
        streams=len(baseline),
        streams_digest=digest(sorted(baseline.items())),
        arms=results,
    )
    write(out / "summary.json", summary)
    write(
        out / "comparison.json", dict(archive=manifest, summary_digest=digest(summary))
    )
    return summary


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", required=True, type=Path)
    print(json.dumps(benchmark(parser.parse_args().out), indent=2))
