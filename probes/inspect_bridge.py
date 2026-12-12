"""Optional local Inspect experiment. Run via python -m probes.inspect_bridge.

Use one trusted solver per synthetic chain. Inspect only orchestrates a gateway
and the original DBE grader. A separate HTTP process answers the public packets.
No external model is called. The raw framework log stays in a temporary directory.
"""

from __future__ import annotations

import argparse
import json
import os
import resource
import secrets
import shutil
import subprocess
import sys
import tempfile
import time
from collections.abc import Iterator
from contextlib import contextmanager
from hashlib import sha256
from pathlib import Path
from typing import Any

import inspect_ai
from inspect_ai import Task
from inspect_ai.dataset import Sample
from inspect_ai.log import read_eval_log
from inspect_ai.model import ModelOutput
from inspect_ai.scorer import Score, Target, accuracy, scorer
from inspect_ai.solver import Generate, TaskState, solver

from dbe.grading import grade
from dbe.oracle import packet
from dbe.runtime import invoke
from dbe.scenarios import dinner

JSON = dict[str, Any]


def canonical(value: Any) -> str:
    return json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    )


def digest(value: Any) -> str:
    return sha256(canonical(value).encode()).hexdigest()


def require(test: bool, problem: str) -> None:
    if not test:
        raise ValueError(problem)


def seal(rows: list[JSON]) -> list[JSON]:
    """Keep the native submission and the complete ordered attempt history."""
    return [{"answer": row["answer"], "attempts": row["attempts"]} for row in rows]


def summary(records: list[JSON], refs: list[JSON]) -> list[JSON]:
    result = []
    for row, ref in zip(records, refs, strict=True):
        verdict = grade(ref, row["answer"])
        attempts = [
            {
                k: attempt[k]
                for k in ("status", "error", "request_digest", "submission_digest")
            }
            for attempt in row["attempts"]
        ]
        result.append(
            {
                "fields": verdict["fields"],
                "errors": verdict["reasons"],
                "attempts": attempts,
                "passed": verdict["passed"],
            }
        )
    return result


@contextmanager
def service(receipts: Path) -> Iterator[None]:
    original = os.environ.get("DBE_SUT_URL")
    from examples.sut import server

    root = receipts.parent / "candidate"
    source = Path(server.__file__).parent
    (root / "sut").mkdir(parents=True)
    for file in ("__init__.py", "server.py", "baselines.py"):
        shutil.copyfile(source / file, root / "sut" / file)
    with subprocess.Popen(
        [sys.executable, "-S", "-m", "sut.server", "--port", "0"],
        cwd=root,
        env={"DBE_RECEIPTS": str(receipts), "PYTHONUTF8": "1"},
        stdout=subprocess.PIPE,
        text=True,
    ) as process:
        try:
            if process.stdout is None:
                raise ValueError("Missing service stream")
            url = process.stdout.readline().strip()
            require(
                url.startswith("http://127.0.0.1:"), "Local candidate startup failed"
            )
            os.environ["DBE_SUT_URL"] = url
            yield
        finally:
            if original is None:
                os.environ.pop("DBE_SUT_URL", None)
            else:
                os.environ["DBE_SUT_URL"] = original
            process.terminate()
            process.wait(timeout=5)


def receipt_check(path: Path, attempts: list[JSON]) -> int:
    receipts = (
        [json.loads(line) for line in path.read_text().splitlines()]
        if path.exists()
        else []
    )
    expected = [
        {k: a[k] for k in ("invocation", "request_digest", "submission_digest")}
        for a in attempts
        if a["calls"]
    ]
    require(receipts == expected, "HTTP request/answer digest or invocation mismatch")
    require(
        len({rec["invocation"] for rec in receipts}) == len(receipts),
        "Duplicate invocation",
    )
    return len(receipts)


