"""R3.1 synthetic pilot. Serialized tenant writes, no network or raw context payloads."""

from __future__ import annotations

import json
import secrets

from pydantic import TypeAdapter

from .context_profiles import PROFILES
from .models import ID, local_time
from .r3_contract import Binding
from .store import Conflict, LeaseLost, Record, Store, Tx, encode, now, required

_ID = TypeAdapter(ID)
_STAGES = frozenset("A B C1 C2 D1 D2 E F P R".split())
_STATES = frozenset("waiting clarify unchanged abstain blocked ready".split())
_STATUSES = _STATES | frozenset(
    """
start replan refresh stop skip ok error accepted queued claimed dispatched received
succeeded failed corrected unknown invalidated retry preview shadow approved rejected
requested draft selected""".split()
)
_REASONS = (
    _STATUSES
    | frozenset(
        """
goal_ambiguous policy_denied empty_pool no_eligible_package no_eligible_paper selected
unchanged stale_reference recheck_failed invalid_batch projection_mismatch no_evidence
pending_review stale_revision policy_changed withdrawn unknown_receipt task_started
same_event superseded revoked expired corrected timeout lease_expired grant_changed
goal_changed reference_changed no_change duplicate missing_required forbidden conflict
invalid_scope late_receipt confirmed_absent disposed ambiguous_source evidence_inactive
missing_goal unresolved_goal unresolved_evidence expectation_conflict initial_goal
missing_prior_goal source_resolved dependency_changed invalid_plan malformed_plan
unresolved_scope""".split()
    )
    | {""}
)


def _reason(code: str) -> str:
    return code if code in _REASONS else "other"


def _policy(row: Record) -> Record:
    return {
        k: row[k]
        for k in (
            "scene",
            "version",
            "status",
            "base_version",
            "rollback_of",
            "created_at",
        )
    } | {"config": json.loads(row["config"])}


def _active(tx: Tx, scene: str) -> Record | None:
    return tx.one(
        "SELECT * FROM r3_policies WHERE tenant=? AND scene=? AND status='approved'",
        tx.tenant,
        scene,
    )


def _version(tx: Tx, scene: str, version: str) -> Record:
    return required(
        tx.one(
            "SELECT * FROM r3_policies WHERE tenant=? AND scene=? AND version=?",
            tx.tenant,
            scene,
            version,
        )
    )


def _check_policy(tx: Tx, b: Binding) -> list[str]:
    active = _active(tx, b.scene)
    if b.policy_version != (active["version"] if active else "default"):
        raise Conflict("inactive policy")
    return (
        list(_policy(active)["config"]["allowed"])
        if active
        else list(PROFILES[b.scene].labels)
    )


def _task(tx: Tx, task_id: str, revision: int | None = None) -> Record | None:
    return tx.one(
        """SELECT tenant AS tenant_id,task_id,revision,scene,principal,recipient,entity,purpose,
    policy_version,grant_version,snapshot_id,trace_id,version,at,status,reason,plan_id,decision_id,invalidated,invalid_reason
    FROM r3_tasks WHERE tenant=? AND task_id=?"""
        + (" AND revision=?" if revision is not None else "")
        + " ORDER BY revision DESC LIMIT 1",
        tx.tenant,
        task_id,
        *([revision] if revision is not None else []),
    )


def _check(tx: Tx, b: Binding, *, ready: bool = False) -> Record:
    row = _task(tx, b.task_id)
    if (
        not row
        or row["invalidated"]
        or any(row[k] != v for k, v in b.model_dump().items())
    ):
        raise Conflict("stale binding")
    if ready and row["status"] != "ready":
        raise Conflict("not ready")
    _check_policy(tx, b)
    return row


def _key(tx: Tx, row: Record) -> tuple[str, str, int]:
    return tx.tenant, row["task_id"], row["revision"]


