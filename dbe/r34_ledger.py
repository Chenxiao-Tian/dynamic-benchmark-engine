"""Optional R3.4 persistence. All changes run inside one tenant write transaction.

The caller supplies a trusted tenant, a metadata-only receipt and a request
covering the operation, scope and expected version. Propagate any exception
out of Store.transaction to roll back. This module never dispatches data.
"""

import base64
import hmac
import json
import re
import secrets

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from .store import Conflict, Record, Store, Tx, digest, encode, now

_DDL = (
    """CREATE TABLE IF NOT EXISTS r34_heads (
        tenant TEXT NOT NULL, scope TEXT NOT NULL, revision BIGINT NOT NULL CHECK (revision>0),
        body TEXT NOT NULL, PRIMARY KEY (tenant,scope))""",
    """CREATE TABLE IF NOT EXISTS r34_log (
        tenant TEXT NOT NULL, scope TEXT NOT NULL, revision BIGINT NOT NULL CHECK (revision>0),
        at TEXT NOT NULL, action TEXT NOT NULL, prev TEXT NOT NULL, hash TEXT NOT NULL,
        PRIMARY KEY (tenant,scope,revision))""",
    """CREATE TABLE IF NOT EXISTS r34_keys (
        tenant TEXT NOT NULL, scope TEXT NOT NULL, token TEXT NOT NULL,
        fingerprint TEXT NOT NULL, revision BIGINT NOT NULL,
        receipt TEXT NOT NULL, PRIMARY KEY (tenant,scope,token),
        FOREIGN KEY (tenant,scope,revision) REFERENCES r34_log(tenant,scope,revision))""",
)
_ZERO = "0" * 64


def install(store: Store) -> None:
    """Provision the optional tables separately from the R3.3 migrations."""
    with store.transaction("__migrations__", True) as tx:
        for sql in _DDL:
            tx.execute(sql)


def _scope(tx: Tx, order: str) -> str:
    if not order:
        raise ValueError("order required")
    # The lookup survives a misconfigured encryption key and fails at validation,
    # rather than mistaking an existing order for a new one.
    return digest(["r34/order/1", tx.tenant, order])


def _cipher(tx: Tx, scope: str, purpose: str) -> AESGCM:
    label = encode(["r34/aesgcm/1", scope, purpose]).encode()
    return AESGCM(hmac.digest(tx.key, label, "sha256"))


def _pack(tx: Tx, scope: str, purpose: str, binding: list, obj: Record) -> str:
    nonce = secrets.token_bytes(12)
    ciphertext = _cipher(tx, scope, purpose).encrypt(
        nonce, encode(obj).encode(), encode(binding).encode()
    )
    return base64.b64encode(nonce + ciphertext).decode("ascii")


def _unpack(tx: Tx, scope: str, purpose: str, binding: list, body: str) -> Record:
    try:
        raw = base64.b64decode(body, validate=True)
        data = _cipher(tx, scope, purpose).decrypt(
            raw[:12], raw[12:], encode(binding).encode()
        )
        result = json.loads(data)
        if not isinstance(result, dict):
            raise ValueError
        return result
    except (InvalidTag, ValueError, TypeError) as exc:
        raise Conflict("invalid ledger record") from exc


def _read_log(tx: Tx, scope: str, limit: int) -> list[Record]:
    records = tx.all(
        """SELECT revision,at,action,prev,hash FROM r34_log
           WHERE tenant=? AND scope=? ORDER BY revision DESC LIMIT ?""",
        tx.tenant,
        scope,
        limit,
    )
    for index, row in enumerate(records):
        payload = {k: v for k, v in row.items() if k != "hash"}
        signature = tx.seal("r34/log/1", [scope, payload])
        if row["hash"] != signature or (
            index
            and (
                row["hash"] != records[index - 1]["prev"]
                or row["revision"] != records[index - 1]["revision"] - 1
            )
        ):
            raise Conflict("invalid audit chain")
    if records and (
        (len(records) < limit and records[-1]["revision"] != 1)
        or (records[-1]["revision"] == 1 and records[-1]["prev"] != _ZERO)
    ):
        raise Conflict("incomplete audit chain")
    return records


def _head(tx: Tx, scope: str, records: list[Record]) -> tuple[int, Record | None]:
    row = tx.one(
        "SELECT revision,body FROM r34_heads WHERE tenant=? AND scope=?",
        tx.tenant,
        scope,
    )
    if not row and not records:
        return 0, None
    if not row or not records or row["revision"] != records[0]["revision"]:
        raise Conflict("inconsistent ledger head")
    binding = [row["revision"], records[0]["hash"]]
    return row["revision"], _unpack(tx, scope, "head", binding, row["body"])


def load(tx: Tx, order: str) -> tuple[int, Record | None]:
    scope = _scope(tx, order)
    return _head(tx, scope, _read_log(tx, scope, 1))


