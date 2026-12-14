"""Disposable Compose deployment, PostgreSQL backup/restore and HTTP smoke test."""

from __future__ import annotations

import argparse
import json
import os
import secrets
import subprocess
import time
from http.client import HTTPConnection, HTTPException
from pathlib import Path
from typing import Any

from dbe.scenarios import dinner

ROOT = Path(__file__).resolve().parents[1]


def compose_env() -> dict[str, str]:
    # Ignore ambient profiles, credentials and application configuration.
    env = {
        k: v for k, v in os.environ.items() if not k.startswith(("COMPOSE_", "DBE_"))
    }
    token = secrets.token_hex(32)
    env.update(
        DBE_TOKENS=json.dumps({token: {"role": "admin", "tenant": "lab"}}),
        DBE_PG_PASSWORD=secrets.token_hex(32),
        DBE_APP_PASSWORD=secrets.token_hex(32),
        DBE_SIGNING_KEY=secrets.token_hex(32),
        DBE_WORKER_TENANTS="lab",
        DBE_SEED="0",
        DBE_PORT="",
    )
    return env


def require(condition: bool, message: str) -> None:
    if not condition:
        raise RuntimeError(message)


class Trial:
    """Synthetic E02, first queued without a consumer, then graded twice across restart."""

    def __init__(self, port: int, token: str):
        self.port = port
        self.token = token
        self.key = secrets.token_hex(16)
        self.request: dict[str, str] = {}
        self.job = ""
        self.report: dict[str, Any] = {}
        self.audit: list[dict[str, Any]] = []

    def call(
        self, path: str, body: dict[str, Any] | None = None, key: str | None = None
    ) -> Any:
        conn = HTTPConnection("127.0.0.1", self.port, timeout=10)
        headers = {
            "Authorization": "Bearer " + self.token,
            "Content-Type": "application/json",
        }
        if key:
            headers["Idempotency-Key"] = key
        try:
            conn.request(
                "POST" if body is not None else "GET",
                path if path == "/readyz" else "/api/v1" + path,
                json.dumps(body).encode() if body is not None else None,
                headers,
            )
            response = conn.getresponse()
            require(
                response.status == 200, f"unexpected HTTP {response.status} at {path}"
            )
            return json.loads(response.read())
        finally:
            conn.close()

    def ready(self) -> None:
        end = time.monotonic() + 40
        while time.monotonic() < end:
            try:
                if self.call("/readyz").get("status") == "ready":
                    return
            except (OSError, HTTPException):
                pass
            time.sleep(0.25)
        raise TimeoutError("API did not start")

    def submit(self) -> None:
        require(not self.call("/runs"), "expected an unseeded temporary deployment")
        release = self.call("/releases", {"scenario": dinner(transient=True)})
        require(release["tasks"] == 7, "unexpected transient release")
        self.request = {"release_id": release["id"], "candidate": "rule"}
        run = self.call("/runs", self.request, self.key)
        self.job = run["id"]
        require(self.call("/runs", self.request, self.key) == run, "duplicate enqueue")
        queue = self.call("/runs")
        require(
            len(queue) == 1 and queue[0]["status"] == "queued",
            "expected work held for a separate process",
        )

    def result(self, job: str, expected: int) -> dict[str, Any]:
        path = "/runs/" + job
        end = time.monotonic() + 45
        while time.monotonic() < end:
            run = self.call(path)
            if run["status"] == "completed":
                report = run["report"]
                metrics = report["metrics"]
                require(
                    run["progress"]
                    == run["total"]
                    == metrics["calls"]
                    == metrics["total"]
                    == 7,
                    "wrong task/attempt count",
                )
                require(
                    metrics["passed"] == expected and metrics["failures"] == 0,
                    "unexpected grading or transport failure",
                )
                require(
                    self.call(path + "/checkpoints") == report["rows"],
                    "checkpoint mismatch",
                )
                return report
            require(run["status"] in {"queued", "running"}, "worker did not complete")
            time.sleep(0.25)
        raise TimeoutError("worker did not consume the queue")

    def complete(self) -> None:
        self.report = self.result(self.job, 7)
        require(self.call("/audit/verify")["valid"], "invalid initial audit chain")
        self.audit = self.call("/audit")
        require(bool(self.audit), "missing initial audit events")

    def verify(self) -> dict[str, Any]:
        require(self.result(self.job, 7) == self.report, "restored report changed")
        require(self.call("/audit") == self.audit, "restored audit chain changed")
        require(
            self.call("/runs", self.request, self.key)["id"] == self.job,
            "idempotency lost on restore",
        )
        require(
            self.call("/runs/" + self.job + "/replay", {}) == self.report,
            "offline regrade changed report",
        )
        mutant = self.call("/runs", {**self.request, "candidate": "miss_partial"})
        report = self.result(mutant["id"], 6)
        missed = [
            row["at"][11:16] for row in report["rows"] if not row["verdict"]["passed"]
        ]
        require(missed == ["09:23"], "wrong transient witness")
        require(len(self.call("/runs")) == 2, "unexpected extra job")
        require(self.call("/audit/verify")["valid"], "invalid final audit chain")
        return {
            "synthetic": True,
            "release_digest": self.report["release_digest"],
            "rule_passed": self.report["metrics"]["passed"],
            "mutant_passed": report["metrics"]["passed"],
            "items_per_run": 7,
            "missed": missed,
            "audit_valid": True,
            "restored_report_identical": True,
            "replay_identical": True,
            "jobs": 2,
        }


