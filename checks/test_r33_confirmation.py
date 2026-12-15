"""Host integration checks independent of language processing."""

from dataclasses import asdict
from typing import Any

import pytest

from dbe.confirmed_shadow import AuthorityHistory, assess, assess_strict
from dbe.context_provider import provide
from dbe.wire import digest
from probes.r33_confirmation import CASES, append, at, example, replay


@pytest.mark.parametrize("case", list(CASES))
def test_history(case: str) -> None:
    row = replay(case)
    assert row["status"] == CASES[case]
    assert row["dispatch_allowed"] is False
    assert row["preview_size"] == (2 if CASES[case] == "shadow" else 0)
    assert "private-" not in str(row)
    if case in {
        "known_temporary_change",
        "wrong_source",
        "withdraw_restore_before",
        "wrong_reviewer",
        "history_exception",
        "watermark_behind",
    }:
        assert not row["provider_calls"]


@pytest.mark.parametrize(
    "case", ["withdraw_restore_during", "source_change_back", "expired_during"]
)
def test_counterfactual(case: str) -> None:
    assert replay(case, strict=False)["status"] == "shadow"
    assert replay(case)["status"] == "blocked"


def test_callback_sees_only_approved_inputs() -> None:
    x, a, c, h = example()
    seen = []

    def supply(req: Any) -> Any:
        seen.append(req)
        assert req.allowed == ["focus", "minutes"]
        assert len(req.observations) == 2
        assert all(len(row.access) == 1 for row in req.observations)
        assert not (
            {"reference", "expected", "plan_id", "requirements", "candidates"}
            & req.model_dump().keys()
        )
        return provide(req)

    result = assess_strict(
        x,
        tenant_id="north",
        task_id="job",
        approval=lambda: a,
        confirmation=lambda: c,
        provider=supply,
        history=lambda: h,
        clock=lambda: h.through,
    )
    assert len(seen) == 1
    assert asdict(result) == dict(
        status="shadow",
        reason="verified_preview",
        preview_size=2,
        dispatch_allowed=False,
    )


@pytest.mark.parametrize(
    "issue",
    [
        "mutated_history",
        "stale_clock",
        "expired_policy",
        "changed_authority",
        "unmapped_field",
        "mixed_source",
        "duplicate_sequence",
        "wrong_digest",
        "reordered",
        "duplicate_event",
        "timed_out",
        "role_mismatch",
    ],
)
def test_invalid_before_provider(issue: str) -> None:
    x, a, c, h = example()
    reads = 0
    if issue == "unmapped_field":
        h.sources[0].fields.remove("minutes")
    elif issue == "mixed_source":
        x.task.observations[0].text += ";place=家"
        from dbe.r3_contract import snapshot

        c.snapshot_id = snapshot(x.task)
        h.confirmation_digest = digest(c.model_dump())
    elif issue == "duplicate_sequence":
        append(h, "heartbeat")
        h.events[-1].seq = 1
    elif issue == "wrong_digest":
        h.confirmation_digest = "forged"
    elif issue == "reordered":
        append(h, "heartbeat")
        h.events[-1].observed_at = at(0)
    elif issue == "duplicate_event":
        append(h, "heartbeat")
        h.events[-1].event_id = h.events[0].event_id
    elif issue == "role_mismatch":
        h.sources[0].actor = "organizer"

    def history() -> AuthorityHistory:
        nonlocal reads
        reads += 1
        if reads == 2:
            if issue == "mutated_history":
                append(h, "policy", "policy")
            elif issue == "stale_clock":
                h.through = at(0)
            elif issue == "expired_policy":
                h.through = h.policy_expires_at
            elif issue == "timed_out":
                raise TimeoutError("sensitive")
        return h

    def approval() -> Any:
        if reads and issue == "changed_authority":
            a.version = "new"
        return a

    result = assess_strict(
        x,
        tenant_id="north",
        task_id="job",
        approval=approval,
        confirmation=lambda: c,
        provider=lambda r: pytest.fail("must not reach provider"),
        history=history,
        clock=lambda: h.through,
    )
    assert result.status == "blocked" and "sensitive" not in str(result)


@pytest.mark.parametrize("strict", [True, False])
def test_missing_halves_never_downgrade(strict: bool) -> None:
    x, a, c, h = example()
    for clock, history in [(None, lambda: h), (lambda: h.through, None), (None, None)]:
        if not strict and not clock and not history:
            continue
        method: Any = assess_strict if strict else assess
        result = method(
            x,
            tenant_id="north",
            task_id="job",
            approval=lambda: a,
            confirmation=lambda: c,
            provider=lambda r: pytest.fail("downgraded"),
            history=history,
            clock=clock,
        )
        assert result.status == "blocked"


def test_untrusted_shape_never_reaches_host() -> None:
    x, a, c, h = example()
    x.task.count = 0

    def unavailable() -> Any:
        pytest.fail()

    assert (
        assess_strict(
            x,
            tenant_id="north",
            task_id="job",
            approval=unavailable,
            confirmation=unavailable,
            provider=lambda r: pytest.fail(),
            history=unavailable,
            clock=unavailable,
        ).status
        == "blocked"
    )


def test_source_expiry_on_boundary_after_supply() -> None:
    from dbe.r3_contract import snapshot

    x, a, c, h = example()
    x.task.observations[0].valid_to = at(2)
    c.snapshot_id = snapshot(x.task)
    h.confirmation_digest = digest(c.model_dump())
    calls = []

    def supply(req: Any) -> Any:
        calls.append(1)
        h.through = at(2)
        return provide(req)

    value = assess_strict(
        x,
        tenant_id="north",
        task_id="job",
        approval=lambda: a,
        confirmation=lambda: c,
        provider=supply,
        history=lambda: h,
        clock=lambda: h.through,
    )
    assert calls == [1] and value.status == "blocked" and value.preview_size == 0


def test_prefix_cannot_disappear_after_presupply_check() -> None:
    x, a, c, h = example()
    count = 0

    def read() -> AuthorityHistory:
        nonlocal count
        count += 1
        if count == 2:
            append(h, "heartbeat")
        elif count == 3:
            h.events.pop()
            h.high_water -= 1
        return h

    result = assess_strict(
        x,
        tenant_id="north",
        task_id="job",
        approval=lambda: a,
        confirmation=lambda: c,
        provider=provide,
        history=read,
        clock=lambda: h.through,
    )
    assert count == 3 and result.status == "blocked" and result.preview_size == 0
