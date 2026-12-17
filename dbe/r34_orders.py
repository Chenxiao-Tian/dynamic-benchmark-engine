"""R3.4 order transitions in a tenant transaction. No real merchant transport."""

from __future__ import annotations

from copy import deepcopy
from typing import Any

from pydantic import Field

from . import r34
from . import r34_ledger as ledger
from .context_types import Candidate
from .models import ID, Closed, Observation, Time
from .store import Conflict, Record, Tx, required

MAX_ACTIVE = 32


class Revision(Closed):
    revision: int = Field(ge=1)


class Advance(Revision):
    at: Time
    updates: list[Observation] = Field(default_factory=list, max_length=128)
    consent_digests: dict[ID, str] = Field(default_factory=dict, max_length=128)


class Submit(Revision):
    plan_id: str = Field(pattern=r"^[0-9a-f]{64}$")
    candidates: list[Candidate] = Field(min_length=1, max_length=80)


class Publication(Closed):
    recipient: ID
    purpose: ID
    base: ID
    version: ID
    at: Time
    definition: dict[str, Any]
    revisions: dict[ID, int] = Field(min_length=1, max_length=MAX_ACTIVE)


def _group(tx: Tx, recipient: str, purpose: str) -> str:
    return "group-" + tx.seal("r34-group", [recipient, purpose])


def example(name: str) -> Record:
    from probes.r34_examples import cases

    for c in cases():
        if c["id"] == name:
            return c
    raise LookupError("case unavailable")


def _demo(c: Record, index: int) -> Record:
    from probes.r34_replay import task_for

    if index >= len(c["steps"]):
        raise Conflict("end of timeline")
    return r34.Review.model_validate(task_for(c, c["steps"][index])).model_dump()


def _receipt(order, rev, action, queue):
    return dict(order=order, revision=rev + 1, action=action, queue_status=queue)


def _save(tx, oid, rev, state, action, key, payload):
    queue = state.get("queue", {}).get("status", "empty")
    receipt = _receipt(oid, rev, action, queue)
    ledger.write(tx, oid, rev, state, action, key, payload, receipt)
    return receipt


def _initial(task: Record, case_id: str | None) -> Record:
    plan = r34.prepare(task)
    return dict(
        task=task,
        case_id=case_id,
        index=0,
        queue={"status": "empty", "reason": ""},
        trigger=r34.trigger(None, plan),
        added=sorted(plan["eligible"]),
        retained=[],
        removed=[],
    )


def create(
    tx: Tx, key: str, *, case_id: str | None = None, task: r34.Review | None = None
) -> Record:
    if case_id:
        request: Record = dict(action="demo", case=case_id)
        oid = "d-" + tx.seal("demo", key)[:32]
    elif task:
        request = dict(action="create", task=task.model_dump())
        oid = (
            "o-"
            + tx.seal(
                "order", [task.recipient, task.purpose, task.principal, task.booking]
            )[:32]
        )
    else:
        raise ValueError("missing task")
    if prior := ledger.cached(tx, oid, key, request):
        return prior
    if ledger.load(tx, oid)[0]:
        raise Conflict("existing order")
    if task:
        if any(
            o.available_at > task.as_of or o.kind == "policy" for o in task.observations
        ):
            raise ValueError("start from a current approved catalog and visible prefix")
        gid = _group(tx, task.recipient, task.purpose)
        n, group = ledger.load(tx, gid)
        if group is None:
            group = dict(
                orders=[],
                merchant=task.merchant,
                version=task.merchant["initial_version"],
                at=None,
            )
        expected = dict(group["merchant"], initial_version=group["version"])
        if expected != task.merchant or (group["at"] and task.as_of < group["at"]):
            raise Conflict("catalog mismatch or outdated clock")
        if group["at"] and any(
            o.kind == "consent"
            and o.entity == task.booking
            and o.occurred_at < group["at"]
            for o in task.observations
        ):
            raise Conflict("consent predates the initial publication")
        if len(group["orders"]) >= MAX_ACTIVE:
            raise Conflict("active pilot capacity reached")
        group["orders"].append(oid)
        _save(tx, gid, n, group, "register", "register-" + oid, dict(register=oid))
        state = _initial(task.model_dump(), None)
        state["initial_publication"] = group["at"]
    else:
        assert case_id
        state = _initial(_demo(example(case_id), 0), case_id)
    return _save(tx, oid, 0, state, request["action"], key, request)


