"""Single-tenant transaction port backed by SQLite WAL or PostgreSQL.

All write transactions serialize per tenant. Never hold one during an SUT call.
Signed artifacts are embedded in the transaction so publication is atomic.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import secrets
import sqlite3
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

Record = dict[str, Any]
LEASE_SECONDS = 120
_VISIBLE_JOBS = """ FROM jobs j WHERE j.tenant=? AND NOT EXISTS (
    SELECT 1 FROM processing_stops p JOIN releases r ON r.tenant=p.tenant
    AND r.scenario_id=p.scenario_id WHERE r.tenant=j.tenant AND r.id=j.release_id)"""


def now() -> str:
    return datetime.now(UTC).isoformat(timespec="microseconds")


def encode(obj: Any) -> str:
    return json.dumps(
        obj, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False
    )


def digest(obj: Any) -> str:
    return hashlib.sha256(encode(obj).encode()).hexdigest()


def required(row: Record | None) -> Record:
    if row is None:
        raise LookupError("record unavailable")
    return row


class Conflict(Exception):
    """An action would conflict with a persisted invariant."""


class LeaseLost(Conflict):
    pass


class Store:
    def __init__(self, location: str, key: bytes | None = None):
        self.location = location
        self.pg = location.startswith(("postgresql://", "postgres://"))
        if not self.pg:
            path = Path(location)
            path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            if not path.exists():
                path.touch(mode=0o600, exist_ok=True)
            if key is None:
                keyfile = path.with_suffix(path.suffix + ".key")
                if not keyfile.exists():
                    try:
                        with os.fdopen(
                            os.open(
                                keyfile, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600
                            ),
                            "wb",
                        ) as out:
                            out.write(secrets.token_bytes(32))
                    except FileExistsError:
                        pass
                key = keyfile.read_bytes()
        if key is None or len(key) < 32:
            raise ValueError("A signing key of at least 32 bytes is required")
        self._root = key

    def key(self, tenant: str) -> bytes:
        return hmac.digest(self._root, ("control/v1/" + tenant).encode(), "sha256")

    @contextmanager
    def transaction(self, tenant: str, write: bool = False) -> Iterator[Tx]:
        connection: Any
        if self.pg:
            import psycopg
            from psycopg.rows import dict_row

            connection = psycopg.connect(
                self.location, row_factory=dict_row, connect_timeout=5
            )
        else:
            connection = sqlite3.connect(
                self.location, timeout=10, isolation_level=None
            )
            connection.row_factory = sqlite3.Row
        try:
            if self.pg:
                if write:
                    connection.execute(
                        "SELECT pg_advisory_xact_lock(hashtextextended(%s,0))",
                        ("dbe/v1/" + tenant,),
                    )
                else:
                    connection.execute(
                        "SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"
                    )
            else:
                connection.execute("PRAGMA foreign_keys=ON")
                if tenant == "__migrations__":
                    connection.execute("PRAGMA journal_mode=WAL")
                connection.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            yield Tx(connection, self.pg, tenant, self.key(tenant))
            connection.commit()
        except BaseException:
            connection.rollback()
            raise
        finally:
            connection.close()

    def migrate(self) -> None:
        if self.pg and os.getenv("DBE_MIGRATIONS") == "verify":
            from .deploy_db import verify_schema

            return verify_schema(self)
        with self.transaction("__migrations__", True) as db:
            db.execute(
                "CREATE TABLE IF NOT EXISTS migrations (version TEXT PRIMARY KEY,digest TEXT NOT NULL)"
            )
            for file in sorted(Path(__file__).with_name("migrations").glob("*.sql")):
                sql = file.read_text("utf-8")
                old = db.one("SELECT digest FROM migrations WHERE version=?", file.stem)
                if old:
                    if old["digest"] != digest(sql):
                        raise Conflict("migration checksum changed")
                    continue
                for statement in sql.split(";"):
                    if statement.strip():
                        db.execute(statement)
                db.execute(
                    "INSERT INTO migrations VALUES (?,?)", file.stem, digest(sql)
                )


class Tx:
    def __init__(self, connection: Any, pg: bool, tenant: str, key: bytes):
        self.conn, self.pg, self.tenant, self.key = connection, pg, tenant, key

    def execute(self, sql: str, *args: Any) -> Any:
        return self.conn.execute(sql.replace("?", "%s") if self.pg else sql, args)

    def one(self, sql: str, *args: Any) -> Record | None:
        row = self.execute(sql, *args).fetchone()
        return dict(row) if row is not None else None

    def all(self, sql: str, *args: Any) -> list[Record]:
        return [dict(row) for row in self.execute(sql, *args).fetchall()]

    def seal(self, kind: str, value: Any) -> str:
        return hmac.new(self.key, encode([kind, value]).encode(), "sha256").hexdigest()

    def clear_requests(self, sid: str) -> None:
        # Unscoped pre-migration cache entries cannot be attributed reliably.
        self.execute(
            "DELETE FROM requests WHERE tenant=? AND (scenario_scope=? OR scenario_scope IS NULL)",
            self.tenant,
            self.seal("processing", sid),
        )

    def once(
        self,
        token: str | None,
        request: Any,
        action: Callable[[], Any],
        *,
        scope: str = "",
    ) -> Any:
        if not token:
            return action()
        ident = digest(token)
        prior = self.one(
            "SELECT * FROM requests WHERE tenant=? AND key_hash=?", self.tenant, ident
        )
        if prior:
            if prior["digest"] != digest(request):
                raise Conflict("idempotency key reused with different request")
            return json.loads(prior["result"])
        result = action()
        self.execute(
            "INSERT INTO requests VALUES (?,?,?,?,?)",
            self.tenant,
            ident,
            digest(request),
            encode(result),
            scope,
        )
        return result

    def log(self, action: str, object_id: str, reason: str) -> Record:
        last = self.one(
            "SELECT seq,hash FROM audit WHERE tenant=? ORDER BY seq DESC LIMIT 1",
            self.tenant,
        )
        seq = last["seq"] + 1 if last else 1
        prev = last["hash"] if last else "0" * 64
        event = {
            "seq": seq,
            "at": now(),
            "action": action,
            "object_id": object_id,
            "reason": reason,
            "prev": prev,
        }
        event["hash"] = self.seal("audit", event)
        self.execute(
            "INSERT INTO audit VALUES (?,?,?,?,?,?,?,?)", self.tenant, *event.values()
        )
        return event

    def audit(self, limit: int = 50, offset: int = 0) -> list[Record]:
        return self.all(
            "SELECT seq,at,action,object_id,reason,prev,hash FROM audit WHERE tenant=? ORDER BY seq DESC LIMIT ? OFFSET ?",
            self.tenant,
            limit,
            offset,
        )

    def audit_valid(self) -> bool:
        prev = "0" * 64
        for seq, event in enumerate(reversed(self.audit(2147483647)), 1):
            signature = event.pop("hash")
            if (
                event["seq"] != seq
                or prev != event["prev"]
                or not hmac.compare_digest(signature, self.seal("audit", event))
            ):
                return False
            prev = signature
        return True

    def version(self, sid: str, revision: int | None = None) -> Record:
        if revision is None:
            row = self.one(
                "SELECT * FROM scenarios WHERE tenant=? AND id=? ORDER BY revision DESC LIMIT 1",
                self.tenant,
                sid,
            )
        else:
            row = self.one(
                "SELECT * FROM scenarios WHERE tenant=? AND id=? AND revision=?",
                self.tenant,
                sid,
                revision,
            )
        return required(row)

    def scenario(self, sid: str, revision: int | None = None) -> Record:
        row = self.version(sid, revision)
        payload = json.loads(row["body"])
        if digest(payload) != row["digest"]:
            raise Conflict("scenario digest mismatch")
        return payload

    def scenarios(self, limit: int = 50, offset: int = 0) -> list[Record]:
        rows = self.all(
            """SELECT body FROM scenarios s WHERE tenant=? AND NOT EXISTS (
        SELECT 1 FROM processing_stops p WHERE p.tenant=s.tenant AND p.scenario_id=s.id)
        AND revision=(
        SELECT MAX(revision) FROM scenarios v WHERE v.tenant=s.tenant AND v.id=s.id)
        ORDER BY created_at DESC LIMIT ? OFFSET ?""",
            self.tenant,
            limit,
            offset,
        )
        return [json.loads(row["body"]) for row in rows]

    def save(self, s: Record) -> int:
        sid = s["id"]
        if self.one(
            "SELECT scope FROM processing_stops WHERE tenant=? AND scope=?",
            self.tenant,
            self.seal("processing", sid),
        ):
            raise Conflict("processing stopped")
        current = self.one(
            "SELECT revision,digest FROM scenarios WHERE tenant=? AND id=? ORDER BY revision DESC LIMIT 1",
            self.tenant,
            sid,
        )
        if current and current["digest"] == digest(s):
            return int(current["revision"])
        revision = current["revision"] + 1 if current else 1
        self.execute(
            "INSERT INTO scenarios VALUES(?,?,?,?,?,?)",
            self.tenant,
            sid,
            revision,
            now(),
            digest(s),
            encode(s),
        )
        for obs in s["observations"]:
            self.execute(
                "INSERT INTO deliveries VALUES (?,?,?,?,?,?,?)",
                self.tenant,
                sid,
                revision,
                obs["id"],
                obs["event_id"],
                obs["observed_at"],
                digest(obs),
            )
        self.log("scenario.version", sid, f"revision={revision} digest={digest(s)}")
        if current:
            self.supersede(sid, "scenario version changed")
        return revision

    def _stop(self, rid: str, reason: str) -> None:
        self.execute(
            """UPDATE jobs SET status='cancelled',error=?,lease_until=NULL
          WHERE tenant=? AND release_id=? AND status IN ('running','queued')""",
            reason,
            self.tenant,
            rid,
        )

    def supersede(self, sid: str, reason: str) -> None:
        row = self.one(
            "SELECT id FROM releases WHERE tenant=? AND scenario_id=? AND status='active'",
            self.tenant,
            sid,
        )
        if row:
            self.execute(
                "UPDATE releases SET status='superseded' WHERE tenant=? AND id=?",
                self.tenant,
                row["id"],
            )
            self._stop(row["id"], reason)
            self.log("release.supersede", row["id"], reason)

    def releases(self, limit: int = 50, offset: int = 0) -> list[Record]:
        return [
            dict(json.loads(row["summary"]), status=row["status"])
            for row in self.all(
                "SELECT summary,status FROM releases r WHERE tenant=? AND NOT EXISTS (SELECT 1 FROM processing_stops p WHERE p.tenant=r.tenant AND p.scenario_id=r.scenario_id) ORDER BY created_at DESC,id LIMIT ? OFFSET ?",
                self.tenant,
                limit,
                offset,
            )
        ]

    def release(self, rid: str, active: bool = False) -> Record:
        row = required(
            self.one(
                "SELECT body,status FROM releases WHERE tenant=? AND id=?",
                self.tenant,
                rid,
            )
        )
        if active and row["status"] != "active":
            raise Conflict("release inactive")
        return json.loads(row["body"])

    def summary(self, rid: str) -> Record:
        row = required(
            self.one(
                "SELECT summary,status FROM releases WHERE tenant=? AND id=?",
                self.tenant,
                rid,
            )
        )
        return dict(json.loads(row["summary"]), status=row["status"])

    def publish(self, release: Record, strategy: str, detector: bool) -> Record:
        bundle = release["bundle"]
        scenario = bundle["scenario"]
        rid = release["id"]
        sid = scenario["id"]
        if self.one(
            "SELECT id FROM releases WHERE tenant=? AND id=?", self.tenant, rid
        ):
            old = self.summary(rid)
            if old["status"] != "active":
                raise Conflict("inactive release requires explicit rollback")
            return old
        # A stale draft must never silently reverse an intervening permission change.
        last = self.one(
            "SELECT digest FROM scenarios WHERE tenant=? AND id=? ORDER BY revision DESC LIMIT 1",
            self.tenant,
            sid,
        )
        if (
            last
            and last["digest"] != digest(scenario)
            and self.one(
                "SELECT revision FROM scenarios WHERE tenant=? AND id=? AND digest=?",
                self.tenant,
                sid,
                digest(scenario),
            )
        ):
            raise Conflict("stale draft; save a reviewed scenario version explicitly")
        revision = self.save(scenario)
        self.check_review(sid, revision, bundle)
        self.supersede(sid, "new release")
        summary = {
            "id": rid,
            "scenario_id": sid,
            "title": scenario["title"],
            "revision": revision,
            "digest": release["digest"],
            "created_at": now(),
            "tasks": len(bundle["tasks"]),
            "changes": sum(bool(c["positive"]) for c in bundle["changes"]),
            "quality": bundle["quality"],
            "strategy": strategy,
            "detector": detector,
        }
        self.execute(
            "INSERT INTO releases VALUES (?,?,?,?,?,?,?,?)",
            self.tenant,
            rid,
            sid,
            revision,
            summary["created_at"],
            "active",
            encode(summary),
            encode(release),
        )
        self.log("release.publish", rid, release["digest"])
        return dict(summary, status="active")

    def transition(self, rid: str, rollback: bool) -> Record:
        record = self.summary(rid)
        if rollback:
            if record["status"] == "withdrawn":
                raise Conflict("withdrawal is final")
            sid = record["scenario_id"]
            version = self.version(sid)
            release = self.release(rid)
            if version["digest"] != digest(release["bundle"]["scenario"]):
                raise Conflict("stale scenario requires a new validation")
            self.check_review(sid, version["revision"], release["bundle"])
            if record["status"] != "active":
                self.supersede(sid, "rollback")
            status = "active"
        else:
            status = "withdrawn"
            self._stop(rid, "withdrawn")
        self.execute(
            "UPDATE releases SET status=? WHERE tenant=? AND id=?",
            status,
            self.tenant,
            rid,
        )
        self.log(
            "release.rollback" if rollback else "release.withdraw",
            rid,
            record["digest"],
        )
        return self.summary(rid)

    def review(self, sid: str, item: str, decision: str, reason: str) -> Record:
        revision = self.version(sid)["revision"]
        self.execute(
            "INSERT INTO reviews VALUES (?,?,?,?,?,?,?)",
            self.tenant,
            sid,
            revision,
            item,
            decision,
            reason,
            now(),
        )
        if decision == "reject":
            for row in self.all(
                "SELECT id,body FROM releases WHERE tenant=? AND scenario_id=? AND status='active'",
                self.tenant,
                sid,
            ):
                if any(
                    task["id"] == item
                    for task in json.loads(row["body"])["bundle"]["tasks"]
                ):
                    self.transition(row["id"], False)
        return self.log("review." + decision, item, digest([sid, revision, reason]))

    def check_review(self, sid: str, revision: int, bundle: Record) -> None:
        blocked = {
            row["item"]
            for row in self.all(
                "SELECT item FROM reviews WHERE tenant=? AND scenario_id=? AND revision=? AND decision='reject'",
                self.tenant,
                sid,
                revision,
            )
        }
        if any(task["id"] in blocked for task in bundle["tasks"]):
            raise Conflict("review rejected a proposed task")

    def aliases(self) -> dict[str, str]:
        return {
            row["name"]: row["adapter"]
            for row in self.all(
                "SELECT name,adapter FROM registrations WHERE tenant=?", self.tenant
            )
        }

    def enqueue(
        self,
        rid: str,
        candidate: str,
        adapter: str,
        mode: str = "snapshot",
        only: str | None = None,
    ) -> Record:
        release = self.release(rid, active=True)
        if mode not in ("push", "pull", "snapshot") or (
            adapter in ("http", "subprocess") and mode != "snapshot"
        ):
            raise Conflict("unsupported delivery mode")
        if only and not any(t["id"] == only for t in release["bundle"]["tasks"]):
            raise Conflict("checkpoint absent from release")
        count = required(
            self.one(
                "SELECT count(*) AS n FROM jobs WHERE tenant=? AND status IN ('queued','running')",
                self.tenant,
            )
        )
        if count["n"] >= 64:
            raise Conflict("queue quota reached")
        job = "job_" + secrets.token_hex(12)
        self.execute(
            """INSERT INTO jobs(tenant,id,release_id,candidate,adapter,created_at,status,total,mode,only_item)
          VALUES(?,?,?,?,?,?,'queued',?,?,?)""",
            self.tenant,
            job,
            rid,
            candidate,
            adapter,
            now(),
            1 if only else len(release["bundle"]["tasks"]),
            mode,
            only,
        )
        self.log("run.enqueue", job, rid)
        return self.job(job)

    def _job(self, row: Record) -> Record:
        result = {
            k: row[k]
            for k in (
                "id",
                "release_id",
                "candidate",
                "created_at",
                "status",
                "progress",
                "total",
                "error",
                "generation",
                "mode",
                "only_item",
            )
        }
        result["report"] = json.loads(row["report"]) if row["report"] else None
        if result["report"] and not hmac.compare_digest(
            row["seal"], self.seal(row["id"], result["report"])
        ):
            raise Conflict("report signature mismatch")
        if row["status"] != "completed":
            result["report"] = None
        return result

    def job(self, job: str) -> Record:
        return self._job(
            required(
                self.one("SELECT * FROM jobs WHERE tenant=? AND id=?", self.tenant, job)
            )
        )

    def jobs(self, limit: int = 50, offset: int = 0) -> list[Record]:
        return [
            self._job(row)
            for row in self.all(
                "SELECT *"
                + _VISIBLE_JOBS
                + " ORDER BY created_at DESC,id LIMIT ? OFFSET ?",
                self.tenant,
                limit,
                offset,
            )
        ]

    def cancel(self, job: str) -> Record:
        if self.job(job)["status"] in ("running", "queued"):
            self.execute(
                "UPDATE jobs SET status='cancelled',lease_until=NULL WHERE tenant=? AND id=?",
                self.tenant,
                job,
            )
            self.log("run.cancel", job, "requested")
        return self.job(job)

    def _clock(self) -> float:
        # Lease decisions on multiple hosts must use one clock. SQLite is local.
        if self.pg:
            row = required(
                self.one(
                    "SELECT EXTRACT(EPOCH FROM clock_timestamp())::double precision AS ts"
                )
            )
            return float(row["ts"])
        return time.time()

    def _cursor_seal(self, job: Record, cursor: Record) -> str:
        binding = [
            job[k]
            for k in (
                "id",
                "generation",
                "release_id",
                "candidate",
                "adapter",
                "mode",
                "only_item",
                "total",
                "progress",
            )
        ]
        return self.seal("snapshot/v1", [binding, cursor])

    def _cursor(self, job: Record) -> Record:
        cursor = json.loads(job["snapshot_cursor"])
        if not isinstance(cursor, dict) or not hmac.compare_digest(
            cursor.pop("seal", ""), self._cursor_seal(job, cursor)
        ):
            raise Conflict("invalid recovery cursor")
        return cursor

    def _signed_cursor(self, job: Record, cursor: Record) -> str:
        return encode(dict(cursor, seal=self._cursor_seal(job, cursor)))

    def _snapshot_context(self, job: Record) -> str:
        from .engine import execution_fingerprint

        adapter = job["adapter"]
        context = [execution_fingerprint()]
        if adapter in ("http", "subprocess"):
            target = "DBE_SUT_URL" if adapter == "http" else "DBE_SUT_SCRIPT"
            context += [
                os.getenv(target, ""),
                os.getenv("DBE_SUT_REVISION", "").strip(),
            ]
        return self.seal("snapshot-environment/v1", context)

    def _dead(self, job: Record, reason: str) -> None:
        self.execute(
            "UPDATE jobs SET status='dead',error=?,lease_until=NULL WHERE tenant=? AND id=?",
            reason,
            self.tenant,
            job["id"],
        )
        self.log("worker.recover", job["id"], reason)

    def recover(self) -> None:
        for row in self.all(
            "SELECT * FROM jobs WHERE tenant=? AND status='running' AND lease_until<=?",
            self.tenant,
            self._clock(),
        ):
            if row["report"] is not None:
                # Reconcile only the existing signed report, with no SUT call.
                try:
                    self._acknowledge(row)
                except (Conflict, ValueError, TypeError, KeyError):
                    self._dead(row, "report verification failed")
                else:
                    self.log("worker.recover", row["id"], "sealed report acknowledged")
                continue
            if row["generation"] >= 3:
                self._dead(row, "lease retry limit")
                continue
            if row["adapter"] in ("http", "subprocess"):
                # No cursor (old worker) or a durable intent without a response:
                # an external operation could already have taken place.
                try:
                    cursor = self._cursor(row)
                except (Conflict, TypeError, ValueError, KeyError):
                    self._dead(row, "external delivery unknown")
                    continue
                if cursor["pending"] is not None:
                    self._dead(row, "external delivery unknown")
                    continue
                if (
                    row["progress"] < row["total"]
                    and not os.getenv("DBE_SUT_REVISION", "").strip()
                ):
                    self._dead(row, "external revision unpinned")
                    continue
            self.execute(
                "UPDATE jobs SET status='queued',error='lease expired',lease_until=NULL WHERE tenant=? AND id=?",
                self.tenant,
                row["id"],
            )
            self.log("worker.recover", row["id"], "queued")

    def claim(self, worker: str, *, resumable: bool = False) -> Record | None:
        self.recover()
        # Never hand a partly completed snapshot to an executor that does not
        # support the continuation protocol.
        extra = "" if resumable else " AND snapshot_cursor IS NULL"
        while True:
            job = self.one(
                "SELECT * FROM jobs WHERE tenant=? AND status='queued'"
                + extra
                + " ORDER BY created_at,id LIMIT 1",
                self.tenant,
            )
            if not job:
                return None
            if job["snapshot_cursor"] is None:
                job["progress"] = 0
                if resumable and job["mode"] == "snapshot":
                    cursor = dict(
                        start=job["generation"] + 1,
                        context=self._snapshot_context(job),
                        pending=None,
                    )
                else:
                    cursor = None
                break
            try:
                cursor = self._cursor(job)
                if cursor["pending"] is not None or cursor[
                    "context"
                ] != self._snapshot_context(job):
                    raise Conflict("execution context changed")
                job["prefix"] = self._job_rows(job)
                break
            except (Conflict, TypeError, ValueError, KeyError):
                self._dead(job, "snapshot verification failed")

        job["generation"] += 1
        job["worker"] = worker
        job["snapshot_cursor"] = self._signed_cursor(job, cursor) if cursor else None
        self.execute(
            """UPDATE jobs SET status='running',progress=?,error=NULL,generation=?,worker=?,lease_until=?,snapshot_cursor=?
           WHERE tenant=? AND id=?""",
            job["progress"],
            job["generation"],
            worker,
            self._clock() + LEASE_SECONDS,
            job["snapshot_cursor"],
            self.tenant,
            job["id"],
        )
        self.log("run.claim", job["id"], f"{worker}/{job['generation']}")
        if "prefix" in job:
            self.log("run.resume", job["id"], f"progress={job['progress']}")
        return job

    def fence(self, job: Record) -> Record:
        row = required(
            self.one(
                "SELECT * FROM jobs WHERE tenant=? AND id=?",
                self.tenant,
                job["id"],
            )
        )
        if (
            row["generation"] != job["generation"]
            or row["status"] != "running"
            or row["worker"] != job.get("worker")
            or row["lease_until"] <= self._clock()
        ):
            raise LeaseLost("stale executor")
        return row

    def dispatch(self, job: Record, invocation: str) -> None:
        """Commit an external intent before releasing the DB lock for a call."""
        current = self.fence(job)
        cursor = self._cursor(current)
        if cursor["pending"] is not None or current["progress"] >= current["total"]:
            raise Conflict("unresolved delivery")
        cursor["pending"] = invocation
        self.execute(
            "UPDATE jobs SET snapshot_cursor=?,lease_until=? WHERE tenant=? AND id=?",
            self._signed_cursor(current, cursor),
            # Four allowed 30-second attempts plus bookkeeping headroom.
            self._clock() + max(LEASE_SECONDS, 150),
            self.tenant,
            job["id"],
        )

    def checkpoint(self, job: Record, row: Record) -> None:
        current = self.fence(job)
        ident = job["id"]
        generation = job["generation"]
        position = current["progress"]
        if position >= current["total"] or current["report"] is not None:
            raise Conflict("checkpoint ledger full")
        signed = None
        if current["snapshot_cursor"] is not None:
            cursor = self._cursor(current)
            if current["adapter"] in ("http", "subprocess") and (
                cursor["pending"] is None
                or cursor["pending"] != row["attempts"][0]["invocation"]
            ):
                raise Conflict("unexpected external result")
            cursor["pending"] = None
            signed = self._signed_cursor(dict(current, progress=position + 1), cursor)
        self.execute(
            "INSERT INTO checkpoints VALUES(?,?,?,?,?,?,?,?)",
            self.tenant,
            ident,
            generation,
            row["item"],
            now(),
            encode(row),
            self.seal(f"{ident}/{generation}/{position}", row),
            position,
        )
        self.execute(
            "UPDATE jobs SET progress=?,snapshot_cursor=?,lease_until=? WHERE tenant=? AND id=?",
            position + 1,
            signed,
            self._clock() + LEASE_SECONDS,
            self.tenant,
            ident,
        )

    def _job_rows(self, job: Record) -> list[Record]:
        if job["snapshot_cursor"] is None:
            return self.checkpoints(job["id"], job["generation"])
        cursor = self._cursor(job)
        rows = self._read_rows(job["id"], cursor["start"], job["generation"])
        if len(rows) != job["progress"] or cursor["pending"] is not None:
            raise Conflict("incomplete snapshot")
        return rows

    def checkpoints(self, job: str, generation: int | None = None) -> list[Record]:
        required(
            self.one("SELECT id FROM jobs WHERE tenant=? AND id=?", self.tenant, job)
        )
        return self._read_rows(job, generation, generation, ordered=False)

    def _read_rows(
        self, job: str, start: int | None, end: int | None, *, ordered: bool = True
    ) -> list[Record]:
        extra = "" if start is None else " AND generation BETWEEN ? AND ?"
        args = [] if start is None else [start, end]
        rows = self.all(
            "SELECT * FROM checkpoints WHERE tenant=? AND job_id=?"
            + extra
            + " ORDER BY generation,position",
            self.tenant,
            job,
            *args,
        )
        out: list[Record] = []
        for row in rows:
            record = json.loads(row["body"])
            if (ordered and row["position"] != len(out)) or not hmac.compare_digest(
                row["seal"],
                self.seal(f"{job}/{row['generation']}/{row['position']}", record),
            ):
                raise Conflict("checkpoint signature mismatch")
            out.append(record)
        return out

    def stage(self, job: Record, report: Record) -> None:
        current = self.fence(job)
        jid = job["id"]
        rows = self._job_rows(current)
        if not rows or len(rows) != job["total"] or rows != report["rows"]:
            raise Conflict("submission and verdict chain incomplete")
        seal = self.seal(jid, report)
        changed = self.execute(
            "UPDATE jobs SET report=?,seal=? WHERE tenant=? AND id=? AND report IS NULL",
            encode(report),
            seal,
            self.tenant,
            jid,
        )
        if changed.rowcount != 1:
            raise Conflict("report already sealed")
        self.log("run.sealed", jid, seal)

    def _acknowledge(self, job: Record) -> None:
        from .engine import replay

        jid = job["id"]
        signed = json.loads(job["report"])
        release = self.release(job["release_id"], active=True)
        if (
            not hmac.compare_digest(self.seal(jid, signed), job["seal"])
            or signed["candidate"] != job["adapter"]
            or signed["mode"] != job["mode"]
            or signed["only"] != job["only_item"]
            or signed["rows"] != self._job_rows(job)
            or len(signed["rows"]) != job["total"]
        ):
            raise Conflict("report binding failed")
        replay(signed, release, self.key)
        self.execute(
            "UPDATE jobs SET status='completed',cost=?,lease_until=NULL WHERE tenant=? AND id=?",
            signed["metrics"]["cost"],
            self.tenant,
            jid,
        )
        self.log("run.completed", jid, job["seal"])

    def finish(self, job: Record) -> None:
        self._acknowledge(self.fence(job))

    def fail(self, job: Record) -> None:
        current = self.fence(job)
        if current["report"] is not None or (
            current["snapshot_cursor"] is not None
            and current["progress"] == current["total"]
        ):
            # The report or every necessary answer already committed. Let the
            # bounded recovery path settle it without another invocation.
            self.execute(
                "UPDATE jobs SET lease_until=0 WHERE tenant=? AND id=?",
                self.tenant,
                job["id"],
            )
            self.log("run.ack_pending", job["id"], "reconcile durable results")
            return
        if (
            current["adapter"] in ("http", "subprocess")
            and current["snapshot_cursor"] is not None
        ):
            if self._cursor(current)["pending"] is not None:
                self._dead(current, "external delivery unknown")
                return
        self.execute(
            "UPDATE jobs SET status='failed',error='execution failed',lease_until=NULL WHERE tenant=? AND id=?",
            self.tenant,
            job["id"],
        )
        self.log("run.failed", job["id"], "execution failed")

    def queue_metrics(self) -> Record:
        states = self.all(
            "SELECT status,count(*) AS n,min(created_at) AS oldest"
            + _VISIBLE_JOBS
            + " GROUP BY status",
            self.tenant,
        )
        pending = required(
            self.one(
                """SELECT count(*) AS n FROM processing_stops p WHERE p.tenant=?
            AND (p.scenario_id IS NOT NULL OR (SELECT count(*) FROM processing_receipts r
            WHERE r.tenant=p.tenant AND r.scope=p.scope)<3)""",
                self.tenant,
            )
        )
        oldest = next(
            (row["oldest"] for row in states if row["status"] == "queued"), None
        )
        wait = (
            max(0.0, self._clock() - datetime.fromisoformat(oldest).timestamp())
            if oldest
            else 0.0
        )
        return {
            "counts": {row["status"]: row["n"] for row in states},
            "wait": round(wait, 3),
            "pending": pending["n"],
        }

    def overview(self) -> Record:
        active = self.all(
            "SELECT summary FROM releases WHERE tenant=? AND status='active'",
            self.tenant,
        )
        records = [json.loads(r["summary"]) for r in active]
        counts = required(
            self.one(
                "SELECT count(*) AS n, coalesce(sum(cost),0) AS cost" + _VISIBLE_JOBS,
                self.tenant,
            )
        )
        scenarios = self.scenarios(2147483647)
        return {
            "environments": len(scenarios),
            "observations": sum(len(s["observations"]) for s in scenarios),
            "changes": sum(r["changes"] for r in records),
            "generated": sum(r["quality"]["generated"] for r in records),
            "validated": sum(r["quality"]["validated"] for r in records),
            "gaps": sum(len(r["quality"]["gaps"]) for r in records),
            "releases": len(records),
            "runs": counts["n"],
            "cost": counts["cost"],
        }

    def purge(self, sid: str, cutoff: str) -> Record:
        version = self.version(sid)
        if version["created_at"] > cutoff:
            raise Conflict("retention period not reached")
        if self.one(
            """SELECT id FROM releases WHERE tenant=? AND scenario_id=? AND status='active'""",
            self.tenant,
            sid,
        ):
            raise Conflict("withdraw active release first")
        self.execute("DELETE FROM scenarios WHERE tenant=? AND id=?", self.tenant, sid)
        self.clear_requests(sid)
        self.execute(
            "UPDATE processing_stops SET scenario_id=NULL WHERE tenant=? AND scenario_id=?",
            self.tenant,
            sid,
        )
        return self.log("scenario.purge", digest(sid), "retention deletion")
