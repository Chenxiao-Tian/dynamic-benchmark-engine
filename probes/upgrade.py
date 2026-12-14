"""Rehearse migration from the exact public RC1 tree on disposable databases."""

from __future__ import annotations

import json
import os
import secrets
import subprocess
import sys
import tempfile
from contextlib import ExitStack
from pathlib import Path
from typing import Any

from checks.pg_integration import binaries
from dbe import engine, grants
from dbe.deploy_db import verify_schema
from dbe.store import Store, digest
from dbe.worker import process
from probes.deploy import require
from probes.restore_drill import _cluster

BASE_TREE = "0738dae4a8d1f52bbc8dd3556c2df14d627cc232"
# Use only the original Python and package data blobs. No shell, network fetch or
# caller-supplied code path. The previous Git objects must be present locally.
SOURCE = ("dbe/", "totem_bench/", "examples/sut/", "probes/")
SEED = """
from dbe import engine
from dbe.scenarios import dinner
from dbe.store import Store,digest
from dbe.worker import process
import os,json
s=Store(os.environ["DBE_DATABASE"],os.environ["DBE_SIGNING_KEY"].encode())
s.migrate()
r=engine.sign(engine.build(dinner()),s.key("test"))
with s.transaction("test", True) as tx:
    tx.publish(r,"dynamic",True)
    j=tx.once("old-request",["request"],lambda: tx.enqueue(r["id"],"rule","rule"))
if not process(s,"test","demo"):
    raise ValueError("old worker failed")
with s.transaction("test") as tx:
    print(json.dumps(dict(release=r["id"],job=j["id"],digest=digest(tx.job(j["id"])["report"]),
         audit=digest(tx.audit()),migrations=len(tx.all("SELECT * FROM migrations")))))
"""


def checkout(root: Path) -> None:
    def git(*args: str) -> bytes:
        return subprocess.check_output(
            ["git", "--no-replace-objects", *args], timeout=30
        )

    listing = git("ls-tree", "-r", BASE_TREE, "--", *SOURCE)
    for line in listing.decode().splitlines():
        meta, name = line.split("\t", 1)
        mode, kind, oid = meta.split()
        require(
            kind == "blob"
            and mode == "100644"
            and name.startswith(SOURCE)
            and ".." not in Path(name).parts,
            "unexpected RC1 tree entry",
        )
        target = root / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(git("cat-file", "blob", oid))
    require((root / "dbe/store.py").is_file(), "RC1 tree missing")


def rehearse(root: Path, base: Path, pg: bool) -> dict[str, Any]:
    with ExitStack() as stack:
        loc = (
            stack.enter_context(_cluster(root / "pg", binaries()))[0]
            if pg
            else str(root / "old.db")
        )
        key = secrets.token_hex(32)
        old = json.loads(
            subprocess.check_output(
                [sys.executable, "-c", SEED],
                env=dict(
                    PATH=os.environ["PATH"], DBE_DATABASE=loc, DBE_SIGNING_KEY=key
                ),
                cwd=base,
                timeout=60,
            )
        )
        require(old["migrations"] == 3, "wrong source schema")
        store = Store(loc, key.encode())
        store.migrate()
        store.migrate()
        verify_schema(store)
        with store.transaction("test", True) as tx:
            require(
                tx.audit_valid() and digest(tx.audit()) == old["audit"], "audit changed"
            )
            report = tx.job(old["job"])["report"]
            release = tx.release(old["release"])
            require(
                digest(engine.replay(report, release, tx.key)) == old["digest"],
                "old report changed",
            )
            cached = tx.once("old-request", ["request"], lambda: None)
            require(cached["id"] == old["job"], "legacy idempotency changed")
            job = tx.enqueue(old["release"], "rule", "rule")
            count = len(tx.all("SELECT * FROM migrations"))
        require(process(store, "test", "upgraded"), "upgraded worker failed")
        with store.transaction("test", True) as tx:
            require(
                tx.job(job["id"])["report"]["metrics"]["passed"] == 7,
                "upgraded result changed",
            )
            grants.stop(tx, "dinner", grants.Stop(reason="expired"))
            require(
                not tx.jobs() and not tx.scenarios() and not tx.releases(),
                "history still listed",
            )
            require(
                tx.audit_valid() and not tx.all("SELECT * FROM requests"),
                "cache or audit mismatch",
            )
        return dict(
            backend="postgres" if pg else "sqlite",
            previous=3,
            after=count,
            old_report_digest_preserved=True,
            old_audit_prefix_preserved=True,
            legacy_idempotency_preserved_before_stop=True,
            new_run_passed=7,
            stop_hides_both=True,
        )


def main() -> None:
    with tempfile.TemporaryDirectory(prefix="dbe-upgrade-") as tmp:
        root = Path(tmp)
        base = root / "rc1"
        checkout(base)
        checks = [rehearse(root, base, pg) for pg in (False, True)]
        print(
            json.dumps(
                dict(
                    source_tree=BASE_TREE,
                    scope="synthetic local, drained queue, same signing root, old application created each fixture",
                    checks=checks,
                ),
                indent=2,
            )
        )


if __name__ == "__main__":
    main()
