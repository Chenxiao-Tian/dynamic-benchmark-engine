"""Online SQLite backup and authenticated, non-overwriting offline restore."""

from __future__ import annotations

import argparse
import hashlib
import hmac
import json
import os
import sqlite3
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory

from .engine import verify
from .store import Store, encode


def _key(db: Path) -> bytes:
    configured = os.getenv("DBE_SIGNING_KEY")
    key = configured.encode() if configured else Path(str(db) + ".key").read_bytes()
    if len(key) < 32:
        raise ValueError("Missing or short signing key")
    return key


def _fingerprint(path: Path, key: bytes) -> dict[str, str]:
    with path.open("rb") as stream:
        digest = hashlib.file_digest(stream, "sha256").hexdigest()
    return {
        "sha256": digest,
        "hmac_sha256": hmac.new(
            key, ("backup/v1:" + digest).encode(), "sha256"
        ).hexdigest(),
    }


def _verify(path: Path, key: bytes) -> None:
    store = Store(str(path), key)
    with store.transaction("verify") as tx:
        if (
            tx.execute("PRAGMA integrity_check").fetchone()[0] != "ok"
            or tx.execute("PRAGMA foreign_key_check").fetchone()
        ):
            raise ValueError("database integrity check failed")
        tenants = tx.all(
            "SELECT DISTINCT tenant FROM audit UNION SELECT tenant FROM scenarios"
        )
    for tenant in tenants:
        with store.transaction(tenant["tenant"]) as tx:
            if not tx.audit_valid():
                raise ValueError("audit verification failed")
            for row in tx.all("SELECT id FROM releases WHERE tenant=?", tx.tenant):
                if not verify(tx.release(row["id"]), tx.key):
                    raise ValueError("release verification failed")
            for job in tx.all("SELECT id FROM jobs WHERE tenant=?", tx.tenant):
                tx.job(job["id"])
                tx.checkpoints(job["id"])


def backup(db: Path, target: Path) -> None:
    if not db.is_file():
        raise FileNotFoundError(db)
    key = _key(db)
    manifest = Path(str(target) + ".json")
    if manifest.exists() or target.exists():
        raise FileExistsError("choose a new backup filename")
    target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with TemporaryDirectory(dir=target.parent) as tmp:
        snapshot = Path(tmp) / "snapshot"
        snapshot.touch(mode=0o600)
        with (
            closing(
                sqlite3.connect(db.resolve().as_uri() + "?mode=ro", uri=True)
            ) as src,
            closing(sqlite3.connect(snapshot)) as dst,
        ):
            src.backup(dst)
            dst.execute("PRAGMA journal_mode=DELETE")
        _verify(snapshot, key)
        checksum = Path(tmp) / "manifest.json"
        checksum.write_text(
            encode(_fingerprint(snapshot, key)) + "\n", encoding="utf-8"
        )
        os.link(snapshot, target)
        os.link(checksum, manifest)


def restore(db: Path, target: Path) -> None:
    if any(
        Path(str(db) + suffix).exists() for suffix in ("", "-wal", "-shm", "-journal")
    ):
        raise FileExistsError("restore requires a new database path and no sidecars")
    key = _key(db)
    fingerprint = json.loads(Path(str(target) + ".json").read_bytes())
    db.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with TemporaryDirectory(dir=db.parent) as tmp:
        restored = Path(tmp) / "restored"
        restored.touch(mode=0o600)
        with target.open("rb") as src, restored.open("wb") as dst:
            while chunk := src.read(1024 * 1024):
                dst.write(chunk)
            dst.flush()
            os.fsync(dst.fileno())
        expected = _fingerprint(restored, key)
        if not hmac.compare_digest(
            encode(fingerprint).encode(), encode(expected).encode()
        ):
            raise ValueError("backup verification failed")
        _verify(restored, key)
        os.link(restored, db)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("operation", choices=("backup", "restore"))
    parser.add_argument("file", type=Path)
    args = parser.parse_args()
    location = os.getenv("DBE_DATABASE", ".local/dbe.sqlite3")
    if "://" in location:
        raise SystemExit(
            "SQLite only. Use PostgreSQL backup tooling for a PostgreSQL cluster."
        )
    fn = backup if args.operation == "backup" else restore
    fn(Path(location), args.file)
    print(encode({"operation": args.operation, "verified": True}))


if __name__ == "__main__":
    main()
