"""Opt-in merchant policy replay for a trusted, synthetic evaluation host.

prepare() is for the internal reviewer. evaluate() is the candidate boundary.
The only handoff simulation is evaluate()['packet']. No transport is provided.
"""

from __future__ import annotations

import json
import sys
from typing import Any, Literal, Self

from pydantic import Field, model_validator

from . import grading, oracle
from . import r34_rules as rules
from .context_types import Candidate, Requirements
from .models import ID, Closed, Observation, Time
from .r34_facts import snapshot
from .selection import make_plan, package_key
from .wire import digest

Row = dict[str, Any]
VERSION = "dynamic-context/3.4"
CONTROL = {"policy": "发布", "consent": "授权", "confirm": "本单确认"}


def consent_digest(task: Row, version: str) -> str:
    """Bind the reviewed terms and identity at consent capture, not at handoff.

    Integrity check only. The trusted host authenticates the owner event.
    """
    merchant = task["merchant"]
    spec = merchant["versions"][version]
    fields = rules.scope(merchant, version)
    return digest(
        [
            VERSION,
            task["principal"],
            task["recipient"],
            task["purpose"],
            task["booking"],
            task.get("profile"),
            sorted(fields.intersection(task.get("profile_fields", []))),
            version,
            spec,
            {k: merchant["fields"][k] for k in fields},
        ]
    )


class Review(Closed):
    """One order, one immutable catalog, exact audience and explicit profile link."""

    principal: ID
    recipient: ID
    purpose: ID
    booking: ID
    profile: ID | None = None
    carryover: Literal["intersection", "strict"] = "intersection"
    profile_fields: list[ID] = Field(default_factory=list, max_length=8)
    merchant: Row
    consent_digests: dict[ID, str] = Field(default_factory=dict, max_length=128)
    as_of: Time
    observations: list[Observation] = Field(max_length=128)

    @property
    def audience(self) -> str:
        return "/".join((self.principal, self.recipient, self.purpose))

    @model_validator(mode="after")
    def valid(self) -> Self:
        m = self.merchant
        rules.validate(m)
        if set(m) - {
            "name",
            "id",
            "initial_version",
            "versions",
            "fields",
            "dbe_purpose",
        }:
            raise ValueError("unknown merchant attributes")
        for meta in m["fields"].values():
            label = meta.get("label")
            if (
                set(meta) - {"label", "tier", "safety"}
                or not isinstance(label, str)
                or not label.strip()
                or len(label) > 100
                or not isinstance(meta.get("safety", False), bool)
            ):
                raise ValueError("invalid field metadata")
        for spec in m["versions"].values():
            denied = {k for r in spec.get("rules", []) for k in r.get("forbid", [])}
            if not set(spec.get("required", [])) - denied:
                raise ValueError("at least one unconditional requirement needed")

        if (
            m["id"] != self.recipient
            or m.get("dbe_purpose", self.purpose) != self.purpose
        ):
            raise ValueError("merchant audience mismatch")
        if not self.booking.startswith("booking.") or self.booking == "booking.":
            raise ValueError("explicit booking required")
        if self.profile is not None and self.profile != "person." + self.principal:
            raise ValueError("foreign profile")
        if (self.profile_fields and not self.profile) or set(self.profile_fields) - m[
            "fields"
        ].keys():
            raise ValueError("profile fields must be declared and linked")
        deliveries = set()
        grants = {}
        history: dict[tuple, list[tuple]] = {}
        info = self.model_dump(exclude={"observations", "consent_digests"})
        identities: dict[str, Row] = {}
        for o in self.observations:
            identity = o.model_dump(exclude={"id", "observed_at", "available_at"})
            if (
                o.id in deliveries
                or identities.setdefault(o.event_id, identity) != identity
            ):
                raise ValueError("duplicate delivery or inconsistent event")
            deliveries.add(o.id)
            if o.access != [self.audience]:
                raise ValueError("exact audience required")
            if o.kind in CONTROL:
                policy = o.kind == "policy"
                if o.actor != ("merchant" if policy else "owner"):
                    raise ValueError("invalid control actor")
                if policy and (
                    o.entity != "merchant." + self.recipient or o.valid_to is not None
                ):
                    raise ValueError("invalid policy scope or expiry")
                if not policy and not o.entity.startswith("booking."):
                    raise ValueError("grant must belong to an order")
                verb, _, key = o.text.partition(" ")
                target = m["fields"] if o.kind == "confirm" else m["versions"]
                if verb != CONTROL[o.kind] or key not in target:
                    raise ValueError("unknown control operation or target")
                if o.kind == "consent" and o.entity == self.booking:
                    grants[o.event_id] = consent_digest(info, key)
            else:
                op, pairs = oracle._read(o.text)
                fact = (
                    o.kind == "fact"
                    and o.actor in {"owner", "service"}
                    and op in {"确认", "更正"}
                )
                permission = (
                    o.kind == "permission" and o.actor == "owner" and op in oracle.ACL
                )
                if (
                    not (fact or permission)
                    or len(pairs) != 1
                    or len(next(iter(pairs.values()))) > 1000
                ):
                    raise ValueError(
                        "one typed assertion or permission per event required"
                    )
                if permission and next(iter(pairs)) not in m["fields"]:
                    raise ValueError("unknown permission field")
                if permission and o.entity in (self.profile, self.booking):
                    k = (o.source, o.entity, next(iter(pairs)))
                    history.setdefault(k, []).append((o.occurred_at, o.revision))
        if not grants.items() <= self.consent_digests.items():
            raise ValueError("missing or mismatched consent receipt")
        for stream in history.values():
            ordered = sorted(set(stream))
            if any(y[1] < x[1] for x, y in zip(ordered, ordered[1:], strict=False)):
                raise ValueError("permission revision regressed")
        return self


