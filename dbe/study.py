"""Pre-registered, matched-cap synthetic evaluation; bootstrap *families*."""

from __future__ import annotations

import json
import platform
import random
import resource
from collections import Counter, defaultdict
from hashlib import sha256
from pathlib import Path
from secrets import token_bytes
from statistics import fmean
from time import perf_counter
from typing import Any

from . import runtime
from .archive import LocalArchive
from .engine import build, replay, run, sign
from .evidence import write
from .experiments import compare
from .scenarios import generate
from .wire import digest

Row = dict[str, Any]


def interval(values: list[float], config: Row) -> Row:
    rng = random.Random(config["seed"])
    samples = sorted(
        fmean(rng.choices(values, k=len(values))) for _ in range(config["draws"])
    )
    return dict(
        estimate=fmean(values),
        lower=samples[int(0.025 * len(samples))],
        upper=samples[int(0.975 * len(samples))],
        clusters=len(values),
        unit="family",
        draws=len(samples),
    )


def benchmark(out: Path) -> Row:
    pre = Path("engineering/preregistration.json").read_bytes()
    if (
        sha256(pre).hexdigest()
        != Path("evidence/preregistration.sha256").read_text().split()[0]
    ):
        raise ValueError("pre-registration mismatch")
    cfg = json.loads(pre)
    if cfg["maximum_queries_per_adapter_per_stream"] != 6:
        raise ValueError("quota changed")
    start = perf_counter()
    key = token_bytes(32)
    families = cfg["families"]
    seeds = cfg["development_seeds"]
    arms = ["static", "fixed", "dynamic", "coverage"]
    by_arm: dict[str, dict[str, set[str]]] = {
        k: {f: set() for f in families} for k in arms
    }
    spending: dict[str, Counter] = {k: Counter() for k in arms}
    canonical: Counter[str] = Counter()
    candidates: dict[str, Counter] = defaultdict(Counter)
    records = []
    latency = []
    witnesses: Row = {}
    sink = LocalArchive(out / "executions.jsonl.gz")
    for family in families:
        for seed in seeds:
            s = generate(family, seed)
            test = compare(s, sink=sink)
            for a in test["strategies"]:
                k = a["strategy"]
                by_arm[k][family].update(a["defects"])
                for name, record in a.pop("witnesses").items():
                    witnesses.setdefault(
                        k + "/" + family + "/" + name, dict(seed=seed, **record)
                    )
                spending[k].update(
                    {
                        j: a[j]
                        for j in (
                            "tasks",
                            "errors",
                            "false_rejections",
                            "control_failures",
                            "calls",
                            "tokens",
                            "elapsed_ms",
                            "cost",
                            "input_bytes",
                            "output_bytes",
                        )
                    }
                )
            t = perf_counter()
            b = build(s)
            r = sign(b, key)
            latency.append(1000 * (perf_counter() - t))
            reference_hash = digest(r["bundle"])
            results = {}
            for name in ("rule", "latest", "keyword", "miss_partial"):
                actual = run(r, name, key)
                if (
                    replay(actual, r, key) != actual
                    or digest(r["bundle"]) != reference_hash
                ):
                    raise ValueError("replay or reference drift")
                sink.append(r, actual)
                metrics = actual["metrics"]
                candidates[name].update(
                    {
                        k: metrics[k]
                        for k in (
                            "passed",
                            "total",
                            "attempts",
                            "tokens",
                            "calls",
                            "cost",
                            "elapsed_ms",
                            "authorization_violations",
                            "failures",
                        )
                    }
                )
                results[name] = metrics
                if name == "rule":
                    q = actual["quality"]
                    canonical.update(
                        {
                            k: q[k]
                            for k in (
                                "positive",
                                "negative",
                                "true_positive",
                                "false_positive",
                                "negative_fp",
                                "generated",
                                "validated",
                                "published",
                                "targets",
                                "unique_units",
                            )
                        }
                    )
                    canonical.update(
                        {"dynamic_" + k: v for k, v in q["stages"].items()}
                    )
                    canonical.update(
                        {
                            "replays": 1,
                            "negative_controls": sum(
                                not t["positive"] for t in b["targets"]
                            ),
                        }
                    )
            records.append(
                dict(
                    family=family,
                    seed=seed,
                    release_digest=reference_hash,
                    quality=q,
                    candidate_results=results,
                    arms=test,
                )
            )
    muts = set(runtime.defects())
    if len(muts) < 20 or min(canonical["positive"], canonical["negative"]) < 100:
        raise ValueError("engineering size target missed")
    denominator = len(families) * len(muts)
    union = {k: set().union(*by_arm[k].values()) for k in arms}

    def paired(left: str, right: str) -> Row:
        lhs, rhs = union[left], union[right]
        paired_rates = [
            (len(by_arm[right][f]) - len(by_arm[left][f])) / len(muts) for f in families
        ]
        return dict(
            left=left,
            right=right,
            both=sorted(lhs & rhs),
            only_left=sorted(lhs - rhs),
            only_right=sorted(rhs - lhs),
            missed=sorted(muts - (lhs | rhs)),
            marginal=interval(paired_rates, cfg["bootstrap"]),
        )

    strategies = {}
    for k in arms:
        hits = sum(map(len, by_arm[k].values()))
        strategies[k] = dict(
            **spending[k],
            detected=len(union[k]),
            unique_mutants=len(muts),
            family_mutant_hits=hits,
            family_mutant_total=denominator,
            calls_per_family_hit=spending[k]["calls"] / hits,
            tokens_per_family_hit=spending[k]["tokens"] / hits,
            by_family={f: len(v) for f, v in by_arm[k].items()},
            hit_rate=interval(
                [len(v) / len(muts) for v in by_arm[k].values()], cfg["bootstrap"]
            ),
        )
    candidate_metrics = {
        key: dict(c, strict=c["passed"] / c["total"]) for key, c in candidates.items()
    }
    latency.sort()
    report = dict(
        archive=sink.seal(),
        scope="Synthetic public development set. No independent hidden evaluation or billable usage.",
        preregistration_sha256=sha256(pre).hexdigest(),
        families=len(families),
        streams=len(records),
        candidates=candidate_metrics,
        uncapped_quality=canonical,
        strategies=strategies,
        comparisons=[
            paired("fixed", "dynamic"),
            paired("static", "dynamic"),
            paired("fixed", "coverage"),
        ],
        cost_units="local byte-based token estimates, measured wall ms, no vendor charges",
        human_reviews=0,
        system=platform.system(),
        python=platform.python_version(),
        elapsed_seconds=perf_counter() - start,
        peak_rss_platform_units=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss,
        build_and_sign_ms={
            "p50": latency[len(latency) // 2],
            "p95": latency[int(0.95 * len(latency)) - 1],
        },
        hash_records=digest(records),
        hash_witnesses=digest(witnesses),
    )
    write(out / "comparison.json", report)
    write(out / "streams.json", records)
    write(out / "witnesses.json", witnesses)
    return report
