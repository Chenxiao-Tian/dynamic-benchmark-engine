"""R3.4 transaction invariants; optional second run on DBE_TEST_POSTGRES."""

import os
import secrets
from concurrent.futures import ThreadPoolExecutor

import pytest

from dbe.r34_ledger import cached, history, install, load, write
from dbe.store import Conflict, Store

BACKENDS = ["sqlite"] + (["postgres"] if os.getenv("DBE_TEST_POSTGRES") else [])
ORDER = "private-order-17"
TOKEN = "private-idempotency-key"
STATE = {"data": ["contact-secret-blue"]}
REQUEST = {"claimed": "request-secret-green"}
RECEIPT = {"order": ORDER, "revision": 1, "action": "open", "queue_status": "queued"}


@pytest.fixture(params=BACKENDS)
def db(request, tmp_path):
    path = (
        str(tmp_path / "test.db")
        if request.param == "sqlite"
        else os.environ["DBE_TEST_POSTGRES"]
    )
    key = secrets.token_bytes(32)
    store = Store(path, key)
    install(store)
    install(store)
    return store, "test-" + secrets.token_hex(12), key


def first(tx):
    return write(tx, ORDER, 0, STATE, "open", TOKEN, REQUEST, RECEIPT)


def test_restart_history_and_no_plaintext(db):
    store, tenant, key = db
    with store.transaction(tenant, True) as tx:
        assert load(tx, ORDER) == (0, None)
        assert history(tx, ORDER) == []
        assert cached(tx, ORDER, TOKEN, REQUEST) is None
        assert first(tx) == first(tx) == 1
    reopened = Store(store.location, key)
    with reopened.transaction(tenant, True) as tx:
        assert load(tx, ORDER) == (1, STATE)
        assert (
            write(tx, ORDER, 1, {"new": 1}, "change", "next", {}, {"revision": 2}) == 2
        )
        assert first(tx) == 1
        assert cached(tx, ORDER, TOKEN, REQUEST) == RECEIPT
        assert load(tx, ORDER) == (2, {"new": 1})
        records = history(tx, ORDER)
        assert [r["revision"] for r in records] == [2, 1]
        assert history(tx, ORDER, 1) == records[:1]
        assert records[0]["prev"] == records[1]["hash"]
        for table in ("r34_heads", "r34_keys", "r34_log"):
            data = str(tx.all(f"SELECT * FROM {table} WHERE tenant=?", tenant))
            for secret in [
                ORDER,
                TOKEN,
                STATE["data"][0],
                REQUEST["claimed"],
                "queued",
            ]:
                assert secret not in data
    with (
        pytest.raises(Conflict),
        Store(store.location, b"X" * 32).transaction(tenant) as tx,
    ):
        load(tx, ORDER)


def test_reject_stale_and_reuse_with_modified_request_or_effect(db):
    store, tenant, _ = db
    with store.transaction(tenant, True) as tx:
        first(tx)
        with pytest.raises(Conflict):
            cached(tx, ORDER, TOKEN, {"changed": True})
        with pytest.raises(Conflict):
            write(tx, ORDER, 0, {}, "open", TOKEN, REQUEST, RECEIPT)
        with pytest.raises(Conflict):
            write(tx, ORDER, 0, STATE, "open", TOKEN, REQUEST, {})
        with pytest.raises(Conflict):
            write(tx, ORDER, 1, STATE, "open", TOKEN, REQUEST, RECEIPT)
        with pytest.raises(Conflict):
            write(tx, ORDER, 0, STATE, "change", TOKEN, REQUEST, RECEIPT)
        with pytest.raises(Conflict):
            write(tx, ORDER, 0, {}, "open", "fresh", {}, {})
        with pytest.raises(ValueError):
            write(tx, ORDER, 1, {}, "change", "fresh", {}, {"value": "secret"})
        assert load(tx, ORDER) == (1, STATE)
        assert len(history(tx, ORDER)) == 1


def test_rollback_after_log_insertion(db, monkeypatch):
    store, tenant, _ = db
    with store.transaction(tenant, True) as tx:
        first(tx)
    with (
        pytest.raises(RuntimeError, match="fault"),
        store.transaction(tenant, True) as tx,
    ):
        execute = tx.execute

        def broken(sql, *args):
            if "INSERT INTO r34_keys" in sql:
                raise RuntimeError("fault")
            return execute(sql, *args)

        monkeypatch.setattr(tx, "execute", broken)
        write(tx, ORDER, 1, {}, "change", "next", {}, {})
    with store.transaction(tenant) as tx:
        assert load(tx, ORDER) == (1, STATE)
        assert len(history(tx, ORDER)) == 1
        assert cached(tx, ORDER, "next", {}) is None


def test_cross_tenant_transplant_and_order_isolation(db):
    store, tenant, _ = db
    with store.transaction(tenant, True) as tx:
        first(tx)
        body = tx.one("SELECT body FROM r34_heads WHERE tenant=?", tenant)["body"]
        assert load(tx, "other") == (0, None)
        assert cached(tx, "other", TOKEN, REQUEST) is None
    with store.transaction(tenant + "-b", True) as tx:
        assert load(tx, ORDER) == (0, None)
        assert cached(tx, ORDER, TOKEN, REQUEST) is None
        first(tx)
        tx.execute("UPDATE r34_heads SET body=? WHERE tenant=?", body, tx.tenant)
        with pytest.raises(Conflict):
            load(tx, ORDER)


@pytest.mark.parametrize("corruption", ["head", "log", "receipt", "gap"])
def test_tampering_detected(db, corruption):
    store, tenant, _ = db
    with store.transaction(tenant, True) as tx:
        first(tx)
        write(tx, ORDER, 1, {}, "change", "next", {}, {})
        if corruption == "receipt":
            tx.execute("UPDATE r34_keys SET receipt='bad' WHERE tenant=?", tenant)
            with pytest.raises(Conflict):
                cached(tx, ORDER, TOKEN, REQUEST)
        else:
            sql = {
                "head": "UPDATE r34_heads SET body='bad' WHERE tenant=?",
                "log": "UPDATE r34_log SET action='other' WHERE tenant=? AND revision=1",
                "gap": "DELETE FROM r34_heads WHERE tenant=?",
            }[corruption]
            tx.execute(sql, tenant)
            with pytest.raises(Conflict):
                history(tx, ORDER)


@pytest.mark.parametrize("retry", [False, True])
def test_concurrent_cas_and_idempotence(db, retry):
    store, tenant, _ = db

    def run(i):
        try:
            with store.transaction(tenant, True) as tx:
                if retry:
                    return first(tx)
                return write(tx, ORDER, 0, {"i": i}, "open", str(i), {"i": i}, {})
        except Conflict:
            return 0

    with ThreadPoolExecutor(max_workers=6) as pool:
        results = list(pool.map(run, range(6)))
    assert sum(results) == (6 if retry else 1)
    with store.transaction(tenant) as tx:
        assert len(history(tx, ORDER)) == 1
        assert load(tx, ORDER)[0] == 1
