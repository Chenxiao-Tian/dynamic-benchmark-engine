"""Bounded, local-only service drill. No user database, no real orders or tokens."""

import argparse
import json
import os
import secrets
import socket
import sqlite3
import subprocess
import sys
import tempfile
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from math import ceil
from pathlib import Path
from threading import Lock

import httpx


@contextmanager
def _host(location, token, key):
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    env = dict(
        os.environ,
        R34_DATABASE=location,
        R34_SIGNING_KEY=key,
        DBE_TOKENS=json.dumps({token: dict(role="admin", tenant="drill")}),
        DBE_RPM="10000",
    )
    cmd = [
        sys.executable,
        "-m",
        "uvicorn",
        "dbe.r34_service:app",
        "--host",
        "127.0.0.1",
        "--port",
        str(port),
        "--no-proxy-headers",
        "--no-access-log",
        "--log-level",
        "error",
    ]
    p = subprocess.Popen(cmd, env=env)
    try:
        with httpx.Client(
            base_url=f"http://127.0.0.1:{port}",
            timeout=20,
            trust_env=False,
            headers={"Authorization": "Bearer " + token},
        ) as client:
            for _ in range(200):
                if p.poll() is not None:
                    raise RuntimeError("local service exited")
                try:
                    if client.get("/readyz").status_code == 200:
                        break
                except httpx.ConnectError:
                    pass
                time.sleep(0.05)
            else:
                raise RuntimeError("local service not ready")
            yield client
    finally:
        p.terminate()
        try:
            p.wait(10)
        except subprocess.TimeoutExpired:
            p.kill()
            p.wait()


def run(pg=False):
    token, key = secrets.token_hex(32), secrets.token_hex(32)
    results = Counter()
    durations = []
    mutex = Lock()
    if pg and not (
        os.getenv("DBE_DISPOSABLE_POSTGRES") == "1" and os.getenv("DBE_TEST_POSTGRES")
    ):
        raise ValueError("dedicated disposable PG database required")
    with tempfile.TemporaryDirectory() as folder:
        db = (
            os.environ["DBE_TEST_POSTGRES"]
            if pg
            else str(Path(folder) / "demo.sqlite3")
        )
        with _host(db, token, key) as client:

            def write(path, data, nonce, allowed=(200,)):
                start = time.monotonic()
                r = client.post(
                    "/api/r34/" + path, json=data, headers={"Idempotency-Key": nonce}
                )
                with mutex:
                    durations.append((time.monotonic() - start) * 1000)
                    results[str(r.status_code)] += 1
                if r.status_code not in allowed:
                    raise AssertionError(("unexpected response", r.status_code))
                return r.status_code, r.json()

            def lifecycle(i):
                nonce = f"create-order-{i}"
                _, ref = write("demo/dispatch", {}, nonce)
                route = "orders/" + ref["order"]
                for version, op in enumerate(
                    [
                        "next",
                        "next",
                        "queue-demo",
                        "next",
                        "next",
                        "queue-demo",
                        "verify",
                    ],
                    1,
                ):
                    _, receipt = write(
                        route + "/" + op,
                        dict(revision=version),
                        nonce + "-" + str(version),
                    )
                    if version == 4 and receipt["queue_status"] != "invalidated":
                        raise AssertionError("old queue survived revocation")
                if receipt["queue_status"] != "verified":
                    raise AssertionError("new candidate not verified")
                return ref

            with ThreadPoolExecutor(max_workers=8) as pool:
                batch = list(pool.map(lifecycle, range(24)))
                # Eight writers race for the same revision. Exactly one wins.
                shared = "orders/" + batch[0]["order"] + "/next"

                def compete(i):
                    return write(shared, {"revision": 8}, f"compete-{i}", (200, 409))[0]

                if sorted(pool.map(compete, range(8))) != [200] + [409] * 7:
                    raise AssertionError("revision conflict check failed")

                # Eight callers repeat a successful transaction. Same sealed receipt.
                def retry(i):
                    return write("demo/dispatch", {}, "create-order-0")[1]

                if not all(x == batch[0] for x in pool.map(retry, range(8))):
                    raise AssertionError("duplicate receipt mismatch")
            if not pg:
                dest = str(Path(folder) / "copy.sqlite3")
                src, target = sqlite3.connect(db), sqlite3.connect(dest)
                try:
                    src.backup(target)
                    if target.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
                        raise AssertionError("backup integrity failed")
                finally:
                    src.close()
                    target.close()
                db = dest
        with _host(db, token, key) as client:
            for i, ref in enumerate(batch):
                view = (
                    client.get("/api/r34/orders/" + ref["order"])
                    .raise_for_status()
                    .json()
                )
                want = 9 if i == 0 else 8
                if (
                    view["revision"] != want
                    or len(view["history"]) != want
                    or (i and view["queue"]["status"] != "verified")
                ):
                    raise AssertionError("restart mismatch")
    durations.sort()
    return dict(
        backend="postgresql" if pg else "sqlite",
        workers=8,
        orders=24,
        writes=len(durations),
        responses=dict(results),
        duplicate_retries=8,
        racing_writers=8,
        verified_after_restart=len(batch),
        sqlite_backup_restored=not pg,
        local_write_ms={
            str(p): round(durations[ceil(len(durations) * p / 100) - 1], 2)
            for p in (50, 95, 99)
        },
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--disposable-postgres", action="store_true")
    print(
        json.dumps(
            run(parser.parse_args().disposable_postgres), indent=2, sort_keys=True
        )
    )
