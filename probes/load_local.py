"""Bounded closed-loop control-plane measurements, temporary loopback service only."""

from __future__ import annotations

import argparse
import json
import math
import os
import platform
import secrets
import socket
import subprocess
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from http.client import HTTPConnection
from pathlib import Path
from threading import Barrier
from typing import Any

from dbe.scenarios import dinner

CLIENTS = 4
ROUNDS = 5
BASE = "/api/v1"
Row = dict[str, Any]


def summary(values: list[float]) -> Row:
    ordered = sorted(values)
    return {
        k: round(ordered[math.ceil(q * len(values)) - 1], 3)
        for k, q in (("p50", 0.50), ("p95", 0.95), ("max", 1.0))
    }


def measure(port: int, token: str) -> Row:
    def call(
        conn: HTTPConnection,
        path: str,
        payload: Row | None = None,
        key: str | None = None,
    ) -> Row:
        headers = {
            "Authorization": "Bearer " + token,
            "Content-Type": "application/json",
        }
        if key:
            headers["Idempotency-Key"] = key
        conn.request(
            "GET" if payload is None else "POST",
            path,
            None if payload is None else json.dumps(payload).encode(),
            headers,
        )
        r = conn.getresponse()
        data = r.read()
        if r.status != 200:
            raise RuntimeError(f"loopback probe HTTP {r.status}")
        return json.loads(data)

    spec = {"scenario": dinner(), "strategy": "dynamic"}
    setup = HTTPConnection("127.0.0.1", port, timeout=10)
    try:
        release = call(setup, BASE + "/releases", spec)
        rid = release["id"]
        if release["tasks"] != 7:
            raise RuntimeError("Unexpected fixture size")
    finally:
        setup.close()

    def phase(mode: str) -> Row:
        barrier = Barrier(CLIENTS + 1, timeout=10)

        def client(index: int) -> list[Row]:
            conn = HTTPConnection("127.0.0.1", port, timeout=15)
            rows = []
            try:
                barrier.wait()
                for round_id in range(ROUNDS):
                    begin = time.perf_counter()
                    if mode == "preview":
                        response = call(conn, BASE + "/preview", spec)
                        if (
                            response["quality"]["validated"] != release["tasks"]
                            or response["quality"]["gaps"]
                        ):
                            raise RuntimeError("inconsistent preview")
                        rows.append(
                            {
                                "elapsed_ms": round(
                                    1000 * (time.perf_counter() - begin), 3
                                )
                            }
                        )
                    else:
                        job = call(
                            conn,
                            BASE + "/runs",
                            {"release_id": rid, "candidate": "rule"},
                            f"local-{index}-{round_id}",
                        )
                        queued = time.perf_counter()
                        polls = 0
                        while job["status"] in ("queued", "running"):
                            if time.perf_counter() - begin > 20:
                                raise TimeoutError("job did not reach a terminal state")
                            time.sleep(0.025)
                            job = call(conn, BASE + "/runs/" + job["id"])
                            polls += 1
                        end = time.perf_counter()
                        if job["status"] != "completed":
                            raise RuntimeError("job failed")
                        report = job["report"]
                        metrics = report["metrics"]
                        if (
                            report["release_id"] != rid
                            or metrics["passed"] != release["tasks"]
                            or metrics["attempts"] != release["tasks"]
                            or metrics["failures"] != 0
                        ):
                            raise RuntimeError("inconsistent sealed result")
                        rows.append(
                            {
                                "enqueue_ms": round(1000 * (queued - begin), 3),
                                "elapsed_ms": round(1000 * (end - begin), 3),
                                "polls": polls,
                                "attempts": metrics["attempts"],
                                "verdict_hash": metrics["verdict_hash"],
                                "job": job["id"],
                            }
                        )
                return rows
            finally:
                conn.close()

        with ThreadPoolExecutor(max_workers=CLIENTS) as pool:
            workers = [pool.submit(client, i) for i in range(CLIENTS)]
            start = time.perf_counter()
            barrier.wait()
            samples = [row for future in workers for row in future.result(timeout=120)]
            wall = time.perf_counter() - start
        result = {
            "operations": len(samples),
            "errors": 0,
            "wall_seconds": round(wall, 6),
            "completed_per_second": round(len(samples) / wall, 3),
            "elapsed_ms": summary([r["elapsed_ms"] for r in samples]),
            "samples": samples,
        }
        if mode == "jobs":
            if (
                len({r["job"] for r in samples}) != len(samples)
                or len({r["verdict_hash"] for r in samples}) != 1
            ):
                raise RuntimeError("job collision or inconsistent verdict")
            result.update(
                enqueue_ms=summary([r["enqueue_ms"] for r in samples]),
                polls=sum(r["polls"] for r in samples),
                attempts=sum(r["attempts"] for r in samples),
            )
        return result

    data = {
        "measured_at": datetime.now(UTC).isoformat(),
        "python": platform.python_version(),
        "system": platform.system(),
        "profile": "synthetic dinner / closed loop / temporary SQLite WAL / one uvicorn process and one worker thread",
        "clients": CLIENTS,
        "iterations_each": ROUNDS,
        "poll_interval_ms": 25,
        "quantiles": "nearest rank",
        "release_digest": release["digest"],
        "tasks_per_job": release["tasks"],
        "preview": phase("preview"),
        "jobs": phase("jobs"),
    }
    audit = HTTPConnection("127.0.0.1", port, timeout=10)
    try:
        data["audit_valid"] = call(audit, BASE + "/audit/verify")["valid"]
        if not data["audit_valid"]:
            raise RuntimeError("audit verification failed")
    finally:
        audit.close()
    return data


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if args.output.exists():
        raise FileExistsError("Select an unused output path")
    with tempfile.TemporaryDirectory(prefix="dbe-load-") as tmp:
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        token = secrets.token_urlsafe(32)
        env = {
            "PATH": os.environ.get("PATH", ""),
            "LANG": "C.UTF-8",
            "DBE_SEED": "0",
            "DBE_WORKER": "1",
            "DBE_DATABASE": str(Path(tmp) / "probe.sqlite3"),
            "DBE_SIGNING_KEY": secrets.token_hex(32),
            "DBE_TOKENS": json.dumps({token: {"tenant": "probe", "role": "reviewer"}}),
        }
        server = subprocess.Popen(
            [
                sys.executable,
                "-m",
                "uvicorn",
                "dbe.api:app",
                "--host",
                "127.0.0.1",
                "--port",
                str(port),
                "--log-level",
                "error",
                "--no-access-log",
            ],
            env=env,
            cwd=Path(__file__).resolve().parents[1],
        )
        try:
            for _ in range(300):
                if server.poll() is not None:
                    raise RuntimeError("loopback process exited early")
                check = HTTPConnection("127.0.0.1", port, timeout=3)
                try:
                    check.request("GET", "/readyz")
                    if check.getresponse().status == 200:
                        break
                except OSError:
                    pass
                finally:
                    check.close()
                time.sleep(0.05)
            else:
                raise TimeoutError("loopback readiness")
            results = measure(port, token)
        finally:
            server.terminate()
            try:
                server.wait(timeout=8)
            except subprocess.TimeoutExpired:
                server.kill()
                server.wait()
    with args.output.open("x", encoding="utf-8") as f:
        json.dump(results, f, ensure_ascii=False, indent=2)
        f.write("\n")
    print(
        json.dumps(
            {
                phase: {k: v for k, v in results[phase].items() if k != "samples"}
                for phase in ("preview", "jobs")
            }
        )
    )


if __name__ == "__main__":
    main()
