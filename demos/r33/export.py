"""Export only public, synthetic scenario and lab fields. Standard library only.

Usage: python export.py [Scenario_Replay.html dual.json output_directory]
"""

from __future__ import annotations

import argparse
import json
import re
from collections import Counter
from html.parser import HTMLParser
from itertools import product
from pathlib import Path

HERE = Path(__file__).resolve().parent
SOURCE = HERE.parent / "r33" / "evidence" / "final"
FIELDS = {
    "breakfast": "address milk deadline budget note contact flavor invoice",
    "meeting": "room start topic duration format organizer material agenda",
    "ride": "pickup destination arrive budget car baggage riders route",
    "fitness": "minutes place equipment mode noise partner focus format",
    "shopping": "size budget item color brand returns deadline width",
}
EVENTS = ("base", "update", "switch", "revoke", "expired", "noise")
METHODS = (("1", "逐项优化"), ("50", "组合搜索"), ("exact", "分解直解"))
SCENARIO_KEYS = {f"{v}-{n}-{b}" for v, n, b in product(EVENTS, (1, 50), (0, 1))}
LAB_KEYS = {
    f"{k}.{c}.{d}.{b}"
    for k, c, d, b in product(FIELDS, (1, 2, 3, 4, 5, 7), (0, 4, 6, 9), (0, 1))
}


def check(ok, message):
    if not ok:
        raise ValueError(message)


def unique(pairs):
    record = dict(pairs)
    check(len(record) == len(pairs), "Duplicate JSON member")
    return record


class EmbeddedData(HTMLParser):
    """Read the single data block without running any scripts."""

    def __init__(self):
        super().__init__()
        self.parts = []
        self.active = False

    def handle_starttag(self, tag, attrs):
        meta = dict(attrs)
        if tag == "script" and meta.get("id") == "data":
            check(
                meta.get("type") == "application/json" and not self.parts,
                "Ambiguous data block",
            )
            self.active = True

    def handle_data(self, text):
        if self.active:
            self.parts.append(text)

    def handle_endtag(self, tag):
        if tag == "script":
            self.active = False


def text(value):
    check(type(value) is str and 0 < len(value) <= 600, "Expected short display text")
    check(
        not re.search(r"[<>\x00-\x1f]|[0-9a-fA-F]{24,}", value),
        "Unexpected display text",
    )
    return value


def number(value):
    check(type(value) is int and abs(value) < 100000, "Invalid score or count")
    return value


def names(keys, allowed):
    check(
        type(keys) is list and len(set(keys)) == len(keys) and set(keys) <= allowed,
        "Invalid field list",
    )
    return list(keys)


def preview(values, allowed, permitted):
    check(type(values) is dict and set(values) <= allowed, "Unexpected output fields")
    check(bool(values) == permitted, "Inconsistent output state")
    return {key: text(value) for key, value in values.items()}


def winner(rows):
    chosen = [r for r in rows if r["selected"] is True]
    check(
        len(chosen) <= 1 and all(r["eligible"] is True for r in chosen),
        "Invalid winner",
    )
    return chosen[0] if chosen else None


def scenario_row(row, allowed, late):
    status = row["status"]
    check(
        status in {"ready", "blocked", "unchanged", "abstain", "clarify"},
        "Unknown scenario status",
    )
    check(not late or status != "ready", "Revoked output")
    paper = winner(row["papers"])
    package = winner(row["packets"])
    required = names(paper["fields"], allowed) if paper else []
    optional = names(paper["bonus"], allowed) if paper else []
    check(not set(required) & set(optional), "Overlapping roles")
    check(status != "ready" or (paper and package), "Missing selection")
    return {
        "brief": text(row["brief"]),
        "at": text(row["at"]),
        "action": text(row["action"]),
        "reason": text(row["reason"]),
        "status": status,
        "preview": preview(row["preview"], set(required + optional), status == "ready"),
        "required": required,
        "optional": optional,
        "question": text(row["rubric"]["question"]) if paper else "",
        "generated": len(row["papers"]),
        "admitted": sum(p["eligible"] is True for p in row["papers"]),
        "paperScore": number(paper["score"]) if paper else None,
        "total": len(row["packets"]),
        "eligible": sum(p["eligible"] is True for p in row["packets"]),
        "packageScore": number(package["score"]) if package else None,
    }