def probe(
    packets: list[JSON],
    refs: list[JSON],
    saved: list[JSON] | None,
    work: Path,
    canary: str,
) -> tuple[JSON, list[JSON]]:
    """Dispatch only the authorized prefix. A replay never initializes a SUT."""
    key = secrets.token_hex(16)
    live = saved is None
    regrades: list[str] = []

    @solver
    def gateway():
        async def solve(state: TaskState, generate: Generate) -> TaskState:
            require(
                not state.metadata and state.target.text == "",
                "Unexpected exam metadata",
            )
            records = seal([invoke("http", p) for p in packets]) if live else saved
            state.output = ModelOutput.from_content("dbe", canonical(records))
            return state

        return solve

    @scorer(metrics=[accuracy()])
    def proof_check():
        async def score(state: TaskState, target: Target) -> Score:
            # These are examiner inputs only. No task metadata, no SUT or judge call.
            rows = json.loads(state.output.completion)
            regrades.append(digest(rows))
            checked = summary(rows, refs)
            return Score(
                value=int(all(x["passed"] for x in checked)),
                metadata={"checks": checked},
            )

        return score

    task = Task(
        name="context_chain",
        dataset=[Sample(input="Run this authorized sequence.", id=key)],
        solver=gateway(),
        scorer=proof_check(),
    )
    start = time.monotonic()
    logs = inspect_ai.eval(
        task,
        model="mockllm/model",
        display="none",
        log_format="json",
        log_dir=str(work),
        log_realtime=False,
        log_shared=False,
        retry_on_error=0,
        log_model_api=False,
    )
    elapsed = time.monotonic() - start
    require(len(logs) == 1 and logs[0].status == "success", "Inspect evaluation failed")
    raw = next(work.glob("*.json"))
    require(canary.encode() not in raw.read_bytes(), "Canary in Inspect log")
    frozen = read_eval_log(str(raw))
    require(frozen.samples is not None and len(frozen.samples) == 1, "Missing chain")
    sample = frozen.samples[0]
    require(
        sample.id == key and sample.error is None and not sample.target,
        "Sample identity or execution failed",
    )
    rows = json.loads(sample.output.completion)
    if saved is not None:
        require(rows == saved, "Archived attempts or answers changed")
    start = time.monotonic()
    regraded = inspect_ai.score(
        frozen,
        [proof_check()],
        action="overwrite",
        display="none",
        model="mockllm/model",
    )
    score_seconds = time.monotonic() - start
    require(
        regrades == [digest(rows), digest(rows)],
        "Rescore did not consume the same sealed inputs",
    )
    gold = summary(rows, refs)
    require(
        not frozen.stats.model_usage and not regraded.stats.model_usage,
        "Unexpected model call",
    )
    for log in (frozen, regraded):
        require(
            log.samples is not None and len(log.samples) == 1, "Missing scored sample"
        )
        scores = log.samples[0].scores
        require(scores is not None and len(scores) == 1, "Missing score")
        score = next(iter(scores.values()))
        require(score.metadata == {"checks": gold}, "Field/attempt mismatch")
        require(
            score.value == int(all(x["passed"] for x in gold)), "Chain status mismatch"
        )
    return {
        "mode": "live_http" if live else "frozen_submissions",
        "samples": len(frozen.samples),
        "checkpoints": len(rows),
        "evaluations_of_sealed_input": len(regrades),
        "sealed_digest": digest(rows),
        "elapsed_ms": round(1000 * elapsed, 3),
        "rescore_ms": round(1000 * score_seconds, 3),
        "canary_in_log": canary.encode() in raw.read_bytes(),
        "log_bytes": raw.stat().st_size,
        "cases": gold,
    }, rows


