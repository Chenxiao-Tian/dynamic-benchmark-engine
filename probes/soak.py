"""Closed-loop multi-tenant trial. Disposable local PostgreSQL and synthetic SUT only."""

from __future__ import annotations

import argparse
import json
import math
import os
import secrets
import socket
import subprocess
import sys
import tempfile
import time
from collections import Counter
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, contextmanager
from pathlib import Path
from typing import Any

from checks.pg_integration import binaries
from dbe.deploy_db import provision
from dbe.scenarios import dinner
from dbe.store import Store
from probes.deploy import Trial, require
from probes.restore_drill import _cluster

Row = dict[str, Any]


@contextmanager
def service(
    root: Path, env: dict[str, str], *command: str
) -> Iterator[subprocess.Popen[bytes]]:
    root.mkdir()
    env = {**env, "TMPDIR": str(root)}
    p = subprocess.Popen([sys.executable, "-m", *command], env=env)
    try:
        yield p
    finally:
        p.terminate()
        try:
            p.wait(timeout=20)
        except subprocess.TimeoutExpired:
            p.kill()
            p.wait()
            raise
        require(p.returncode in (0, -15), "service failed")


def stats(latencies: list[float]) -> Row:
    require(bool(latencies), "empty measurement")
    ordered = sorted(latencies)
    return {
        name: round(1000 * ordered[math.ceil(q * len(ordered)) - 1], 2)
        for name, q in (("p50", 0.5), ("p95", 0.95), ("p99", 0.99), ("max", 1))
    }


