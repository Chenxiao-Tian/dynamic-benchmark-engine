"""Restore two synthetic snapshots and reject the older one under the latest witness."""

from __future__ import annotations

import argparse
import os
import secrets
import socket
import sqlite3
import subprocess
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any
from unittest.mock import patch

from dbe import anchor, engine, grants, ops, runtime
from dbe.scenarios import dinner
from dbe.store import Store, encode
from dbe.worker import process

Backup = Callable[[str], None]
Restore = Callable[[str], Store]


@contextmanager
def _cluster(root: Path, binary: Path) -> Iterator[tuple[str, dict[str, str]]]:
    """Fresh loopback cluster. No inherited DSN or existing data."""
    root.mkdir(mode=0o700)
    data = root / "data"
    password = secrets.token_hex(32)
    pwfile = root / "password"
    pwfile.write_text(password)
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    env = {
        **{
            k: os.environ[k]
            for k in ("LANG", "PATH", "LD_LIBRARY_PATH")
            if k in os.environ
        },
        "PGUSER": "postgres",
        "PGHOST": "127.0.0.1",
        "PGPORT": str(port),
        "PGPASSWORD": password,
    }
    subprocess.run(
        [
            binary / "initdb",
            "-D",
            data,
            "-U",
            "postgres",
            "-A",
            "scram-sha-256",
            "--pwfile",
            pwfile,
            "-E",
            "UTF8",
            "--locale",
            "C",
        ],
        env=env,
        check=True,
        stdout=subprocess.DEVNULL,
        timeout=60,
    )
    pwfile.unlink()
    ctl: list[Path | str] = [binary / "pg_ctl", "-D", data, "-w", "-t", "30"]
    subprocess.run(
        [
            *ctl,
            "-l",
            root / "server.log",
            "-o",
            f"-h 127.0.0.1 -p {port} -c unix_socket_directories=''",
            "start",
        ],
        env=env,
        check=True,
        stdout=subprocess.DEVNULL,
    )
    try:
        yield (
            f"postgresql://postgres:{password}@127.0.0.1:{port}/postgres",
            env,
        )
    finally:
        subprocess.run(
            [*ctl, "-m", "fast", "stop"], env=env, check=True, stdout=subprocess.DEVNULL
        )


@contextmanager
def _backend(
    root: Path, key: bytes, postgres: bool
) -> Iterator[tuple[Store, Backup, Restore, str]]:
    if not postgres:
        source = root / "source.sqlite3"

        def restore(name: str) -> Store:
            path = root / (name + ".sqlite3")
            ops.restore(path, root / name)
            return Store(str(path), key)

        yield (
            Store(str(source), key),
            lambda n: ops.backup(source, root / n),
            restore,
            sqlite3.sqlite_version,
        )
        return

    from checks.pg_integration import binaries

    binary = binaries()
    version = subprocess.check_output(
        [binary / "postgres", "--version"], text=True
    ).strip()
    with (
        _cluster(root / "primary", binary) as (uri, primary),
        _cluster(root / "restore", binary) as (dest, target),
    ):

        def pg_backup(name: str) -> None:
            subprocess.run(
                [binary / "pg_dump", "-w", "-Fc", "--file", root / name, "postgres"],
                env=primary,
                check=True,
                timeout=60,
            )

        def pg_restore(name: str) -> Store:
            subprocess.run(
                [binary / "createdb", "-w", name], env=target, check=True, timeout=30
            )
            subprocess.run(
                [
                    binary / "pg_restore",
                    "-w",
                    "--no-owner",
                    "--no-privileges",
                    "--exit-on-error",
                    "--single-transaction",
                    "--dbname",
                    name,
                    root / name,
                ],
                env=target,
                check=True,
                timeout=60,
            )
            return Store(dest.removesuffix("postgres") + name, key)

        yield Store(uri, key), pg_backup, pg_restore, version


def drill(*, postgres: bool) -> dict[str, Any]:
    key = secrets.token_hex(32)
    tenant = "synthetic"
    with (
        TemporaryDirectory(prefix="dbe-dr-", dir="/tmp") as temp,
        patch.dict(
            os.environ,
            {
                k: v
                for k, v in os.environ.items()
                if k == "PG_BINDIR" or not k.startswith(("PG", "DBE_"))
            },
            clear=True,
            DBE_SIGNING_KEY=key,
        ),
    ):
        root = Path(temp)
        private = root / "witness.key"
        public = anchor.keygen(private)
        with _backend(root, key.encode(), postgres) as (
            store,
            backup,
            restore,
            version,
        ):
            store.migrate()
            release = engine.sign(engine.build(dinner()), store.key(tenant))
            with store.transaction(tenant, True) as tx:
                tx.publish(release, "dynamic", True)
                tx.save(dict(dinner(), id="stopped"))
                migrations = tx.all("SELECT * FROM migrations ORDER BY version")
            first, final = root / "first.json", root / "final.json"
            pin = anchor.create(store, tenant, private, public, first, previous=None)
            backup("prior")
            with store.transaction(tenant, True) as tx:
                held = grants.stop(tx, "stopped", grants.Stop(reason="withdrawn"))
                job = tx.enqueue(release["id"], "rule", "rule")["id"]
            if not process(store, tenant, "drill"):
                raise RuntimeError("no work claimed")
            with store.transaction(tenant) as tx:
                original = tx.job(job)["report"]
                if not original or original["metrics"]["passed"] != 7:
                    raise RuntimeError("unexpected synthetic control")
            latest = anchor.create(
                store, tenant, private, public, final, previous=(first, pin)
            )
            backup("current_copy")
            old = restore("prior")
            old_seq = anchor.verify(old, tenant, public, first, pin)
            try:
                anchor.verify(old, tenant, public, final, latest)
            except ValueError as exc:
                if str(exc) != "audit rollback":
                    raise
            else:
                raise RuntimeError("older backup accepted under latest witness")
            start = time.monotonic()
            with patch.object(
                runtime, "invoke", side_effect=RuntimeError("unexpected dispatch")
            ) as invoke:
                recovered = restore("current_copy")
                current = anchor.verify(recovered, tenant, public, final, latest)
                with recovered.transaction(tenant) as tx:
                    if grants.status(tx, held["scope"]) != held:
                        raise RuntimeError("processing stop changed")
                    try:
                        grants.enforce(tx, "stopped")
                    except LookupError:
                        pass
                    else:
                        raise RuntimeError("processing resumed after recovery")
                    grants.job_scope(tx, job)
                    report = tx.job(job)["report"]
                    if (
                        tx.all("SELECT * FROM migrations ORDER BY version")
                        != migrations
                        or report != original
                        or tx.checkpoints(job) != report["rows"]
                        or engine.replay(report, tx.release(release["id"]), tx.key)
                        != original
                        or invoke.call_count
                    ):
                        raise RuntimeError("recovered state mismatch")
            return {
                "backend": "postgresql" if postgres else "sqlite",
                "version": version,
                "old_seq": old_seq,
                "current_seq": current,
                "rollback_refused": True,
                "processing_stop_preserved": True,
                "regraded": len(report["rows"]),
                "extra_calls": invoke.call_count,
                "restore_and_verify_ms": round((time.monotonic() - start) * 1000, 2),
            }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--postgres",
        action="store_true",
        help="also test two disposable PostgreSQL clusters",
    )
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    results = [drill(postgres=False)]
    if args.postgres:
        results.append(drill(postgres=True))
    summary = encode({"scope": "single-host synthetic restore", "results": results})
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        with args.output.open("x", encoding="utf-8") as stream:
            stream.write(summary + "\n")
    print(summary)


if __name__ == "__main__":
    main()