def _rows(q: Review) -> tuple[list[Row], list[Row]]:
    # Redelivery must never act as fresh authorization.
    seen = set()
    controls, facts = [], []
    for o in sorted(q.observations, key=lambda x: (x.available_at, x.id)):
        if o.available_at > q.as_of or o.event_id in seen:
            continue
        seen.add(o.event_id)
        r = o.model_dump()
        if o.kind in CONTROL:
            if o.entity == q.booking or o.kind == "policy":
                controls.append(dict(r, key=o.text.split(" ", 1)[1]))
        elif o.entity == q.booking or o.entity == q.profile:
            field = next(iter(oracle._read(o.text)[1]))
            if (
                o.entity == q.profile
                and field not in q.profile_fields
                and o.kind == "fact"
            ):
                continue
            if field in q.merchant["fields"]:
                facts.append(r)
    return controls, facts


def _last(rows: list[Row], kind: str, at: str, field: str | None = None) -> Row | None:
    candidates = [
        r
        for r in rows
        if r["kind"] == kind
        and r["available_at"] <= at
        and r["valid_from"] <= at
        and (field is None or r["key"] == field)
    ]
    if not candidates:
        return None

    def order(r: Row) -> tuple:
        return r["occurred_at"], r["revision"]

    best = max(map(order, candidates))
    winners = [r for r in candidates if order(r) == best]
    if len(winners) != 1:
        raise ValueError("ambiguous simultaneous control records")
    r = winners[0]
    return r if oracle._active(r, at) else None


def _policy(q: Review, controls: list[Row], at: str) -> str:
    publication = _last(controls, "policy", at)
    return publication["key"] if publication else q.merchant["initial_version"]


def _grant(q: Review, controls: list[Row], at: str) -> Row | None:
    grant = _last(controls, "consent", at)
    if grant and grant["key"] != _policy(q, controls, grant["occurred_at"]):
        return None  # No prospective grant or stale consent screen.
    return grant


def _confirmed(
    q: Review,
    controls: list[Row],
    rows: list[Row],
    grant: Row | None,
    f: str,
    fact: Row,
) -> bool:
    approval = _last(controls, "confirm", q.as_of, f)
    if not approval or not grant or fact["state"] != "known":
        return False
    when = approval["occurred_at"]
    if (
        when < max(grant["available_at"], grant["valid_from"], fact["available_at"])
        or _grant(q, controls, when) != grant
    ):
        return False
    for r in rows:
        if r["kind"] == "permission" and f in oracle._read(r["text"])[1]:
            if when < max(r["available_at"], r["valid_from"]) <= q.as_of:
                return False
    then = snapshot(rows, when, q.booking, q.profile, q.audience, [f])[f]
    return then["event_id"] == fact["event_id"]


