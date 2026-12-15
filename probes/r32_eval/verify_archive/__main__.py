"""Reproduce the historical post-hoc score when the implementation has changed.

This checks the scoring code, records, registered labels and both externally
supplied digests. No claims about provenance or current production readiness.
"""

import argparse
from hashlib import sha256
from pathlib import Path

from ..__main__ import ROOT, aggregate, fingerprint, read


def verify(out: Path, prediction_digest: str, summary_digest: str) -> dict:
    stored = read(out / "summary.json", summary_digest)
    if stored["prediction_lock"] != prediction_digest:
        raise ValueError("report and predictions refer to different runs")
    pins = read(out / "predictions.json", prediction_digest)
    lock = read(out / "lock.json", pins["lock"])
    for name in (
        "probes/context_eval_next/audit.py",
        "probes/context_eval_next/__init__.py",
        "probes/__init__.py",
    ):
        if (
            sha256((ROOT / name).read_bytes()).hexdigest()
            != lock["policies"]["candidate"][name]
        ):
            raise ValueError("summary helper or package changed")
    # Does not require the old candidate tree. aggregate checks evaluator and
    # original paired source manifests, not the release currently in progress.
    rebuilt = aggregate(out, prediction_digest, {})
    if fingerprint(rebuilt) != summary_digest or rebuilt != stored:
        raise ValueError("archive results inconsistent")
    return rebuilt


def main() -> None:
    cmd = argparse.ArgumentParser(description=__doc__)
    cmd.add_argument("--out", type=Path, required=True)
    cmd.add_argument("--prediction-digest", required=True)
    cmd.add_argument("--summary-digest", required=True)
    args = cmd.parse_args()
    result = verify(args.out, args.prediction_digest, args.summary_digest)
    print("verified_historical_scores_only", fingerprint(result))
    print("historical_candidate_source", result["candidate"]["source_digest"])
    print("production_approved", result["production_approved"])


if __name__ == "__main__":
    main()
