"""One private release and all observed attempts per arm, plus offline regrading."""

from __future__ import annotations

import gzip
import json
from hashlib import file_digest
from pathlib import Path
from typing import Any, Protocol

from .grading import grade
from .metrics import summarize
from .oracle import packet
from .planner import branch
from .wire import digest

Row = dict[str, Any]


class Archive(Protocol):
    def append(self, release: Row, result: Row) -> None: ...


class LocalArchive:
    def __init__(self, path: Path):
        self.path = path
        self.stream = gzip.open(path, mode="xt", encoding="utf-8", compresslevel=3)
        self.latest: str | None = None
        self.releases = 0
        self.runs = 0
        self.attempts = 0

    def append(self, release: Row, result: Row) -> None:
        if self.latest != release["digest"]:
            self.latest = release["digest"]
            self.stream.write(
                json.dumps({"release": release}, ensure_ascii=False) + "\n"
            )
            self.releases += 1
        self.stream.write(json.dumps({"result": result}, ensure_ascii=False) + "\n")
        self.runs += 1
        self.attempts += sum(len(row["attempts"]) for row in result["rows"])

    def seal(self) -> Row:
        self.stream.close()
        with self.path.open("rb") as f:
            return dict(
                sha256=file_digest(f, "sha256").hexdigest(),
                releases=self.releases,
                runs=self.runs,
                attempts=self.attempts,
            )


def audit(path: Path, manifest: Row) -> Row:
    """Verify links and deterministically grade all saved answers without executing adapters."""
    with path.open("rb") as f:
        if file_digest(f, "sha256").hexdigest() != manifest["sha256"]:
            raise ValueError("archive digest mismatch")
    releases = runs = 0
    attempts: set[str] = set()
    r: Row = {}
    with gzip.open(path, "rt", encoding="utf-8") as rows:
        for raw in rows:
            doc = json.loads(raw)
            if "release" in doc:
                r = doc["release"]
                if digest(r["bundle"]) != r["digest"]:
                    raise ValueError("invalid release hash")
                releases += 1
                continue
            run = doc["result"]
            if not r or run["release_digest"] != r["digest"]:
                raise ValueError("wrong release binding")
            s = r["bundle"]["scenario"]
            tasks = r["bundle"]["tasks"]
            for row, t in zip(run["rows"], tasks, strict=True):
                wire = packet(branch(s, t), t)
                if (
                    row["item"] != t["id"]
                    or row["reference"] != t["reference"]
                    or digest(wire) != row["request_digest"]
                    or digest(row["answer"]) != row["submission_digest"]
                    or grade(t["reference"], row["answer"]) != row["verdict"]
                ):
                    raise ValueError("verdict mismatch")
                for a in row["attempts"]:
                    if a["invocation"] in attempts:
                        raise ValueError("repeated invocation")
                    if a["status"] == "ok" and (
                        a["request_digest"] != row["request_digest"]
                        or a["submission_digest"] != row["submission_digest"]
                    ):
                        raise ValueError("attempt mismatch")
                    attempts.add(a["invocation"])
            if run["metrics"] != summarize(run["rows"], tasks):
                raise ValueError("metric mismatch")
            runs += 1
    counts = dict(releases=releases, runs=runs, attempts=len(attempts))
    if any(n != manifest[k] for k, n in counts.items()):
        raise ValueError("incomplete archive")
    return dict(**counts, external_calls=0)


if __name__ == "__main__":
    import sys

    base = Path(sys.argv[1]) if len(sys.argv) > 1 else Path("evidence/study")
    report = json.loads((base / "comparison.json").read_text())
    print(audit(base / "executions.jsonl.gz", report["archive"]))