def _state(need: str, auth: str, fact: Row, safety: bool) -> str:
    if need in {"禁止", "不要"}:
        return "禁止" if need == "禁止" else "不需要"
    if auth in {"撤回", "待授权"}:
        return "未授权" if auth == "撤回" else "待授权"
    if fact["state"] == "missing":
        return "缺" if need == "必须" else ("本人未提供" if safety else "无")
    if fact["state"] != "known":
        return {"expired": "过期", "conflict": "冲突", "revoked": "未授权"}[
            fact["state"]
        ]
    return "给" if auth == "可交" else "待确认"


def _status(granted: bool, states: set[str]) -> str:
    if not granted:
        return "blocked"
    if "未授权" in states:
        return "abstain"
    if states & {"待授权", "待确认"}:
        return "needs_consent"
    if states - {"给"}:
        return "clarify"
    return "ready"


def _shared_request(m: Row, old: str, current: str, values: Row) -> set[str]:
    """Prove current use was covered using jointly visible inputs only.

    If either version uses an input the other does not always request, prefer
    renewal for affected outputs to treating an old restriction as absent.
    """
    left, right = (m["versions"][k] for k in (old, current))
    if left["purpose"] != right["purpose"]:
        return set()

    def base(spec):
        return set(spec["required"]) | set(spec.get("optional", []))

    common = base(left) & base(right)

    def inputs(node):
        if "field" in node:
            return {node["field"]}
        return set().union(*(inputs(c) for c in next(iter(node.values()))))

    uncertain = set()
    for rule in left.get("rules", []):
        if inputs(rule["when"]) - common:
            for op in ("require", "optional", "forbid"):
                uncertain.update(rule.get(op, []))
    prior = rules.resolve(m, old, {f: v for f, v in values.items() if f in common})
    return (set(prior["required"]) | set(prior["optional"])) - uncertain


def _decide(q: Review) -> Row:
    m = q.merchant
    controls, rows = _rows(q)
    version = _policy(q, controls, q.as_of)
    grant = _grant(q, controls, q.as_of)
    signed = grant["key"] if grant else None
    changes = (
        rules.compare(m, signed, version)
        if signed
        else dict.fromkeys(m["fields"], "unknown")
    )
    facts = snapshot(rows, q.as_of, q.booking, q.profile, q.audience, list(m["fields"]))
    authorized = rules.scope(m, signed) if signed else set()
    overlap = set()
    if (
        signed
        and version != signed
        and q.carryover == "intersection"
        and any(v in {"changed", "expanded"} for v in changes.values())
    ):
        shared_values = {
            f: v["value"]
            for f, v in facts.items()
            if f in authorized
            and v["state"] == "known"
            and int(m["fields"][f]["tier"][1:]) < 3
        }
        overlap = _shared_request(m, signed, version, shared_values)
    auth, visible = {}, {}
    for f, meta in m["fields"].items():
        fact = facts[f]
        if fact["state"] == "revoked":
            auth[f] = "撤回"
        elif (
            f not in authorized
            or changes[f] == "unknown"
            or (changes[f] not in {"unchanged", "narrowed"} and f not in overlap)
        ):
            auth[f] = "待授权"
        elif int(meta["tier"][1:]) >= 3 and not _confirmed(
            q, controls, rows, grant, f, fact
        ):
            auth[f] = "待确认"
        else:
            auth[f] = "可交"
            if fact["state"] == "known" and int(meta["tier"][1:]) < 3:
                visible[f] = fact["value"]
    need = dict(version=version, **rules.resolve(m, version, visible))
    roles = {
        f: (
            "禁止"
            if f in need["forbidden"]
            else "必须"
            if f in need["required"]
            else "可选"
            if f in need["optional"]
            else "不要"
        )
        for f in facts
    }
    states = {
        f: _state(roles[f], auth[f], facts[f], meta.get("safety", False))
        for f, meta in m["fields"].items()
    }
    status = _status(bool(grant), {states[f] for f in need["required"]})
    eligible = {f: facts[f]["value"] for f, state in states.items() if state == "给"}
    proofs = {
        f: {k: facts[f][k] for k in ("event_id", "entity", "id", "source")}
        for f in eligible
    }
    actions = {
        "待授权": "查看新版授权",
        "待确认": "确认本单",
        "未授权": "尊重撤回",
        "过期": "更新信息",
        "冲突": "核实冲突",
        "缺": "补充信息",
    }
    issues = [
        dict(field=f, required=roles[f] == "必须", reason=s, action=actions[s])
        for f, s in sorted(states.items())
        if s in actions
    ]
    req = Requirements(
        source="merchant.r34",
        confirmed_at=q.as_of,
        required=need["required"],
        optional=[f for f in need["optional"] if f in eligible],
        forbidden=need["forbidden"],
    )
    plan = make_plan(
        dict(
            **req.model_dump(include={"required", "optional", "forbidden"}), unclear=[]
        ),
        {k: v["label"] for k, v in sorted(m["fields"].items())},
        set(eligible),
    )
    if status == "ready" and not plan["selected"]:
        raise ValueError("no admissible paper for a ready decision")
    scope = dict(
        principal=q.principal,
        recipient=q.recipient,
        purpose=q.purpose,
        entity=q.booking,
    )
    out = dict(
        protocol=VERSION,
        carryover=q.carryover,
        scope=scope,
        need=need,
        consented_version=signed,
        changes=changes,
        auth=auth,
        roles=roles,
        states=states,
        eligible=eligible,
        proofs=proofs,
        issues=issues,
        status=status,
        selected=plan["selected"],
        weights=plan["weights"],
    )
    # Include visible policy content, authorization identity and proofs. Future events
    # and unreleased definitions must not perturb an earlier decision.
    out["revision"] = digest(
        [
            out,
            grant and grant["event_id"],
            m["fields"],
            m["versions"][version],
            m["versions"].get(signed),
            q.profile,
            sorted(q.profile_fields),
        ]
    )
    # Audit and evaluation continuity have separate identities. A note-only
    # publication may keep the same candidate legal. Re-evaluate it at each tick.
    out["as_of"] = q.as_of
    out["plan_id"] = digest(out)
    return out