def _record(
    tx: Tx,
    row: Record,
    stage: str,
    status: str,
    reason: str = "",
    elapsed_ms: int = 0,
    at: str | None = None,
) -> None:
    if (
        stage not in _STAGES
        or status not in _STATUSES
        or type(elapsed_ms) is not int
        or not 0 <= elapsed_ms <= 2_147_483_647
    ):
        raise ValueError("invalid stage event")
    key = _key(tx, row)
    task = required(
        tx.one(
            "SELECT at FROM r3_tasks WHERE tenant=? AND task_id=? AND revision=?", *key
        )
    )
    tx.execute(
        """INSERT INTO r3_events
        SELECT ?,?,?,coalesce(max(seq),0)+1,?,?,?,?,?,? FROM r3_events
        WHERE tenant=? AND task_id=? AND revision=?""",
        *key,
        stage,
        status,
        _reason(reason),
        elapsed_ms,
        local_time(at) if at is not None else task["at"],
        now(),
        *key,
    )


def _invalidate(tx: Tx, row: Record, reason: str) -> None:
    key = _key(tx, row)
    tx.execute(
        "UPDATE r3_tasks SET invalidated=1, invalid_reason=? WHERE tenant=? AND task_id=? AND revision=?",
        _reason(reason),
        *key,
    )
    tx.execute(
        """UPDATE r3_outbox SET invalidated=1,reason=?,lease_hash=NULL,lease_until=NULL,
        status=CASE WHEN status IN ('claimed','queued') THEN 'invalidated'
        WHEN status='dispatched' THEN 'unknown' ELSE status END
        WHERE tenant=? AND task_id=? AND revision=?""",
        _reason(reason),
        *key,
    )
    tx.execute(
        """UPDATE r3_local SET disposed_at=? WHERE tenant=? AND delivery_id IN
        (SELECT delivery_id FROM r3_outbox WHERE tenant=? AND task_id=? AND revision=?) AND disposed_at IS NULL""",
        now(),
        tx.tenant,
        *key,
    )
    _record(tx, row, "P", "invalidated", reason)


def _outbox(tx: Tx, ident: str) -> Record:
    row = required(
        tx.one(
            "SELECT * FROM r3_outbox WHERE tenant=? AND delivery_id=?", tx.tenant, ident
        )
    )
    if row["status"] == "dispatched" and row["lease_until"] <= tx._clock():
        tx.execute(
            "UPDATE r3_outbox SET status='unknown' WHERE tenant=? AND delivery_id=?",
            tx.tenant,
            ident,
        )
        row["status"] = "unknown"
        _record(tx, row, "E", "unknown", "lease_expired")
    return row


def _public(row: Record) -> Record:
    return {
        k: row[k]
        for k in ("delivery_id", "task_id", "revision", "status", "attempts", "reason")
    } | {"invalidated": bool(row["invalidated"])}


def _matches(tx: Tx, row: Record, b: Binding) -> None:
    _check(tx, b, ready=True)
    if (row["task_id"], row["revision"]) != (b.task_id, b.revision) or row[
        "invalidated"
    ]:
        raise Conflict("delivery inactive")


