"""Separate immutable *development* measurements for the diagnostics screen."""

import json
from pathlib import Path
from typing import Any


def research_snapshot() -> dict[str, Any]:
    path = Path(__file__).parent / "data" / "development.json"
    return (
        json.loads(path.read_text(encoding="utf8"))
        if path.is_file()
        else {"study": None, "calibration": None}
    )
