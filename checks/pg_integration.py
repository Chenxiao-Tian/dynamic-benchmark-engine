"""Launch disposable loopback PostgreSQL, run control checks and stop it.

Use unprivileged PostgreSQL server binaries on PATH or point PG_BINDIR to them.
An optional pgserver installation can supply the binaries on supported systems.
"""

from __future__ import annotations

import importlib.util
import os
import secrets
import shutil
import socket
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory


def binaries() -> Path:
    if os.getenv("PG_BINDIR"):
        return Path(os.environ["PG_BINDIR"])
    binary = shutil.which("pg_ctl")
    if binary:
        return Path(binary).parent
    spec = importlib.util.find_spec("pgserver")
    if spec and spec.origin:
        return Path(spec.origin).parent / "pginstall" / "bin"
    raise SystemExit(
        "Set PG_BINDIR for a PostgreSQL installation or install optional pgserver."
    )


def main() -> int:
    binary = binaries()
    if hasattr(os, "geteuid") and os.geteuid() == 0:
        raise SystemExit("Run PostgreSQL as an unprivileged user")
    with TemporaryDirectory(prefix="dbe-pg-") as tmp:
        secret = Path(tmp) / "pw"
        password = secrets.token_urlsafe(32)
        secret.write_text(password, encoding="utf-8")
        path = Path(tmp) / "data"
        subprocess.run(
            [
                binary / "initdb",
                "-D",
                path,
                "-U",
                "postgres",
                "-A",
                "scram-sha-256",
                "--pwfile",
                secret,
                "-E",
                "UTF8",
                "--locale",
                "C",
            ],
            check=True,
            stdout=subprocess.DEVNULL,
        )
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        ctl: list[Path | str] = [binary / "pg_ctl", "-D", path]
        subprocess.run([binary / "postgres", "--version"], check=True)
        subprocess.run(
            [
                *ctl,
                "-l",
                Path(tmp) / "db.log",
                "-o",
                f"-h 127.0.0.1 -p {port} -c unix_socket_directories=''",
                "start",
            ],
            check=True,
        )
        try:
            # Pass credentials via environment only. The server is never reachable off host.
            uri = f"postgresql://postgres:{password}@127.0.0.1:{port}/postgres"
            suites = [
                "checks/test_api.py",
                "checks/test_recovery.py",
                "checks/test_deploy.py",
                "checks/test_grants.py",
                "checks/test_anchor.py",
            ]
            return subprocess.run(
                [
                    sys.executable,
                    "-m",
                    "pytest",
                    "-v",
                    *suites,
                ],
                env={
                    **os.environ,
                    "DBE_TEST_POSTGRES": uri,
                    "DBE_DISPOSABLE_POSTGRES": "1",
                },
                check=False,
            ).returncode
        finally:
            subprocess.run([*ctl, "-m", "fast", "stop"], check=True)


if __name__ == "__main__":
    raise SystemExit(main())