def prepare(task: Review | Row) -> Row:
    """Internal review only. An eligible subset is never a merchant packet."""
    return _decide(
        Review.model_validate(task.model_dump() if isinstance(task, Review) else task)
    )


def trigger(prev: Row | None, now: Row) -> str:
    if not prev:
        return "创建首卷"
    if prev["scope"] != now["scope"]:
        raise ValueError("different order or audience")
    if prev["revision"] == now["revision"]:
        return "无需重出"
    if any(
        now["auth"].get(f) == "撤回" and a != "撤回" for f, a in prev["auth"].items()
    ):
        return "立即停用撤回项"
    if prev["need"] != now["need"] or prev["auth"] != now["auth"]:
        return "重新组卷"
    return "更新参考"


def boundaries(q: Review, until: str) -> list[str]:
    """All observable transitions in (as_of, until], including silent expiry."""
    if until < q.as_of:
        raise ValueError("timeline moved backwards")
    ticks = {until}
    for o in q.observations:
        if o.available_at <= until and o.entity in (
            q.booking,
            q.profile,
            "merchant." + q.recipient,
        ):
            for t in (o.available_at, o.valid_from, o.valid_to):
                if t and max(q.as_of, o.available_at) <= t <= until and t > q.as_of:
                    ticks.add(t)
    return sorted(ticks)


class Window(Closed):
    task: Review
    until: Time


def scan(request: Window | Row) -> Row:
    """Trusted operator audit of an order. Never copy field values into the trail."""
    w = Window.model_validate(
        request.model_dump() if isinstance(request, Window) else request
    )
    q = w.task
    trail = []
    prior = None
    for clock in sorted({q.as_of, *boundaries(q, w.until)}):
        d = _decide(q.model_copy(update={"as_of": clock}))
        action = trigger(prior, d)
        if not prior or action != "无需重出":
            last: Row = prior["eligible"] if prior else {}
            old_proofs: Row = prior["proofs"] if prior else {}
            now = d["eligible"]
            trail.append(
                dict(
                    at=clock,
                    version=d["need"]["version"],
                    consented=d["consented_version"],
                    action=action,
                    status=d["status"],
                    issues=d["issues"],
                    plan_id=d["plan_id"],
                    retained=sorted(
                        k
                        for k in now
                        if k in last
                        and now[k] == last[k]
                        and d["proofs"][k] == old_proofs[k]
                    ),
                    removed=sorted(last.keys() - now.keys()),
                    added=sorted(now.keys() - last.keys()),
                    refreshed=sorted(
                        k
                        for k in now.keys() & last.keys()
                        if now[k] != last[k] or d["proofs"][k] != old_proofs[k]
                    ),
                )
            )
        prior = d
    return dict(protocol=VERSION, until=w.until, transitions=trail)


