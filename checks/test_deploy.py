"""Run the same HTTP contract against actual separate API and worker processes."""

from __future__ import annotations

import json
import os
import secrets
import socket
import subprocess
import sys
import time
from contextlib import ExitStack, contextmanager
from pathlib import Path

import pytest

from dbe.deploy_db import provision, verify_schema
from dbe.deploy_worker import check_tenants
from dbe.store import Conflict, Store
from probes.deploy import Trial, compose_env

PG = (
    os.getenv("DBE_TEST_POSTGRES")
    if os.getenv("DBE_DISPOSABLE_POSTGRES") == "1"
    else None
)


def test_tenants_and_fresh_configuration(monkeypatch):
    monkeypatch.setenv("DBE_WORKER_TENANTS", "lab,two")
    check_tenants(["two", "lab"])
    with pytest.raises(ValueError):
        check_tenants(["lab"])
    for bad in ("", "lab,", "lab,lab", "lab/other"):
        monkeypatch.setenv("DBE_WORKER_TENANTS", bad)
        with pytest.raises(ValueError):
            check_tenants(["lab"])
    monkeypatch.setenv("COMPOSE_PROJECT_NAME", "elsewhere")
    monkeypatch.setenv("DBE_DATABASE", "sensitive.example")
    monkeypatch.setenv("DBE_TOKENS", "do-not-use")
    env = compose_env()
    assert "COMPOSE_PROJECT_NAME" not in env and "DBE_DATABASE" not in env
    assert env["DBE_TOKENS"] != "do-not-use"
    assert (
        len(
            {env[k] for k in ("DBE_APP_PASSWORD", "DBE_PG_PASSWORD", "DBE_SIGNING_KEY")}
        )
        == 3
    )


def test_exact_schema_required(tmp_path):
    store = Store(str(tmp_path / "test.db"), secrets.token_bytes(32))
    store.migrate()
    verify_schema(store)
    with store.transaction("test", True) as tx:
        tx.execute("INSERT INTO migrations VALUES (?,?)", "future", "zzz")
    with pytest.raises(Conflict):
        verify_schema(store)
    with store.transaction("test", True) as tx:
        tx.execute("DELETE FROM migrations WHERE version=?", "future")
        tx.execute("UPDATE migrations SET digest='changed'")
    with pytest.raises(Conflict):
        verify_schema(store)


@contextmanager
def service(env, *args):
    with subprocess.Popen([sys.executable, "-m", *args], env=env) as proc:
        try:
            yield proc
        finally:
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=12)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait()
                    raise
        assert proc.returncode in (0, -15)


def postgres_instance(password, source=None, backup=None):
    import psycopg
    from psycopg import sql
    from psycopg.conninfo import conninfo_to_dict

    info = conninfo_to_dict(PG)
    db = "deploy_" + secrets.token_hex(8)
    with psycopg.connect(PG, autocommit=True) as conn:
        conn.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(db)))
    if source is not None:
        from checks.pg_integration import binaries

        # Restore into a different empty database. The temporary cluster owns
        # both databases and its application role already exists after phase 1.
        pg_env = {
            **os.environ,
            "PGPASSWORD": info["password"],
            "PGHOST": info["host"],
            "PGPORT": info["port"],
            "PGUSER": info["user"],
        }
        original = conninfo_to_dict(source)["dbname"]
        assert original != db and original.startswith("deploy_")
        subprocess.run(
            [binaries() / "pg_dump", "-Fc", "-f", backup, original],
            env=pg_env,
            check=True,
            timeout=30,
        )
        subprocess.run(
            [binaries() / "pg_restore", "--exit-on-error", "-d", db, backup],
            env=pg_env,
            check=True,
            timeout=30,
        )
    authority = f"{info['host']}:{info['port']}/{db}"
    admin = f"postgresql://{info['user']}:{info['password']}@{authority}"
    provision(admin, password)
    provision(admin, password)
    app = f"postgresql://dbe_app:{password}@{authority}"
    with psycopg.connect(app) as conn:
        assert (
            conn.execute(
                """SELECT rolsuper,rolcreaterole,rolcreatedb,
            has_schema_privilege('public', 'CREATE'),
            has_table_privilege('migrations', 'UPDATE'),
            has_table_privilege('audit', 'DELETE')
            FROM pg_roles WHERE rolname=current_user"""
            ).fetchone()
            == (False,) * 6
        )
    return app


@pytest.mark.parametrize("backend", ["sqlite"] + (["postgres"] if PG else []))
def test_deploy_real_processes(backend: str, tmp_path: Path):
    env = compose_env()
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    password = env.pop("DBE_APP_PASSWORD")
    database = (
        postgres_instance(password)
        if backend == "postgres"
        else str(tmp_path / "deploy.db")
    )
    env.update(
        DBE_DATABASE=database,
        DBE_MIGRATIONS="verify",
        DBE_WORKER="0",
        TMPDIR=str(tmp_path),
    )
    env.pop("DBE_PG_PASSWORD")
    worker_env = {k: v for k, v in env.items() if k != "DBE_TOKENS"}
    trial = Trial(port, next(iter(json.loads(env["DBE_TOKENS"]))))
    for cycle in range(2):
        if cycle == 1 and backend == "postgres":
            restored = postgres_instance(password, database, tmp_path / "trial.dump")
            env["DBE_DATABASE"] = worker_env["DBE_DATABASE"] = restored
        with ExitStack() as stack:
            api = stack.enter_context(
                service(
                    env,
                    "uvicorn",
                    "dbe.api:app",
                    "--host",
                    "127.0.0.1",
                    "--port",
                    str(port),
                    "--no-access-log",
                )
            )
            trial.ready()
            assert api.poll() is None
            if cycle == 0:
                trial.submit()
            worker = stack.enter_context(service(worker_env, "dbe.deploy_worker"))
            end = time.monotonic() + 25
            while subprocess.run(
                [sys.executable, "-m", "dbe.deploy_worker", "--healthcheck"],
                env=worker_env,
            ).returncode:
                assert worker.poll() is None and time.monotonic() < end
                time.sleep(0.25)
            if cycle == 0:
                trial.complete()
            else:
                summary = trial.verify()
                assert summary["rule_passed"] == 7 and summary["mutant_passed"] == 6
    assert not (tmp_path / "dbe-worker-ready").exists()
