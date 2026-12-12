"""Copy only aggregate synthetic data, never public observations or free text."""

import json
import sys
from pathlib import Path

from dbe.evidence import write


def snapshot(base: Path) -> None:
    audit = json.loads(Path("evidence/oracle-audit.json").read_text())
    report = json.loads((base / "comparison.json").read_text())
    study = {
        k: report[k]
        for k in (
            "families",
            "streams",
            "scope",
            "strategies",
            "comparisons",
            "preregistration_sha256",
        )
    }
    write(
        Path("dbe/data/development.json"),
        dict(
            study=study,
            calibration={k: audit[k] for k in ("scope", "counts", "gold_sha256")},
        ),
    )


if __name__ == "__main__":
    snapshot(Path(sys.argv[1]) if len(sys.argv) > 1 else Path("evidence/study"))