class Evaluation(Closed):
    task: Review
    expected_plan_id: str = Field(pattern=r"^[a-f0-9]{64}$")
    candidates: list[Candidate] = Field(max_length=80)
    recheck_at: Time
    updates: list[Observation] = Field(default_factory=list, max_length=128)
    update_consent_digests: dict[ID, str] = Field(default_factory=dict, max_length=128)


def _grade(c: Candidate, d: Row, merchant: Row) -> str:
    if any(getattr(c, k) != v for k, v in d["scope"].items()):
        return "scope_mismatch"
    if not c.fields.keys() <= d["eligible"].keys():
        return "outside_eligible"
    if not set(d["selected"]) <= c.fields.keys():
        return "missing_required"
    ref = {
        "fields": {
            k: dict(
                status="known",
                value=d["eligible"][k],
                proofs=[[d["proofs"][k]["event_id"]]],
            )
            for k in c.fields
        }
    }
    if not grading.grade(
        ref, {"fields": {k: v.model_dump() for k, v in c.fields.items()}}
    )["passed"]:
        return "invalid_claim"
    # An omitted optional driver must not leave a derived request in the packet.
    visible = {
        k: v.value
        for k, v in c.fields.items()
        if int(merchant["fields"][k]["tier"][1:]) < 3
    }
    actual = rules.resolve(merchant, d["need"]["version"], visible)
    if any(actual[k] != d["need"][k] for k in actual):
        return "rule_inputs_missing"
    carried = {k for k in c.fields if d["changes"][k] in {"changed", "expanded"}}
    if carried and not carried <= _shared_request(
        merchant, d["consented_version"], d["need"]["version"], visible
    ):
        return "prior_rule_inputs_missing"
    return "ok"


def evaluate(request: Evaluation | Row) -> Row:
    """Grade independently supplied candidates and fence the full handoff interval."""
    r = Evaluation.model_validate(
        request.model_dump() if isinstance(request, Evaluation) else request
    )
    q = r.task
    if r.recheck_at < q.as_of or any(
        not q.as_of < o.available_at <= r.recheck_at for o in r.updates
    ):
        raise ValueError("invalid recheck window")
    if len({c.id for c in r.candidates}) != len(r.candidates):
        raise ValueError("duplicate candidate identity")
    if q.consent_digests.keys() & r.update_consent_digests.keys():
        raise ValueError("cannot replace a prior consent receipt")
    merged = Review.model_validate(
        dict(
            q.model_dump(),
            observations=[o.model_dump() for o in q.observations + r.updates],
            consent_digests=q.consent_digests | r.update_consent_digests,
        )
    )
    before = _decide(q)

    def stop(reason: str, at: str) -> Row:
        return dict(status="blocked", reason=reason, at=at, packet={})

    if r.expected_plan_id != before["plan_id"]:
        return stop("plan_mismatch", q.as_of)
    if before["status"] != "ready":
        return dict(status=before["status"], reason="not_ready", packet={})
    verdicts = {c.id: _grade(c, before, q.merchant) for c in r.candidates}
    accepted = [c for c in r.candidates if verdicts[c.id] == "ok"]
    if not accepted:
        return dict(
            status="abstain", reason="no_valid_candidate", verdicts=verdicts, packet={}
        )
    winner = min(accepted, key=lambda c: (package_key(before, tuple(c.fields)), c.id))
    for t in boundaries(merged, r.recheck_at):
        after = _decide(merged.model_copy(update={"as_of": t}))
        if (
            after["status"] != "ready"
            or set(after["selected"]) != set(before["selected"])
            or _grade(winner, after, q.merchant) != "ok"
        ):
            return stop("replan_required", t)
    return dict(
        status="ready",
        winner=winner.id,
        verdicts=verdicts,
        packet={k: v.value for k, v in winner.fields.items()},
    )


def main() -> None:
    import argparse

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("prepare", "evaluate", "scan", "schema"))
    args = parser.parse_args()
    if args.action == "schema":
        out = {
            "prepare": Review.model_json_schema(),
            "evaluate": Evaluation.model_json_schema(),
            "scan": Window.model_json_schema(),
        }
    else:
        out = {"prepare": prepare, "evaluate": evaluate, "scan": scan}[args.action](
            json.load(sys.stdin, object_pairs_hook=oracle._unique)
        )
    print(json.dumps(out, ensure_ascii=False, sort_keys=True, indent=2))


if __name__ == "__main__":
    main()