def benchmark() -> JSON:
    from dbe.engine import build, replay, run, sign, verify

    version = inspect_ai.__version__
    require(version == "0.3.297", "Install the pinned optional Inspect version")
    # A private twin is inaccessible to this recipient, even after the last tick.
    canary = "private-observation-canary-8a4a"
    s = dinner(transient=True)
    s["observations"].append(
        {
            **s["observations"][0],
            "id": "q991",
            "event_id": "p991",
            "text": "确认 location=" + canary,
            "access": ["user/team/review"],
            "source": "private",
        }
    )
    key = secrets.token_bytes(32)
    release = sign(build(s), key)
    require(verify(release, key), "Release integrity")
    tasks = release["bundle"]["tasks"]
    refs = [t["reference"] for t in tasks]
    packets = [packet(s, t) for t in tasks]
    require(
        bool(packets) and all(t["validation"]["passed"] for t in tasks),
        "Unexpected validation failure",
    )
    require(canary not in canonical(packets), "Canary in candidate prefix")
    require(
        [t["at"] for t in tasks] == sorted(t["at"] for t in tasks), "Noncausal ordering"
    )
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp)
        receipts = path / "receipts.jsonl"
        with service(receipts):
            start = time.monotonic()
            native = run(release, "http", key)
            native_ms = (time.monotonic() - start) * 1000
            native_records = seal(native["rows"])
            require(
                [r["item"] for r in native["rows"]] == [t["id"] for t in tasks],
                "Task identity",
            )
            attempts = [a for r in native_records for a in r["attempts"]]
            n = receipt_check(receipts, attempts)
            require(n == len(tasks), "Unexpected native service count")
            live, records = probe(packets, refs, None, path / "live", canary)
            attempts.extend(a for r in records for a in r["attempts"])
            m = receipt_check(receipts, attempts)
            require(m == 2 * n, "Unexpected Inspect service count")
            require(
                live["cases"] == summary(native_records, refs),
                "Live dispatch differs from native",
            )
            # Independent failure-control archive. Remove the destination entirely,
            # so this control cannot trigger additional external calls.
            destination = os.environ.pop("DBE_SUT_URL")
            try:
                disconnected = run(release, "http", key)
            finally:
                os.environ["DBE_SUT_URL"] = destination
            require(
                all(
                    row["attempts"][-1]["error"] == "endpoint_unset"
                    for row in disconnected["rows"]
                ),
                "Missing endpoint should be an explicit recorded failure",
            )
            archived = []
            for name, base in [
                ("http", native),
                ("miss_partial", run(release, "miss_partial", key)),
                ("endpoint_unset", disconnected),
            ]:
                require(
                    replay(base, release, key) == base, "Native sealed replay mismatch"
                )
                response, _ = probe(
                    packets, refs, seal(base["rows"]), path / name, canary
                )
                for row, result in zip(base["rows"], response["cases"], strict=True):
                    verdict = row["verdict"]
                    require(
                        verdict["fields"] == result["fields"]
                        and verdict["passed"] == result["passed"]
                        and verdict["reasons"] == result["errors"],
                        "Native verdict mismatch",
                    )
                response["candidate"] = name
                archived.append(response)
            require(
                any(not r["passed"] for r in archived[1]["cases"]),
                "Mutant did not fail",
            )
            require(
                all(r["passed"] for r in archived[0]["cases"]), "HTTP control failed"
            )
            before = receipt_check(receipts, attempts)
            service_receipts = [
                json.loads(line) for line in receipts.read_text().splitlines()
            ]
            require(before == m, "New service call during replay")
    return {
        "profile": "synthetic temporal chain, per-tick snapshot SUT",
        "inspect_ai": version,
        "model_calls": 0,
        "release_digest": release["digest"],
        "packet_digests": [digest(p) for p in packets],
        "canary_in_public_packets": canary in canonical(packets),
        "receipt_digest": digest(service_receipts),
        "service_receipts": service_receipts,
        "native_http_calls": n,
        "native_http_ms": round(native_ms, 3),
        "inspect_http_calls": m - n,
        "rescore_http_calls": before - m,
        "combined_peak_rss_kib_linux": resource.getrusage(
            resource.RUSAGE_SELF
        ).ru_maxrss,
        "archive": archived,
        "live": live,
        "field_attempt_error_diffs": [
            index
            for index, (original, compared) in enumerate(
                zip(archived[0]["cases"], live["cases"], strict=True)
            )
            if original != compared
        ],
        "decision": "Keep native execution. Same grader, extra orchestration. No external model or sandbox claim.",
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=Path("evidence/inspect.json"))
    args = parser.parse_args()
    report = benchmark()
    args.output.parent.mkdir(exist_ok=True, parents=True)
    args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n")
    print(
        "Inspect parity verified",
        report["native_http_calls"],
        report["inspect_http_calls"],
        report["rescore_http_calls"],
    )
