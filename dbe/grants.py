"""Current examiner-side processing stops. Independent of replay's simulated clock."""

from __future__ import annotations

import hmac
from typing import Literal

from pydantic import Field

from .models import Closed
from .store import Conflict, Record, Tx, digest, now, required


class Stop(Closed):
    reason: Literal["withdrawn", "expired", "operator_hold"]


class Receipt(Closed):
    target: Literal["backups", "candidate", "exports"]
    disposition: Literal["deleted", "not_applicable"]
    evidence_sha256: str = Field(pattern="^[0-9a-f]{64}$")


def enforce(tx: Tx, sid: str) -> str:
    scope = tx.seal("processing", sid)
    if tx.one(
        "SELECT scope FROM processing_stops WHERE tenant=? AND scope=?",
        tx.tenant,
        scope,
    ):
        raise LookupError("record unavailable")
    return scope


def release_scope(tx: Tx, rid: str) -> str:
    row = required(
        tx.one(
            "SELECT scenario_id FROM releases WHERE tenant=? AND id=?", tx.tenant, rid
        )
    )
    return enforce(tx, row["scenario_id"])


def job_scope(tx: Tx, jid: str) -> str:
    row = required(
        tx.one("SELECT release_id FROM jobs WHERE tenant=? AND id=?", tx.tenant, jid)
    )
    return release_scope(tx, row["release_id"])


def status(tx: Tx, scope: str) -> Record:
    row = required(
        tx.one(
            "SELECT scenario_id,reason,stopped_at FROM processing_stops WHERE tenant=? AND scope=?",
            tx.tenant,
            scope,
        )
    )
    receipts = tx.all(
        "SELECT target,disposition,evidence_sha256,recorded_at FROM processing_receipts WHERE tenant=? AND scope=? ORDER BY target",
        tx.tenant,
        scope,
    )
    pending = {"candidate", "exports", "backups"} - {r["target"] for r in receipts}
    if row.pop("scenario_id") is not None:
        pending.add("online")
    return dict(
        **row,
        scope=scope,
        pending=sorted(pending),
        receipts=receipts,
        external_deletion_verified=False,
    )


def stop(tx: Tx, sid: str, request: Stop) -> Record:
    scope = tx.seal("processing", sid)
    previous = tx.one(
        "SELECT reason FROM processing_stops WHERE tenant=? AND scope=?",
        tx.tenant,
        scope,
    )
    if previous:
        if previous["reason"] != request.reason:
            raise Conflict("stop already recorded with a different reason")
        return status(tx, scope)
    tx.version(sid)
    tx.execute(
        "INSERT INTO processing_stops VALUES (?,?,?,?,?)",
        tx.tenant,
        scope,
        sid,
        request.reason,
        now(),
    )
    for row in tx.all(
        "SELECT id FROM releases WHERE tenant=? AND scenario_id=? AND status!='withdrawn'",
        tx.tenant,
        sid,
    ):
        tx.transition(row["id"], False)
    tx.clear_requests(sid)
    tx.log("processing.stop", scope, request.reason)
    return status(tx, scope)


def acknowledge(tx: Tx, scope: str, receipt: Receipt) -> Record:
    data = receipt.model_dump()
    current = status(tx, scope)
    for old in current["receipts"]:
        if old["target"] == receipt.target:
            if any(not hmac.compare_digest(old[k], v) for k, v in data.items()):
                raise Conflict("receipt already recorded")
            return current
    tx.execute(
        "INSERT INTO processing_receipts VALUES (?,?,?,?,?,?)",
        tx.tenant,
        scope,
        receipt.target,
        receipt.disposition,
        receipt.evidence_sha256,
        now(),
    )
    tx.log("processing.attest", scope, digest(data))
    return status(tx, scope)