def deploy() -> dict[str, Any]:
    env = compose_env()
    project = "dbe-smoke-" + secrets.token_hex(10)

    def compose(*args: str) -> str:
        output = subprocess.run(
            [
                "docker",
                "compose",
                "-p",
                project,
                "--env-file",
                os.devnull,
                "-f",
                str(ROOT / "compose.yaml"),
                *args,
            ],
            env=env,
            cwd=ROOT,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            timeout=540,
        )
        if output.returncode:
            # No service logs, interpolated settings or request bodies in CI output.
            raise RuntimeError(
                f"Compose {args[0]} failed ({output.returncode}) in {project}"
            )
        return output.stdout.strip()

    def port() -> int:
        endpoint = compose("port", "control", "8000").splitlines()[-1]
        host, _, number = endpoint.rpartition(":")
        require(
            host == "127.0.0.1" and 0 < int(number) < 65536,
            "expected loopback listener",
        )
        return int(number)

    wait = ["--wait", "--wait-timeout", "120"]
    compose("config", "--quiet")
    try:
        print("Starting isolated database, migration and API", flush=True)
        compose("up", "--build", *wait, "control")
        trial = Trial(port(), next(iter(json.loads(env["DBE_TOKENS"]))))
        trial.ready()
        trial.submit()
        print("Starting worker for queued run", flush=True)
        compose("up", "--build", "--no-deps", *wait, "worker")
        trial.complete()
        print("Restoring logical PostgreSQL backup into an empty database", flush=True)
        compose("stop", "worker", "control")
        compose(
            "exec",
            "-T",
            "postgres",
            "sh",
            "-ec",
            """
            umask 077
            tmp=$(mktemp -d)
            trap 'rm -f "$tmp/backup"; rmdir "$tmp"' EXIT
            pg_dump -U dbe -Fc -f "$tmp/backup" dbe
            createdb -U dbe dbe_restored
            pg_restore -U dbe --exit-on-error -d dbe_restored "$tmp/backup"
        """,
        )
        compose("down")
        env["DBE_DB_NAME"] = "dbe_restored"
        print("Recreating services on restored database and regrading", flush=True)
        compose("up", "--no-build", *wait)
        compose(
            "exec",
            "-T",
            "control",
            "python",
            "-c",
            "import os, psycopg, sys; "
            "db = psycopg.connect(os.environ['DBE_DATABASE']); "
            "sys.exit(db.execute('SELECT current_database()').fetchone() != ('dbe_restored',))",
        )
        trial.port = port()
        trial.ready()
        return {
            **trial.verify(),
            "backend": "postgres",
            "deployment": "compose",
            "restore": "pg_dump to separate database on same cluster",
            "compose_version": compose("version", "--short"),
        }
    finally:
        compose("down", "--volumes", "--rmi", "local")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    if args.output and args.output.exists():
        raise SystemExit("choose a fresh output path")
    result = json.dumps(deploy(), indent=2, sort_keys=True)
    if args.output:
        args.output.parent.mkdir(exist_ok=True, parents=True)
        with args.output.open("x", encoding="utf8") as out:
            print(result, file=out)
    print(result)


if __name__ == "__main__":
    main()
