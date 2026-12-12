"""Operator-facing deterministic entrypoints."""

import argparse
import json
from datetime import UTC, datetime
from pathlib import Path

from .evidence import collect, verify_archive, write
from .study import benchmark


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument(
        "action", choices=["acceptance", "benchmark", "replay", "schemas", "report"]
    )
    p.add_argument("--out", type=Path)
    args = p.parse_args()
    stamp = datetime.now(UTC).strftime("%Y%m%d-%H%M%S-%f")
    out = args.out or Path(".local") / (args.action + "-" + stamp)
    if args.action == "acceptance":
        print(json.dumps(collect(out), ensure_ascii=False, indent=2))
    elif args.action == "replay":
        print(verify_archive(args.out or Path("evidence/e01")))
        return
    elif args.action == "benchmark":
        out.mkdir(parents=True, exist_ok=False)
        print(json.dumps(benchmark(out), indent=2, ensure_ascii=False))
    elif args.action == "schemas":
        from . import models
        from .api import app

        write(out / "openapi.json", app.openapi())
        write(
            out / "schemas.json",
            {
                name: obj.model_json_schema()
                for name, obj in vars(models).items()
                if isinstance(obj, type)
                and issubclass(obj, models.BaseModel)
                and obj.__module__ == models.__name__
            },
        )
    elif args.action == "report":
        base = args.out or Path("evidence")
        print((base / "e01/acceptance.json").read_text())
        print((base / "study/comparison.json").read_text())
        return
    print("Artifacts", out)


if __name__ == "__main__":
    main()