def _run(
    q: Record, plan_id: str, candidates: list[Record], later: Record | None = None
) -> Record:
    old_ids = {o["id"] for o in q["observations"]}
    end = later or q
    extra = [o for o in end["observations"] if o["id"] not in old_ids]
    grants = {
        k: v for k, v in end["consent_digests"].items() if k not in q["consent_digests"]
    }
    return r34.evaluate(
        dict(
            task=q,
            expected_plan_id=plan_id,
            candidates=candidates,
            recheck_at=end["as_of"],
            updates=extra,
            update_consent_digests=grants,
        )
    )


def _transition(state: Record, new: Record) -> None:
    old = state["task"]
    if old["as_of"] >= new["as_of"]:
        raise Conflict("clock must advance")
    prev, cur = r34.prepare(old), r34.prepare(new)
    a, b = prev["eligible"], cur["eligible"]
    queue = state["queue"]
    if queue["status"] == "queued":
        # New definitions are immutable additions. No future observation can change
        # the old plan. Replay every interval before carrying a queued packet.
        start = dict(old, merchant=new["merchant"])
        verdict = _run(start, queue["plan_id"], [queue["candidate"]], new)
        if verdict["status"] != "ready":
            state["queue"] = dict(status="invalidated", reason=verdict["reason"])
        else:
            queue["plan_id"] = cur["plan_id"]
    elif queue["status"] == "verified":
        state["queue"] = dict(status="empty", reason="")
    state.update(
        task=new,
        trigger=r34.trigger(prev, cur),
        added=sorted(b.keys() - a.keys()),
        removed=sorted(a.keys() - b.keys()),
        retained=sorted(
            k
            for k in a.keys() & b.keys()
            if a[k] == b[k] and prev["proofs"][k] == cur["proofs"][k]
        ),
    )


def _append(q: Record, at: str, rows: list[Record], grants: Record) -> Record:
    if any(not q["as_of"] < o["available_at"] <= at for o in rows):
        raise ValueError("out of window")
    if q["consent_digests"].keys() & grants.keys():
        raise Conflict("existing receipt")
    if set(grants) != {
        o["event_id"]
        for o in rows
        if o["kind"] == "consent" and o["entity"] == q["booking"]
    }:
        raise ValueError("unexpected receipt set")
    return r34.Review.model_validate(
        dict(
            q,
            as_of=at,
            observations=q["observations"] + rows,
            consent_digests=q["consent_digests"] | grants,
        )
    ).model_dump()


def _queue(state: Record, plan_id: str, candidates: list[Record]) -> None:
    if state["queue"]["status"] == "queued":
        raise Conflict("already queued")
    answer = _run(state["task"], plan_id, candidates)
    if answer["status"] != "ready":
        raise Conflict("no admissible candidate or stale plan")
    chosen = next(c for c in candidates if c["id"] == answer["winner"])
    state["queue"] = dict(status="queued", reason="", candidate=chosen, plan_id=plan_id)


def _order(tx: Tx, oid: str) -> tuple[int, Record]:
    if not oid.startswith(("d-", "o-")):
        raise LookupError("unknown order")
    n, obj = ledger.load(tx, oid)
    return n, required(obj)


def change(tx: Tx, oid: str, action: str, key: str, body: Revision) -> Record:
    request = dict(action=action, body=body.model_dump())
    if prior := ledger.cached(tx, oid, key, request):
        return prior
    rev, state = _order(tx, oid)
    if rev != body.revision or state.get("closed"):
        raise Conflict("stale or closed order")
    q = state["task"]
    queue = state["queue"]
    if action == "next" and state["case_id"]:
        state["index"] += 1
        _transition(state, _demo(example(state["case_id"]), state["index"]))
    elif action == "queue-demo" and state["case_id"]:
        # Only synthetic stories use hand-labelled test candidates.
        from probes.r34_replay import proposed

        step = example(state["case_id"])["steps"][state["index"]]
        if step["status"] != "ready":
            raise Conflict("not ready")
        _queue(state, r34.prepare(q)["plan_id"], [proposed(q, step["eligible"])])
    elif action == "queue" and isinstance(body, Submit) and not state["case_id"]:
        _queue(state, body.plan_id, [c.model_dump() for c in body.candidates])
    elif action == "verify":
        if queue["status"] != "queued":
            raise Conflict("no active candidate")
        outcome = _run(q, queue["plan_id"], [queue["candidate"]])
        if outcome["status"] != "ready":
            raise Conflict("invalid candidate")
        state["queue"] = dict(status="verified", reason="simulation_only")
    elif action == "advance" and isinstance(body, Advance) and not state["case_id"]:
        if state.get("initial_publication") and any(
            o.kind == "consent"
            and o.entity == q["booking"]
            and o.occurred_at < state["initial_publication"]
            for o in body.updates
        ):
            raise Conflict("late consent predates the initial publication")
        if any(o.kind == "policy" for o in body.updates):
            raise Conflict("use the atomic policy endpoint")
        _transition(
            state,
            _append(
                q, body.at, [o.model_dump() for o in body.updates], body.consent_digests
            ),
        )
    elif action == "close":
        if not state["case_id"]:
            gid = _group(tx, q["recipient"], q["purpose"])
            n, group = ledger.load(tx, gid)
            required(group)["orders"].remove(oid)
            _save(
                tx,
                gid,
                n,
                group,
                "unregister",
                "unregister-" + oid,
                dict(unregister=oid),
            )
        state = {"closed": True}
    else:
        raise Conflict("action unavailable")
    return _save(tx, oid, rev, state, action, key, request)


