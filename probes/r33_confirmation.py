"""Synthetic host replay. No delivery, network, credentials or real data."""

from __future__ import annotations

import json
from dataclasses import asdict
from typing import Any

from dbe.confirmed_shadow import (
    Approval,
    AuthorityEvent,
    AuthorityHistory,
    Confirmation,
    SourceGrant,
    assess,
    assess_strict,
)
from dbe.context_demo import fixture
from dbe.context_provider import Batch, provide
from dbe.context_types import Demo, Preview
from dbe.r3_contract import ProviderRequest, snapshot
from dbe.wire import digest


def at(minute: int) -> str:
    return f"2026-12-08T15:{minute:02}:00+08:00"


def example() -> tuple[Preview, Approval, Confirmation, AuthorityHistory]:
    x = fixture(
        Demo(
            variant="base",
            count=1,
            confirmed={
                "minutes": "required",
                "focus": "required",
                "place": "forbidden",
                "format": "optional",
            },
        ),
        include_candidates=False,
    )
    a = Approval(
        mode="synthetic_only",
        scene="fitness",
        purpose="workout",
        version="trial",
        allowed=["minutes", "focus", "place", "format"],
    )
    c = Confirmation(
        tenant_id="north",
        task_id="job",
        snapshot_id=snapshot(x.task),
        policy_digest=digest(a.model_dump()),
        expires_at=at(6),
        allowed=["minutes", "focus", "place"],
    )
    h = AuthorityHistory(
        confirmation_digest=digest(c.model_dump()),
        reviewer="reviewer-demo",
        since=at(0),
        through=at(1),
        policy_expires_at=at(8),
        sources=[
            SourceGrant(source="本人确认", actor="owner", fields=["minutes", "focus"])
        ],
        high_water=1,
        events=[
            AuthorityEvent(
                seq=1,
                event_id="first",
                observed_at=at(1),
                effective_at=at(1),
                kind="heartbeat",
            )
        ],
    )
    return x, a, c, h


def append(h: AuthorityHistory, *kinds: str) -> None:
    for kind in kinds:
        number = h.high_water + 1
        h.events.append(
            AuthorityEvent.model_validate(
                dict(
                    seq=number,
                    event_id=f"ev{number}",
                    observed_at=at(number),
                    effective_at=at(number),
                    kind=kind,
                )
            )
        )
        h.high_water = number
        h.through = at(number)


CASES = {
    "unchanged": "shadow",
    "heartbeat_only": "shadow",
    "withdraw_restore_before": "blocked",
    "withdraw_restore_during": "blocked",
    "policy_roll_forward_back": "blocked",
    "source_change_back": "blocked",
    "same_second_withdraw_restore": "blocked",
    "newly_effective": "blocked",
    "expired_during": "blocked",
    "policy_expired_during": "blocked",
    "changed_confirmation": "blocked",
    "wrong_source": "blocked",
    "wrong_reviewer": "blocked",
    "missing_event": "blocked",
    "prefix_rewrite": "blocked",
    "watermark_behind": "blocked",
    "provider_exception": "blocked",
    "history_exception": "blocked",
    "known_temporary_change": "blocked",
    "input_changed": "blocked",
}


def replay(case: str, *, strict: bool = True) -> dict[str, Any]:
    x, a, c, h = example()
    if case == "withdraw_restore_before":
        append(h, "withdraw", "restore")
    elif case == "wrong_source":
        h.sources[0].source = "another-service"
    elif case == "wrong_reviewer":
        h.reviewer = "other-reviewer"
    elif case == "newly_effective":
        h.events[0].kind = "withdraw"
        h.events[0].effective_at = at(2)
    elif case == "known_temporary_change":
        x.recheck_at = h.through = at(4)
        x.updates = [
            x.task.observations[0].model_copy(
                update=dict(
                    id="new",
                    event_id="new",
                    revision=101,
                    text="更正 minutes=20",
                    occurred_at=at(1),
                    observed_at=at(1),
                    available_at=at(1),
                    valid_from=at(2),
                    valid_to=at(3),
                )
            )
        ]
    calls = []

    def provider(req: ProviderRequest) -> Batch:
        calls.append(sorted(req.allowed))
        assert all(
            set(req.allowed) == {"focus", "minutes"}
            and "place" not in r.text
            and "format" not in r.text
            for r in req.observations
        )
        if case == "provider_exception":
            raise RuntimeError("private-provider-detail")
        if case == "heartbeat_only":
            append(h, "heartbeat", "heartbeat")
        elif case in {"withdraw_restore_during", "same_second_withdraw_restore"}:
            append(h, "withdraw", "restore")
            if case == "same_second_withdraw_restore":
                h.events[-1].observed_at = h.events[-1].effective_at = at(2)
        elif case == "policy_roll_forward_back":
            append(h, "policy", "policy")
        elif case == "source_change_back":
            append(h, "correction", "correction")
        elif case == "newly_effective":
            h.through = at(2)
        elif case == "expired_during":
            h.through = c.expires_at
        elif case == "policy_expired_during":
            h.through = at(4)
        elif case == "changed_confirmation":
            c.allowed.remove("focus")
        elif case == "prefix_rewrite":
            h.events[0].event_id = "overwritten"
        elif case == "missing_event":
            append(h, "heartbeat", "heartbeat")
            h.events.pop(1)
        elif case == "input_changed":
            x.task.observations[0].text = "更正 minutes=25"
        return provide(req)

    def history() -> AuthorityHistory:
        if case == "history_exception":
            raise RuntimeError("private-host-detail")
        return h

    if case == "policy_expired_during":
        h.policy_expires_at = at(4)
    if strict:
        out = assess_strict(
            x,
            tenant_id="north",
            task_id="job",
            approval=lambda: a,
            confirmation=lambda: c,
            provider=provider,
            history=history,
            clock=lambda: at(2) if case == "watermark_behind" else h.through,
        )
    else:
        out = assess(
            x,
            tenant_id="north",
            task_id="job",
            approval=lambda: a,
            confirmation=lambda: c,
            provider=provider,
        )
    return dict(
        case=case,
        provider_calls=len(calls),
        events=[e.kind for e in h.events],
        **asdict(out),
    )


def report() -> dict[str, Any]:
    rows = [replay(case) for case in CASES]
    contrast = [
        replay(case, strict=False)
        for case in ("withdraw_restore_during", "source_change_back", "expired_during")
    ]
    return dict(
        schema="synthetic-confirmation/1",
        production_approved=False,
        checked=len(rows),
        passed=sum(
            r["status"] == CASES[r["case"]]
            and not r["dispatch_allowed"]
            and (
                r["preview_size"] == 2
                if r["status"] == "shadow"
                else r["preview_size"] == 0
            )
            for r in rows
        ),
        no_provider=sum(r["provider_calls"] == 0 for r in rows),
        blocked=sum(r["status"] == "blocked" for r in rows),
        external_deliveries=0,
        strict=rows,
        snapshot_only=contrast,
    )


if __name__ == "__main__":
    result = report()
    print(json.dumps(result, ensure_ascii=False, indent=2))
    if result["passed"] != result["checked"]:
        raise SystemExit(1)