def run(seconds: int, tenants: int, clients: int, workers: int) -> Row:
    require(
        1 <= tenants <= clients <= 32 and 1 <= workers <= 8 and 1 <= seconds <= 86400,
        "invalid trial bounds",
    )
    with tempfile.TemporaryDirectory(prefix="dbe-soak-") as tmp, ExitStack() as stack:
        root = Path(tmp)
        (uri, _) = stack.enter_context(_cluster(root / "pg", binaries()))
        password = secrets.token_hex(32)
        provision(uri, password)
        runtime_uri = "postgresql://dbe_app:" + password + "@" + uri.split("@")[1]
        key = secrets.token_hex(32)
        store = Store(runtime_uri, key.encode())
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        ids = [f"trial{i}" for i in range(tenants)]
        tokens = [secrets.token_hex(32) for _ in ids]
        accounts = {
            k: {"tenant": v, "role": "reviewer"}
            for k, v in zip(tokens, ids, strict=True)
        }
        env = {
            "PATH": os.environ.get("PATH", ""),
            "LANG": "C.UTF-8",
            "DBE_DATABASE": runtime_uri,
            "DBE_SIGNING_KEY": key,
            "DBE_MIGRATIONS": "verify",
            "DBE_WORKER_TENANTS": ",".join(ids),
        }
        server = stack.enter_context(
            service(
                root / "api",
                {
                    **env,
                    "DBE_TOKENS": json.dumps(accounts),
                    "DBE_SEED": "0",
                    "DBE_WORKER": "0",
                    "DBE_RPM": "60000",
                },
                "uvicorn",
                "dbe.api:app",
                "--host",
                "127.0.0.1",
                "--port",
                str(port),
                "--no-access-log",
                "--log-level",
                "error",
            )
        )
        api = [Trial(port, token) for token in tokens]
        api[0].ready()
        releases = [
            a.call(
                "/releases",
                {
                    "scenario": dict(dinner(transient=True), id=tenant),
                    "strategy": "reserved",
                    "quota": 7,
                },
            )["id"]
            for tenant, a in zip(ids, api, strict=True)
        ]
        pool = [
            stack.enter_context(service(root / f"worker{i}", env, "dbe.deploy_worker"))
            for i in range(workers)
        ]
        warm = time.monotonic()
        while not all(
            (root / f"worker{i}" / "dbe-worker-ready").is_file() for i in range(workers)
        ):
            require(
                all(p.poll() is None for p in pool) and time.monotonic() - warm < 45,
                "worker startup failed",
            )
            time.sleep(0.1)
        start = time.monotonic()
        deadline = start + seconds

        def submit(index: int) -> list[Row]:
            j = index % tenants
            a = api[j]
            rows = []
            while not rows or time.monotonic() < deadline:
                begin = time.monotonic()
                body = {"release_id": releases[j], "candidate": "rule"}
                ticket = f"{index}-{len(rows)}"
                job = a.call("/runs", body, ticket)
                enqueue = time.monotonic() - begin
                require(a.call("/runs", body, ticket) == job, "duplicate job")
                path = "/runs/" + job["id"]
                while job["status"] in ("queued", "running"):
                    require(time.monotonic() - begin < 60, "queue timeout")
                    time.sleep(0.08)
                    job = a.call(path)
                wall = time.monotonic() - begin
                require(job["status"] == "completed", "non-completion")
                report = job["report"]
                metrics = report["metrics"]
                require(
                    report["release_id"] == releases[j]
                    and metrics["passed"]
                    == metrics["attempts"]
                    == metrics["calls"]
                    == metrics["total"]
                    == 7
                    and not metrics["failures"],
                    "inconsistent result",
                )
                if len(rows) % 10 == 0:
                    require(a.call(path + "/replay", {}) == report, "replay mismatch")
                rows.append(
                    dict(tenant=j, job=job["id"], elapsed=wall, enqueue=enqueue)
                )
            return rows

        with ThreadPoolExecutor(max_workers=clients) as executor:
            batches = list(executor.map(submit, range(clients)))
        elapsed = time.monotonic() - start
        require(all(p.poll() is None for p in [server, *pool]), "service exited")
        rows = [r for batch in batches for r in batch]
        require(len(set(r["job"] for r in rows)) == len(rows), "reused job")
        counts = Counter(r["tenant"] for r in rows)
        by_tenant = []
        for j, tenant in enumerate(ids):
            require(api[j].call("/audit/verify")["valid"], "invalid audit")
            with store.transaction(tenant) as tx:
                n = counts[j]
                require(
                    tx.all(
                        "SELECT status,count(*) AS n FROM jobs WHERE tenant=? GROUP BY status",
                        tenant,
                    )
                    == [{"status": "completed", "n": n}],
                    "queue mismatch",
                )
                require(
                    tx.one(
                        "SELECT count(*) AS n FROM checkpoints WHERE tenant=?", tenant
                    )
                    == {"n": 7 * n},
                    "wrong checkpoint count",
                )
                by_tenant.append(
                    {
                        "jobs": n,
                        "latency_ms": stats(
                            [r["elapsed"] for r in rows if r["tenant"] == j]
                        ),
                    }
                )
        return dict(
            profile="local PostgreSQL / one API / separate worker processes / synthetic E02 / reserved-7",
            requested_seconds=seconds,
            wall_seconds=round(elapsed, 3),
            tenants=tenants,
            clients=clients,
            workers=workers,
            jobs=len(rows),
            attempts=len(rows) * 7,
            replays=sum((len(b) + 9) // 10 for b in batches),
            idempotent_retries=len(rows),
            errors=0,
            audits_valid=tenants,
            by_tenant=by_tenant,
            jobs_per_second=round(len(rows) / elapsed, 3),
            enqueue_ms=stats([r["enqueue"] for r in rows]),
            latency_ms=stats([r["elapsed"] for r in rows]),
            poll_ms=80,
            rpm_per_tenant=60000,
        )


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--seconds", type=int, default=60)
    p.add_argument("--tenants", type=int, default=3)
    p.add_argument("--clients", type=int, default=6)
    p.add_argument("--workers", type=int, default=2)
    p.add_argument("--output", type=Path, required=True)
    args = p.parse_args()
    if args.output.exists():
        raise FileExistsError("choose an unused output")
    result = run(args.seconds, args.tenants, args.clients, args.workers)
    args.output.parent.mkdir(exist_ok=True, parents=True)
    with args.output.open("x") as f:
        print(json.dumps(result, indent=2), file=f)
    print(json.dumps(result))


if __name__ == "__main__":
    main()
