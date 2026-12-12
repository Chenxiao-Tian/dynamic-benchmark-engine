"""Process-separated adjudication parity. No task labels, candidate, detector or fixture imports in child."""

from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path
from typing import Any

from totem_bench.process_io import run_bounded

from .planner import branch
from .wire import digest


def adjudicate(bundle: dict[str, Any]) -> None:
    # Each altered world is a separate call. All original-world checkpoints share one.
    scenario = bundle["scenario"]
    groups: dict[str, list[dict[str, Any]]] = {"base": []}
    worlds = {"base": scenario}
    for task in bundle["tasks"]:
        view = branch(scenario, task)
        ident = "base" if view is scenario else task["id"]
        worlds[ident] = view
        groups.setdefault(ident, []).append(task)
    for group, tasks in groups.items():
        doc = {
            "scenario": worlds[group],
            "views": [[t["at"], t["valid_at"]] for t in tasks],
        }
        with tempfile.TemporaryDirectory() as cwd:
            child = run_bounded(
                [
                    sys.executable,
                    "-I",
                    "-S",
                    str(Path(__file__).with_name("oracle.py").resolve()),
                ],
                json.dumps(doc, ensure_ascii=False).encode(),
                cwd=cwd,
                env={"LC_ALL": "C.UTF-8"},
                timeout=15,
                limit=8_000_000,
            )
        if child.reason or child.returncode:
            raise ValueError("isolated adjudication failed")
        answer = json.loads(child.stdout)
        if group == "base" and digest(answer["targets"]) != digest(bundle["targets"]):
            raise ValueError("target ledger drift")
        if digest(answer["references"]) != digest([t["reference"] for t in tasks]):
            raise ValueError("independent process disagreement")
