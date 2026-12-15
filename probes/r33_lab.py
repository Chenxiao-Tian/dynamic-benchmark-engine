"""Export a self-contained internal replay of paired synthetic decisions."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

from probes.r33_dual import panel


def export(data: dict[str, Any], target: Path) -> None:
    records = {}
    for r in data["rows"]:
        id_ = ".".join(map(str, (r["scene"], r["cap"], r["delta"], int(r["late"]))))
        if id_ in records or any(a["dispatch_allowed"] for a in r["arms"].values()):
            raise ValueError("unsafe or duplicate record")
        if r["late"] and any(a["projection"] for a in r["arms"].values()):
            raise ValueError("late output")
        if (
            len(set(r["supply_digests"])) > 1
            or not r["arms"]["exact"]["projection"] == r["arms"]["50"]["projection"]
        ):
            raise ValueError("inconsistent trial")
        prior = r["arms"]["exact"]["choice"]["prior"]
        records[id_] = dict(
            arms={
                k: {
                    **{
                        i: o[i]
                        for i in (
                            "status",
                            "projection",
                            "proofs",
                            "eligible",
                            "supply_count",
                            "token",
                        )
                    },
                    "package": o.get("package_score"),
                    "selected": o["choice"]["selected"],
                    "rated": o["choice"]["rated"],
                }
                for k, o in r["arms"].items()
            },
            description=r["scenario"],
            question=r["arms"]["exact"].get("question"),
            prior=prior,
            labels=r["labels"],
            oracle=r["comparison"]["oracle"]["score"],
            alternatives=r["arms"]["50"]["choice"]["alternatives"],
            pool=(r["supply_digests"] or [None])[0],
        )
    if len(records) != 240:
        raise ValueError("incomplete panel")
    template = (
        Path(__file__).resolve().parents[1] / "web" / "r33_lab.html"
    ).read_text()
    raw = json.dumps(
        records, ensure_ascii=False, separators=(",", ":"), sort_keys=True
    ).replace("<", "\\u003c")
    with target.open("x", encoding="utf-8") as out:
        out.write(template.replace("__SEALED_DATA__", raw))


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--data", type=Path)
    args = ap.parse_args()
    export(json.loads(args.data.read_bytes()) if args.data else panel(), args.out)