class ContextStore:
    def __init__(self, db: Store, tenant_id: str):
        self.db = db
        self.tenant_id = _ID.validate_python(tenant_id)

    def active_policy(self, scene: str) -> Record | None:
        with self.db.transaction(self.tenant_id) as tx:
            row = _active(tx, scene)
            return _policy(row) if row else None

    def policies(self, scene: str) -> list[Record]:
        with self.db.transaction(self.tenant_id) as tx:
            return [
                _policy(row)
                for row in tx.all(
                    "SELECT * FROM r3_policies WHERE tenant=? AND scene=? ORDER BY ordinal DESC",
                    tx.tenant,
                    scene,
                )
            ]

    def draft_policy(
        self, scene: str, config: Record, actor: str, token: str
    ) -> Record:
        return self._draft(scene, config, actor, token, None)

    def rollback_policy(
        self, scene: str, version: str, actor: str, token: str
    ) -> Record:
        return self._draft(scene, {}, actor, token, version)

    def _draft(
        self, scene: str, config: Record, actor: str, token: str, rollback: str | None
    ) -> Record:
        if scene not in PROFILES or not actor or not token:
            raise ValueError("invalid draft")
        with self.db.transaction(self.tenant_id, True) as tx:
            if rollback is not None:
                source = _version(tx, scene, rollback)
                if source["status"] not in ("approved", "superseded"):
                    raise Conflict("unapproved source")
                config = _policy(source)["config"]
            allowed = config.get("allowed")
            if (
                set(config) != {"purpose", "allowed"}
                or config["purpose"] != PROFILES[scene].purpose
                or not isinstance(allowed, list)
                or not all(isinstance(k, str) for k in allowed)
                or not allowed
                or len(allowed) != len(set(allowed))
                or set(allowed) - set(PROFILES[scene].labels)
            ):
                raise ValueError("invalid policy")
            token_hash = tx.seal("r3.draft", token)
            creator = tx.seal("r3.actor", actor)
            old = tx.one(
                "SELECT * FROM r3_policies WHERE tenant=? AND scene=? AND token_hash=?",
                tx.tenant,
                scene,
                token_hash,
            )
            if old:
                if (old["config"], old["creator"], old["rollback_of"]) != (
                    encode(config),
                    creator,
                    rollback,
                ):
                    raise Conflict("draft token reused")
                return _policy(old)
            active = _active(tx, scene)
            version = "p" + secrets.token_hex(12)
            tx.execute(
                """INSERT INTO r3_policies(tenant,scene,version,ordinal,status,config,base_version,rollback_of,created_at,creator,token_hash)
                SELECT ?,?,?,coalesce(max(ordinal),0)+1,'draft',?,?,?,?,?,? FROM r3_policies WHERE tenant=? AND scene=?""",
                tx.tenant,
                scene,
                version,
                encode(config),
                active["version"] if active else None,
                rollback,
                now(),
                creator,
                token_hash,
                tx.tenant,
                scene,
            )
            return _policy(_version(tx, scene, version))

    def request_policy(self, scene: str, version: str, actor: str) -> Record:
        return self._review(scene, version, actor, False)

    def approve_policy(self, scene: str, version: str, actor: str) -> Record:
        return self._review(scene, version, actor, True)

    def _review(self, scene: str, version: str, actor: str, approve: bool) -> Record:
        if not actor:
            raise ValueError("missing reviewer")
        with self.db.transaction(self.tenant_id, True) as tx:
            row = _version(tx, scene, version)
            active = _active(tx, scene)
            reviewer = tx.seal("r3.actor", actor)
            if approve and reviewer in (row["creator"], row["requester"]):
                raise Conflict("independent approval required")
            if (row["status"], row["base_version"]) != (
                "requested" if approve else "draft",
                active["version"] if active else None,
            ):
                raise Conflict("inactive draft")
            if approve:
                tx.execute(
                    "UPDATE r3_policies SET status='superseded' WHERE tenant=? AND scene=? AND status='approved'",
                    tx.tenant,
                    scene,
                )
                tx.execute(
                    "UPDATE r3_policies SET status='approved',approver=? WHERE tenant=? AND scene=? AND version=?",
                    reviewer,
                    tx.tenant,
                    scene,
                    version,
                )
                for task in tx.all(
                    "SELECT task_id,revision FROM r3_tasks WHERE tenant=? AND scene=? AND invalidated=0",
                    tx.tenant,
                    scene,
                ):
                    _invalidate(tx, task, "policy_changed")
            else:
                tx.execute(
                    "UPDATE r3_policies SET status='requested',requester=? WHERE tenant=? AND scene=? AND version=?",
                    reviewer,
                    tx.tenant,
                    scene,
                    version,
                )
            return _policy(_version(tx, scene, version))

    def current(self, task_id: str) -> Record | None:
        with self.db.transaction(self.tenant_id) as tx:
            row = _task(tx, task_id)
            if row and row["invalidated"]:
                row.update(status="blocked", reason=row["invalid_reason"])
            return row

    def advance(
        self,
        binding: Binding,
        expected_revision: int,
        event_id: str,
        at: str,
        status: str = "waiting",
        reason: str = "",
    ) -> bool:
        b = binding
        at = local_time(at)
        profile = PROFILES[b.scene]
        if (b.tenant_id, b.recipient, b.purpose) != (
            self.tenant_id,
            profile.recipient,
            profile.purpose,
        ):
            raise Conflict("scope mismatch")
        if status not in _STATES - {"ready"} or not event_id:
            raise ValueError("invalid task event")
        with self.db.transaction(self.tenant_id, True) as tx:
            event_hash = tx.seal("r3.event", event_id)
            request_hash = tx.seal(
                "r3.request",
                [b.model_dump(exclude={"revision", "trace_id"}), at, status, reason],
            )
            prior = tx.one(
                "SELECT request_hash FROM r3_tasks WHERE tenant=? AND task_id=? AND event_hash=?",
                tx.tenant,
                b.task_id,
                event_hash,
            )
            if prior:
                if prior["request_hash"] != request_hash:
                    raise Conflict("event reused")
                return False
            _check_policy(tx, b)
            current = _task(tx, b.task_id)
            if (
                current["revision"] if current else 0
            ) != expected_revision or b.revision != expected_revision + 1:
                raise Conflict("stale revision")
            if current:
                if at < current["at"] or any(
                    current[k] != getattr(b, k)
                    for k in ("scene", "principal", "recipient", "entity", "purpose")
                ):
                    raise Conflict("task binding changed or time reversed")
                if not current["invalidated"]:
                    _invalidate(tx, current, "superseded")
            tx.execute(
                """INSERT INTO r3_tasks(tenant,task_id,revision,previous,scene,principal,recipient,entity,purpose,
                policy_version,grant_version,snapshot_id,trace_id,version,event_hash,request_hash,at,status,reason,recorded_at)
                VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                tx.tenant,
                b.task_id,
                b.revision,
                expected_revision or None,
                b.scene,
                b.principal,
                b.recipient,
                b.entity,
                b.purpose,
                b.policy_version,
                b.grant_version,
                b.snapshot_id,
                b.trace_id,
                b.version,
                event_hash,
                request_hash,
                at,
                status,
                _reason(reason),
                now(),
            )
            _record(tx, b.model_dump(), "B", status, reason)
            return True

    def decide(
        self,
        binding: Binding,
        status: str,
        reason: str,
        plan_id: str = "",
        decision_id: str = "",
    ) -> None:
        if status not in _STATES or (
            status == "ready" and not (plan_id and decision_id)
        ):
            raise ValueError("invalid decision")
        for value in (plan_id, decision_id):
            if value:
                _ID.validate_python(value)
        with self.db.transaction(self.tenant_id, True) as tx:
            row = _check(tx, binding)
            if status == "ready" and tx.one(
                """SELECT revision FROM r3_tasks
                   WHERE tenant=? AND task_id=? AND grant_version=?
                   AND invalid_reason='revoked' LIMIT 1""",
                tx.tenant,
                binding.task_id,
                binding.grant_version,
            ):
                raise Conflict("grant version retired")
            if row["status"] != "waiting" or row["decision_id"] or row["plan_id"]:
                raise Conflict("decision frozen")
            tx.execute(
                "UPDATE r3_tasks SET status=?,reason=?,plan_id=?,decision_id=? WHERE tenant=? AND task_id=? AND revision=?",
                status,
                _reason(reason),
                plan_id,
                decision_id,
                *_key(tx, row),
            )
            _record(tx, row, "P", status, reason)

    def invalidate(self, binding: Binding, reason: str) -> None:
        with self.db.transaction(self.tenant_id, True) as tx:
            if reason != "revoked":
                _invalidate(tx, _check(tx, binding), reason)
                return
            # A delayed revocation can arrive after a refresh. Bind it to a
            # real historical revision and fence any successor on that grant.
            target = _task(tx, binding.task_id, binding.revision)
            if not target or any(
                target[k] != v for k, v in binding.model_dump().items()
            ):
                raise Conflict("unknown grant binding")
            if target["invalid_reason"] != "revoked":
                _invalidate(tx, target, reason)
            head = _task(tx, binding.task_id)
            if (
                head
                and not head["invalidated"]
                and head["grant_version"] == binding.grant_version
            ):
                _invalidate(tx, head, reason)

    def event(
        self,
        binding: Binding,
        stage: str,
        status: str,
        reason: str = "",
        elapsed_ms: int = 0,
        at: str | None = None,
    ) -> None:
        with self.db.transaction(self.tenant_id, True) as tx:
            _record(tx, _check(tx, binding), stage, status, reason, elapsed_ms, at)

    def enqueue(
        self,
        binding: Binding,
        plan_id: str,
        decision_id: str,
        projection: Record,
        delivery_id: str | None = None,
    ) -> Record:
        with self.db.transaction(self.tenant_id, True) as tx:
            row = _check(tx, binding, ready=True)
            if (plan_id, decision_id) != (row["plan_id"], row["decision_id"]):
                raise Conflict("decision mismatch")
            if (
                not projection
                or set(projection) - set(_check_policy(tx, binding))
                or any(
                    not isinstance(v, str) or not 1 <= len(v) <= 1000
                    for v in projection.values()
                )
            ):
                raise Conflict("invalid projection")
            key = _key(tx, row)
            fingerprint = tx.seal("r3.projection", projection)
            ident = (
                tx.seal("r3.delivery", [*key, decision_id])
                if delivery_id is None
                else _ID.validate_python(delivery_id)
            )
            old = tx.one(
                "SELECT * FROM r3_outbox WHERE tenant=? AND task_id=? AND revision=?",
                *key,
            )
            if old:
                if old["delivery_id"] != ident or old["projection_hash"] != fingerprint:
                    raise Conflict("delivery changed")
                return _public(_outbox(tx, ident))
            if tx.one(
                "SELECT delivery_id FROM r3_outbox WHERE tenant=? AND delivery_id=?",
                tx.tenant,
                ident,
            ):
                raise Conflict("delivery id reused")
            tx.execute(
                """INSERT INTO r3_outbox(tenant,task_id,revision,delivery_id,projection_hash,status,created_at)
                VALUES(?,?,?,?,?,'queued',?)""",
                *key,
                ident,
                fingerprint,
                now(),
            )
            _record(tx, row, "E", "queued")
            return _public(_outbox(tx, ident))

    def delivery(self, delivery_id: str) -> Record:
        with self.db.transaction(self.tenant_id, True) as tx:
            return _public(_outbox(tx, delivery_id))

    def claim(
        self, delivery_id: str, worker: str, lease_seconds: int = 120
    ) -> Record | None:
        if (
            not worker
            or type(lease_seconds) is not int
            or not 1 <= lease_seconds <= 3600
        ):
            raise ValueError("invalid lease")
        with self.db.transaction(self.tenant_id, True) as tx:
            row = _outbox(tx, delivery_id)
            clock = tx._clock()
            if row["invalidated"] or not (
                row["status"] == "queued"
                or (row["status"] == "claimed" and row["lease_until"] <= clock)
            ):
                return None
            token = tx.seal("r3.claim", [worker, secrets.token_hex(24)])
            tx.execute(
                """UPDATE r3_outbox SET lease_hash=?, lease_until=?, status='claimed',attempts=attempts+1
                WHERE tenant=? AND delivery_id=?""",
                tx.seal("r3.lease", token),
                clock + lease_seconds,
                tx.tenant,
                delivery_id,
            )
            _record(tx, row, "E", "claimed")
            return _public(_outbox(tx, delivery_id)) | {"lease_token": token}

    def dispatch(
        self, binding: Binding, delivery_id: str, lease_token: str, projection: Record
    ) -> Record:
        with self.db.transaction(self.tenant_id, True) as tx:
            row = _outbox(tx, delivery_id)
            _matches(tx, row, binding)
            if (
                row["status"] != "claimed"
                or row["lease_hash"] != tx.seal("r3.lease", lease_token)
                or row["lease_until"] <= tx._clock()
            ):
                raise LeaseLost("expired or replaced lease")
            if tx.seal("r3.projection", projection) != row["projection_hash"]:
                raise Conflict("delivery changed")
            tx.execute(
                "UPDATE r3_outbox SET status='dispatched' WHERE tenant=? AND delivery_id=?",
                tx.tenant,
                delivery_id,
            )
            _record(tx, row, "E", "dispatched")
            return _public(_outbox(tx, delivery_id))

    def unknown(self, delivery_id: str, lease_token: str) -> Record:
        with self.db.transaction(self.tenant_id, True) as tx:
            row = _outbox(tx, delivery_id)
            if row["status"] not in ("dispatched", "unknown") or row[
                "lease_hash"
            ] != tx.seal("r3.lease", lease_token):
                raise LeaseLost("invalid in-flight lease")
            if row["status"] == "dispatched":
                tx.execute(
                    "UPDATE r3_outbox SET status='unknown' WHERE tenant=? AND delivery_id=?",
                    tx.tenant,
                    delivery_id,
                )
                _record(tx, row, "E", "unknown", "timeout")
            return _public(_outbox(tx, delivery_id))

    def retry(
        self, binding: Binding, delivery_id: str, *, confirmed_absent: bool
    ) -> Record:
        with self.db.transaction(self.tenant_id, True) as tx:
            row = _outbox(tx, delivery_id)
            _matches(tx, row, binding)
            if (
                confirmed_absent is not True
                or row["status"] != "unknown"
                or tx.one(
                    "SELECT delivery_id FROM r3_local WHERE tenant=? AND delivery_id=?",
                    tx.tenant,
                    delivery_id,
                )
            ):
                raise Conflict("retry not permitted")
            tx.execute(
                "UPDATE r3_outbox SET status='queued',lease_hash=NULL,lease_until=NULL WHERE tenant=? AND delivery_id=?",
                tx.tenant,
                delivery_id,
            )
            _record(tx, row, "E", "retry", "confirmed_absent")
            return _public(_outbox(tx, delivery_id))

    def receive_local(self, delivery_id: str, projection: Record) -> bool:
        with self.db.transaction(self.tenant_id, True) as tx:
            row = _outbox(tx, delivery_id)
            if (
                row["invalidated"]
                or tx.seal("r3.projection", projection) != row["projection_hash"]
            ):
                raise Conflict("delivery changed")
            if tx.one(
                "SELECT delivery_id FROM r3_local WHERE tenant=? AND delivery_id=?",
                tx.tenant,
                delivery_id,
            ):
                return False
            if row["status"] not in ("dispatched", "unknown"):
                raise Conflict("not dispatched")
            tx.execute(
                "INSERT INTO r3_local(tenant,delivery_id,received_at) VALUES(?,?,?)",
                tx.tenant,
                delivery_id,
                now(),
            )
            _record(tx, row, "R", "received")
            return True

    def local_received(self, delivery_id: str) -> bool:
        with self.db.transaction(self.tenant_id) as tx:
            return (
                tx.one(
                    "SELECT delivery_id FROM r3_local WHERE tenant=? AND delivery_id=?",
                    tx.tenant,
                    delivery_id,
                )
                is not None
            )

    def receipt(self, delivery_id: str, receipt_id: str, status: str) -> Record:
        if (
            status not in ("received", "succeeded", "failed", "corrected")
            or not receipt_id
        ):
            raise ValueError("invalid receipt")
        with self.db.transaction(self.tenant_id, True) as tx:
            row = _outbox(tx, delivery_id)
            fingerprint = tx.seal("r3.receipt", receipt_id)
            prior = tx.one(
                "SELECT * FROM r3_receipts WHERE tenant=? AND receipt_hash=?",
                tx.tenant,
                fingerprint,
            )
            if prior:
                if (prior["status"], prior["delivery_id"]) != (status, delivery_id):
                    raise Conflict("receipt reused")
                return _public(row)
            state = row["status"]
            if state == status or (
                status == "received" and state in ("failed", "succeeded", "corrected")
            ):
                return _public(row)
            if state not in ("dispatched", "unknown", "received") and not (
                status == "corrected" and state in ("succeeded", "failed")
            ):
                raise Conflict("invalid receipt transition")
            tx.execute(
                "INSERT INTO r3_receipts VALUES(?,?,?,?,?)",
                tx.tenant,
                delivery_id,
                fingerprint,
                status,
                now(),
            )
            tx.execute(
                "UPDATE r3_outbox SET status=?,lease_hash=NULL,lease_until=NULL WHERE tenant=? AND delivery_id=?",
                status,
                tx.tenant,
                delivery_id,
            )
            _record(tx, row, "E", status, "late_receipt" if row["invalidated"] else "")
            return _public(_outbox(tx, delivery_id))

    def events(self, task_id: str, revision: int | None = None) -> list[Record]:
        """Internal evaluation projection. Never exposed through the merchant API."""
        with self.db.transaction(self.tenant_id) as tx:
            rows = tx.all(
                """SELECT e.revision,e.seq,e.stage,e.status,e.reason,e.elapsed_ms,e.event_at,e.recorded_at,
                    t.version,t.scene,t.policy_version,t.trace_id,t.snapshot_id,t.grant_version,t.plan_id,t.decision_id,o.delivery_id
                FROM r3_events e JOIN r3_tasks t USING(tenant,task_id,revision)
                LEFT JOIN r3_outbox o USING(tenant,task_id,revision)
                WHERE e.tenant=? AND e.task_id=?"""
                + (" AND e.revision=?" if revision is not None else "")
                + " ORDER BY e.revision,e.seq",
                tx.tenant,
                task_id,
                *([revision] if revision is not None else []),
            )
            for item in rows:
                for key in (
                    "trace_id",
                    "snapshot_id",
                    "grant_version",
                    "plan_id",
                    "decision_id",
                    "delivery_id",
                ):
                    item[key] = (
                        tx.seal("r3.audit." + key, item[key]) if item[key] else None
                    )
            return rows

    def summary(self, scene: str, policy_version: str | None = None) -> Record:
        with self.db.transaction(self.tenant_id) as tx:
            rows = tx.all(
                """SELECT t.status, count(*) AS n,
                sum(CASE WHEN o.status IN ('succeeded','failed','corrected') THEN 0 ELSE 1 END) AS unknown_count,
                sum((SELECT max(e.elapsed_ms) FROM r3_events e WHERE e.tenant=t.tenant AND e.task_id=t.task_id AND e.revision=t.revision)) AS total_ms
                FROM r3_tasks t LEFT JOIN r3_outbox o ON t.tenant=o.tenant AND t.task_id=o.task_id AND t.revision=o.revision
                WHERE t.tenant=? AND t.scene=?"""
                + (" AND t.policy_version=?" if policy_version is not None else "")
                + " GROUP BY t.status",
                tx.tenant,
                scene,
                *([policy_version] if policy_version is not None else []),
            )
        n = sum(r["n"] for r in rows)
        if 0 < n < 5:
            return dict(
                n=None, suppressed=True, counts={}, mean_ms=None, unassessed=None
            )
        return dict(
            n=n,
            suppressed=False,
            counts={r["status"]: r["n"] for r in rows},
            mean_ms=round(float(sum(r["total_ms"] for r in rows)) / n, 2)
            if n
            else None,
            unassessed=int(sum(r["unknown_count"] for r in rows)),
        )
