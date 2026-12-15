"""Emit the versioned R3.1 exchange schema without exposing live API docs."""

import argparse
import json
import tempfile
from pathlib import Path
from typing import Any

from dbe.context_demo import fixture
from dbe.context_types import Demo, Paper, Task
from dbe.local_pilot import Choice, create_app
from dbe.r3_contract import VERSION, Batch, Binding, Goal, Permit, ProviderRequest


def contract() -> dict[str, Any]:
    with tempfile.TemporaryDirectory() as tmp:
        app = create_app(str(Path(tmp) / "schema.db"))
        routes = app.openapi()
    return dict(
        version=VERSION,
        transport="loopback-synthetic-only",
        external_dispatch=False,
        internal={
            t.__name__: t.model_json_schema()
            for t in (Task, Goal, Paper, Binding, Batch, Permit, ProviderRequest)
        },
        local_api=routes,
        examples={
            "review": Demo(count=1).model_dump(),
            "task": fixture(Demo(count=1)).task.model_dump(),
            "consumer": Choice(
                scene="fitness", variant="update", token="synthetic-01"
            ).model_dump(),
            "response": {"message": "已按 20 分钟调整本次训练安排。"},
        },
    )


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--out", type=Path, required=True)
    args = p.parse_args()
    with args.out.open("x", encoding="utf8") as f:
        json.dump(
            contract(), f, ensure_ascii=False, sort_keys=True, indent=2, allow_nan=False
        )
        f.write("\n")


if __name__ == "__main__":
    main()
