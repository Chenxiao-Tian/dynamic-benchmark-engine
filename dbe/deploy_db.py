"""One-shot PostgreSQL migrations for a dedicated DBE database."""

from __future__ import annotations

import os
import re
import secrets
from pathlib import Path

from .store import Conflict, Store, digest


def verify_schema(store: Store) -> None:
    """Reject a missing, edited or newer migration without attempting any DDL."""
    expected = {
        f.stem: digest(f.read_text("utf-8"))
        for f in Path(__file__).with_name("migrations").glob("*.sql")
    }
    with store.transaction("__migrations__") as tx:
        actual = {
            r["version"]: r["digest"]
            for r in tx.all("SELECT version,digest FROM migrations")
        }
    if not expected or actual != expected:
        raise Conflict("database migrations do not match this build")


def provision(admin_uri: str, password: str) -> None:
    """Only for a DBE-owned, single-purpose cluster. Never reset an existing login."""
    import psycopg
    from psycopg import sql

    if not admin_uri.startswith("postgresql://") or not re.fullmatch(
        r"[a-f0-9]{64}", password
    ):
        raise ValueError(
            "expected PostgreSQL and a fresh 32-byte lowercase hex application password"
        )
    # No access to release signing material in the migration service.
    admin = Store(admin_uri, secrets.token_bytes(32))
    admin.migrate()
    verify_schema(admin)
    with psycopg.connect(admin_uri, connect_timeout=5) as conn:
        role = conn.execute("""
            SELECT rolsuper OR rolcreatedb OR rolcreaterole OR rolbypassrls OR rolreplication
            OR EXISTS(SELECT 1 FROM pg_auth_members WHERE member=pg_roles.oid)
            OR has_schema_privilege(oid,'public','CREATE')
            FROM pg_roles WHERE rolname='dbe_app'
            """).fetchone()
        if role is None:
            verifier = conn.pgconn.encrypt_password(
                password.encode(), b"dbe_app", b"scram-sha-256"
            ).decode()
            conn.execute(
                sql.SQL(
                    "CREATE ROLE dbe_app LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE PASSWORD {}"
                ).format(sql.Literal(verifier))
            )
        elif role[0]:
            raise Conflict("runtime identity has elevated privileges")
        conn.execute("GRANT USAGE ON SCHEMA public TO dbe_app")
        conn.execute("GRANT SELECT ON migrations TO dbe_app")
        conn.execute(
            "GRANT SELECT, INSERT ON scenarios,deliveries,releases,jobs,checkpoints,registrations,audit,requests,reviews,processing_stops,processing_receipts TO dbe_app"
        )
        conn.execute("GRANT UPDATE ON jobs,releases,processing_stops TO dbe_app")
        conn.execute("GRANT DELETE ON scenarios,requests TO dbe_app")
    with psycopg.connect(
        admin_uri, user="dbe_app", password=password, connect_timeout=5
    ) as app:
        checks = app.execute("""
        SELECT current_user='dbe_app' AND NOT has_schema_privilege('public', 'CREATE')
        AND NOT has_table_privilege('migrations', 'UPDATE')
        AND NOT has_table_privilege('audit', 'DELETE')
        """).fetchone()
        if not checks or not checks[0]:
            raise Conflict("runtime database identity check failed")


if __name__ == "__main__":
    try:
        provision(os.environ["DBE_DATABASE"], os.environ["DBE_APP_PASSWORD"])
    except Exception as exc:
        raise SystemExit(
            f"database provisioning failed ({type(exc).__name__})"
        ) from None
