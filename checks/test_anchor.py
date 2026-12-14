"""An old but valid backup must not replace a more recent witnessed history."""

from __future__ import annotations

import hashlib
import json
import os
import secrets

import pytest

from dbe import anchor
from dbe.store import Store, encode


@pytest.fixture(
    params=["sqlite"] + (["postgres"] if os.getenv("DBE_TEST_POSTGRES") else [])
)
def db(request, tmp_path):
    location = (
        str(tmp_path / "demo.db")
        if request.param == "sqlite"
        else os.environ["DBE_TEST_POSTGRES"]
    )
    store = Store(location, secrets.token_bytes(32))
    store.migrate()
    return store, "tenant_" + secrets.token_hex(8)


def test_historical_prefix_and_continuation(db, tmp_path):
    store, tenant = db
    private = tmp_path / "witness"
    public = anchor.keygen(private)
    assert private.stat().st_mode & 0o777 == 0o600
    first, last = tmp_path / "a", tmp_path / "b"
    with pytest.raises(ValueError, match="empty"):
        anchor.create(store, tenant, private, public, first, previous=None)
    with store.transaction(tenant, True) as tx:
        tx.log("release.publish", "synthetic-id", "confidential-reason")
    pin = anchor.create(store, tenant, private, public, first, previous=None)
    assert hashlib.sha256(first.read_bytes()).hexdigest() == pin
    for name in (tenant, "synthetic-id", "confidential-reason", public):
        assert name not in first.read_text()
    with store.transaction(tenant, True) as tx:
        for i in range(540):
            tx.log("review.reviewed", str(i), "synthetic")
    assert anchor.verify(store, tenant, public, first, pin) == 541
    final = anchor.create(store, tenant, private, public, last, previous=(first, pin))
    assert anchor.inspect(tenant, public, last, final).previous == pin
    assert anchor.verify(store, tenant, public, last, final) == 541
    with pytest.raises(ValueError, match="digest"):
        anchor.verify(store, tenant, public, first, final)
    with store.transaction(tenant, True) as tx:
        tx.execute("DELETE FROM audit WHERE tenant=? AND seq>1", tenant)
        assert tx.audit_valid()
    with pytest.raises(ValueError, match="rollback"):
        anchor.verify(store, tenant, public, last, final)
    with pytest.raises(ValueError, match="rollback"):
        anchor.create(
            store, tenant, private, public, tmp_path / "c", previous=(last, final)
        )
    with store.transaction(tenant, True) as tx:
        for i in range(540):
            tx.log("run.cancel", str(i), "different history")
        assert tx.audit_valid()
    with pytest.raises(ValueError, match="diverged"):
        anchor.verify(store, tenant, public, last, final)


def test_scope_trust_and_immutable_output(db, tmp_path):
    store, tenant = db
    private = tmp_path / "witness"
    public = anchor.keygen(private)
    wrong = anchor.keygen(tmp_path / "other")
    path = tmp_path / "a"
    for name in (tenant, tenant + "2"):
        with store.transaction(name, True) as tx:
            tx.log("release.publish", "synthetic-id", "synthetic")
    with pytest.raises(ValueError, match="identity"):
        anchor.create(store, tenant, private, wrong, path, previous=None)
    pin = anchor.create(store, tenant, private, public, path, previous=None)
    with pytest.raises(FileExistsError):
        anchor.keygen(private)
    with pytest.raises(FileExistsError):
        anchor.create(store, tenant, private, public, path, previous=None)
    with pytest.raises(ValueError, match="tenant"):
        anchor.verify(store, tenant + "2", public, path, pin)
    with pytest.raises(ValueError, match="signature"):
        anchor.verify(store, tenant, wrong, path, pin)
    changed = json.loads(path.read_bytes())
    changed["statement"]["seq"] = 2
    altered = tmp_path / "altered"
    altered.write_text(encode(changed) + "\n")
    with pytest.raises(ValueError, match="signature"):
        anchor.inspect(
            tenant, public, altered, hashlib.sha256(altered.read_bytes()).hexdigest()
        )
    assert anchor.verify(store, tenant, public, path, pin) == 1


@pytest.mark.parametrize("seq", [1, 2])
def test_all_records_checked_even_after_anchor(db, tmp_path, seq):
    store, tenant = db
    private = tmp_path / "witness"
    public = anchor.keygen(private)
    path = tmp_path / "a"
    with store.transaction(tenant, True) as tx:
        tx.log("release.publish", "synthetic-id", "synthetic")
    pin = anchor.create(store, tenant, private, public, path, previous=None)
    with store.transaction(tenant, True) as tx:
        tx.log("run.cancel", "other", "synthetic")
        tx.execute(
            "UPDATE audit SET reason=? WHERE tenant=? AND seq=?", "wrong", tenant, seq
        )
    with pytest.raises(ValueError, match="chain"):
        anchor.verify(store, tenant, public, path, pin)
    with pytest.raises(ValueError, match="chain"):
        anchor.create(store, tenant, private, public, tmp_path / "new", previous=None)


def test_restored_history_replayed_without_fresh_calls():
    from probes.restore_drill import drill

    result = drill(postgres=False)
    assert result["rollback_refused"] is True
    assert result["processing_stop_preserved"] is True
    assert result["current_seq"] > result["old_seq"] > 0
    assert result["regraded"] == 7
    assert result["extra_calls"] == 0


def test_commands_separate_offline_inspection_and_database_check(
    tmp_path, monkeypatch, capsys
):
    import sys

    tenant = "demo"
    db_path = tmp_path / "cli.db"
    store = Store(str(db_path))
    store.migrate()
    with store.transaction(tenant, True) as tx:
        tx.log("run.claim", "synthetic", "sensitive")
    monkeypatch.delenv("DBE_SIGNING_KEY", raising=False)
    monkeypatch.setenv("DBE_DATABASE", str(db_path))

    def execute(*args):
        monkeypatch.setattr(sys, "argv", ["dbe.anchor", *map(str, args)])
        anchor.main()
        return json.loads(capsys.readouterr().out)

    key, path = tmp_path / "private", tmp_path / "a"
    pub = execute("keygen", "--private", key)["public_key"]
    common = ["--tenant", tenant, "--public-key", pub, "--file", path]
    pin = execute("create", "--private", key, "--initial", *common)["sha256"]
    assert execute("verify", "--sha256", pin, *common)["database_checked"]
    monkeypatch.setenv("DBE_DATABASE", str(tmp_path / "missing"))
    assert not execute("inspect", "--sha256", pin, *common)["database_checked"]
    with pytest.raises(SystemExit):
        execute("verify", "--sha256", pin, *common)
    assert not (tmp_path / "missing").exists()