def publish(tx: Tx, key: str, body: Publication) -> Record:
    """One immutable version across every active order in a merchant-purpose group."""
    gid = _group(tx, body.recipient, body.purpose)
    payload = body.model_dump()
    if prior := ledger.cached(tx, gid, "publish-" + key, payload):
        return prior
    n, g = ledger.load(tx, gid)
    group = required(g)
    if body.base != group["version"] or set(body.revisions) != set(group["orders"]):
        raise Conflict("expected every active order and current version")
    catalog = group["merchant"]
    if (
        body.version in catalog["versions"]
        and catalog["versions"][body.version] != body.definition
    ):
        raise Conflict("immutable version")
    if body.base == body.version:
        raise Conflict("version already active")
    catalog["versions"][body.version] = body.definition
    group.update(version=body.version, at=body.at)
    for oid in sorted(group["orders"]):
        rev, state = _order(tx, oid)
        if rev != body.revisions[oid]:
            raise Conflict("stale batch")
        q = deepcopy(state["task"])
        q["merchant"]["versions"][body.version] = body.definition
        identity = (
            "publication-" + tx.seal("publication", [gid, body.version, key])[:40]
        )
        row = dict(
            id=identity,
            event_id=identity,
            entity="merchant." + body.recipient,
            actor="merchant",
            kind="policy",
            text="发布 " + body.version,
            source="approved_catalog",
            revision=n,
            occurred_at=body.at,
            observed_at=body.at,
            available_at=body.at,
            valid_from=body.at,
            valid_to=None,
            access=["/".join([q["principal"], body.recipient, body.purpose])],
        )
        _transition(state, _append(q, body.at, [row], {}))
        _save(
            tx,
            oid,
            rev,
            state,
            "publish",
            tx.seal("r34-internal-publish", [oid, key]),
            payload,
        )
    return _save(tx, gid, n, group, "publish", "publish-" + key, payload)


def view(tx: Tx, oid: str) -> Record:
    rev, state = _order(tx, oid)
    if state.get("closed"):
        raise LookupError("closed")
    q = state["task"]
    d = r34.prepare(q)
    c = example(state["case_id"]) if state["case_id"] else None
    m = q["merchant"]
    need = d["need"]
    spec = m["versions"][need["version"]]
    return dict(
        order=oid,
        revision=rev,
        case_id=state["case_id"],
        index=state["index"],
        total=len(c["steps"]) if c else 1,
        at=q["as_of"],
        title=c["title"] if c else m.get("name", m["id"]),
        summary=c["summary"] if c else spec["purpose"],
        event=c["steps"][state["index"]]["event"] if c else state["trigger"],
        version=need["version"],
        consented=d["consented_version"],
        trigger=state["trigger"],
        plan_id=d["plan_id"],
        status=d["status"],
        eligible=d["eligible"],
        issues=d["issues"],
        retained=state["retained"],
        removed=state["removed"],
        added=state["added"],
        queue={k: state["queue"][k] for k in ("status", "reason")},
        fields=[
            dict(
                key=f,
                label=meta["label"],
                tier=meta["tier"],
                need=d["roles"][f],
                state=d["states"][f],
                change=d["changes"][f],
                value=d["eligible"].get(f),
                source=d["proofs"].get(f, {}).get("source"),
            )
            for f, meta in m["fields"].items()
        ],
        rules=[
            r.get("why", r["id"])
            for r in spec.get("rules", [])
            if r["id"] in need["fired_rules"]
        ],
        history=[
            {k: r[k] for k in ("revision", "at", "action")}
            for r in ledger.history(tx, oid)
        ],
    )