def scenarios(path):
    parser = EmbeddedData()
    parser.feed(path.read_text(encoding="utf-8"))
    parser.close()
    check(parser.parts and not parser.active, "Missing or incomplete data block")
    raw = json.loads("".join(parser.parts), object_pairs_hook=unique)["scenes"]
    check(set(raw) == set(FIELDS), "Incomplete scene list")
    exported = {}
    for scene, columns in FIELDS.items():
        keys = columns.split()
        data = raw[scene]
        check(set(data["rows"]) == SCENARIO_KEYS, "Unexpected scenario grid")
        exported[scene] = {
            "name": text(data["name"]),
            "labels": {k: text(data["labels"][k]) for k in keys},
            "rows": {
                k: scenario_row(row, set(keys), k.endswith("-1"))
                for k, row in data["rows"].items()
            },
        }
    return exported


def lab(path):
    source = json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=unique)
    check(
        source["synthetic_only"] is True
        and source["external_calls"] == 0
        and source["production_approved"] is False,
        "Expected offline synthetic data",
    )
    out = {}
    for row in source["rows"]:
        scene = row["scene"]
        check(type(row["late"]) is bool, "Invalid withdrawal flag")
        key = f"{scene}.{row['cap']}.{row['delta']}.{int(row['late'])}"
        check(key in LAB_KEYS and key not in out, "Unknown or duplicate trial")
        exact = row["arms"]["exact"]
        status = exact["status"]
        check(
            status in {"shadow", "blocked", "abstain"}
            and not (row["late"] and status == "shadow"),
            "Unexpected trial status",
        )
        prior = exact["choice"]["prior"]
        allowed = set(FIELDS[scene].split())
        required, optional, forbidden = [
            names(prior[k], allowed) for k in ("required", "optional", "forbidden")
        ]
        check(
            len(set(required + optional + forbidden))
            == len(required + optional + forbidden),
            "Conflicting roles",
        )
        methods = []
        for code, method_name in METHODS:
            arm = row["arms"][code]
            check(
                arm["dispatch_allowed"] is False
                and (not row["late"] or not arm["projection"]),
                "Not a display-only trial",
            )
            chosen = arm["choice"]["selected"]
            methods.append(
                {
                    "name": method_name,
                    "optional": names(chosen["optional"], set(optional))
                    if chosen
                    else [],
                    "score": number(chosen["score"]) if chosen else None,
                    "rated": number(arm["choice"]["rated"]),
                }
            )
        check(
            exact["projection"] == row["arms"]["50"]["projection"],
            "Trial projections disagree",
        )
        out[key] = {
            "description": text(row["scenario"]),
            "status": status,
            "required": required,
            "optional": optional,
            "forbidden": forbidden,
            "preview": preview(
                exact["projection"],
                set(required + methods[-1]["optional"]),
                status == "shadow",
            ),
            "total": number(exact["supply_count"]),
            "eligible": number(exact["eligible"]),
            "packageScore": number(exact["package_score"])
            if exact.get("package_score") is not None
            else None,
            "methods": methods,
        }
    check(set(out) == LAB_KEYS, "Incomplete preference-lab grid")
    return out


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("paths", nargs="*", type=Path, metavar="PATH")
    args = parser.parse_args()
    if len(args.paths) not in (0, 3):
        parser.error("Supply all three paths in order, or none.")
    html, dual, destination = args.paths or [
        SOURCE / "Scenario_Replay.html",
        SOURCE / "dual.json",
        HERE / "data",
    ]
    scene_data = scenarios(html)
    lab_data = lab(dual)
    destination.mkdir(parents=True, exist_ok=True)
    for filename, content in [("scenario.json", scene_data), ("lab.json", lab_data)]:
        target = destination / filename
        target.write_text(
            json.dumps(
                content, ensure_ascii=False, separators=(",", ":"), allow_nan=False
            )
            + "\n",
            encoding="utf-8",
        )
        rows = (
            list(lab_data.values())
            if filename == "lab.json"
            else [r for s in scene_data.values() for r in s["rows"].values()]
        )
        print(
            filename,
            len(rows),
            dict(Counter(r["status"] for r in rows)),
            target.stat().st_size,
            "bytes",
        )


if __name__ == "__main__":
    main()