def history(tx: Tx, order: str, limit: int = 50) -> list[Record]:
    """Authenticate the requested suffix, latest first. No raw order or values."""
    if type(limit) is not int or not 1 <= limit <= 500:
        raise ValueError("limit must be 1..500")
    scope = _scope(tx, order)
    records = _read_log(tx, scope, limit)
    _head(tx, scope, records)
    return records


def _identity(tx: Tx, scope: str, key: str, request: Record) -> tuple[str, str]:
    if not key or not key.strip():
        raise ValueError("idempotency key required")
    token = tx.seal("r34/key/1", [scope, key])
    return token, tx.seal("r34/request/1", [scope, token, request])


def _lookup(
    tx: Tx, scope: str, token: str, fingerprint: str
) -> tuple[int, Record] | None:
    row = tx.one(
        """SELECT revision,fingerprint,receipt FROM r34_keys
           WHERE tenant=? AND scope=? AND token=?""",
        tx.tenant,
        scope,
        token,
    )
    if not row:
        return None
    if row["fingerprint"] != fingerprint:
        raise Conflict("idempotency key reused with different request")
    binding = [row["revision"], token, fingerprint]
    return row["revision"], _unpack(tx, scope, "receipt", binding, row["receipt"])


def cached(tx: Tx, order: str, key: str, request: Record) -> Record | None:
    scope = _scope(tx, order)
    hit = _lookup(tx, scope, *_identity(tx, scope, key, request))
    return hit[1]["receipt"] if hit else None


def _metadata(receipt: Record, order: str, version: int, action: str) -> None:
    if set(receipt) - {"order", "revision", "action", "queue_status"}:
        raise ValueError("receipt must contain only metadata")
    if (
        receipt.get("order", order) != order
        or type(receipt.get("revision", version)) is not int
        or receipt.get("revision", version) != version
        or receipt.get("action", action) != action
        or not isinstance(receipt.get("queue_status", "none"), str)
        or not re.fullmatch(
            r"[A-Za-z][A-Za-z0-9_.-]{0,63}", receipt.get("queue_status", "none")
        )
    ):
        raise ValueError("inconsistent receipt metadata")


def write(
    tx: Tx,
    order: str,
    revision: int,
    state: Record,
    action: str,
    key: str,
    request: Record,
    receipt: Record,
) -> int:
    """CAS, append and retain one encrypted idempotency receipt atomically.

    Exact retries return their original revision even if later writes exist.
    Use cached() first to recover the original metadata on retries.
    """
    if type(revision) is not int or revision < 0:
        raise ValueError("invalid prior revision")
    if not re.fullmatch(r"[A-Za-z][A-Za-z0-9_.-]{0,63}", action):
        raise ValueError("invalid audit action code")
    if not isinstance(receipt, dict) or not isinstance(state, dict):
        raise ValueError("expected JSON objects")
    scope = _scope(tx, order)
    token, fingerprint = _identity(tx, scope, key, request)
    prior = _read_log(tx, scope, 1)
    current, _ = _head(tx, scope, prior)
    hit = _lookup(tx, scope, token, fingerprint)
    envelope = {
        "receipt": receipt,
        "commitment": tx.seal("r34/effect/1", [scope, token, revision, action, state]),
    }
    if hit:
        if hit[1] != envelope:
            raise Conflict("idempotency key reused with different effect")
        return hit[0]
    if current != revision:
        raise Conflict("stale ledger revision")
    version = revision + 1
    _metadata(receipt, order, version, action)
    event = dict(
        revision=version,
        at=now(),
        action=action,
        prev=prior[0]["hash"] if prior else _ZERO,
    )
    tag = tx.seal("r34/log/1", [scope, event])
    body = _pack(tx, scope, "head", [version, tag], state)
    sealed = _pack(tx, scope, "receipt", [version, token, fingerprint], envelope)
    if revision:
        result = tx.execute(
            """UPDATE r34_heads SET revision=?,body=?
               WHERE tenant=? AND scope=? AND revision=?""",
            version,
            body,
            tx.tenant,
            scope,
            revision,
        )
    else:
        result = tx.execute(
            """INSERT INTO r34_heads(tenant,scope,revision,body)
               VALUES (?,?,?,?) ON CONFLICT (tenant,scope) DO NOTHING""",
            tx.tenant,
            scope,
            version,
            body,
        )
    if result.rowcount != 1:
        raise Conflict("stale ledger revision")
    tx.execute(
        "INSERT INTO r34_log(tenant,scope,revision,at,action,prev,hash) VALUES (?,?,?,?,?,?,?)",
        tx.tenant,
        scope,
        version,
        event["at"],
        action,
        event["prev"],
        tag,
    )
    tx.execute(
        "INSERT INTO r34_keys(tenant,scope,token,fingerprint,revision,receipt) VALUES (?,?,?,?,?,?)",
        tx.tenant,
        scope,
        token,
        fingerprint,
        version,
        sealed,
    )
    return version
