"""Local provider conformance cases, using only scoped source inputs."""

from typing import Any

import pytest

from dbe.context_demo import fixture
from dbe.context_profiles import PROFILES, SceneName
from dbe.context_provider import provide, supply
from dbe.context_types import Demo, Variant
from dbe.r3_contract import Binding, ProviderRequest


def request(scene: SceneName = "fitness", variant: Variant = "base") -> ProviderRequest:
    task = fixture(Demo(scene=scene, variant=variant)).task
    binding = Binding(
        tenant_id="synthetic",
        task_id="sample",
        revision=1,
        scene=scene,
        principal=task.principal,
        recipient=task.recipient,
        entity=task.entity,
        purpose=task.purpose,
        policy_version="p",
        grant_version="g",
        snapshot_id="s",
        trace_id="t",
    )
    return ProviderRequest(
        binding=binding,
        at=task.at,
        allowed=list(PROFILES[scene].labels),
        observations=task.observations,
    )


@pytest.mark.parametrize("scene", list(PROFILES))
@pytest.mark.parametrize(
    "variant", ["base", "update", "switch", "noise", "expired", "revoke"]
)
def test_current_sources(scene: SceneName, variant: Variant) -> None:
    req = request(scene, variant)
    found = supply(req)
    first = req.allowed[0]
    assert len(found) == len({x.id for x in found}) == req.limit
    assert found == supply(
        req.model_copy(
            update={
                "observations": req.observations[::-1],
                "allowed": req.allowed[::-1],
            }
        )
    )
    if variant in {"expired", "revoke"}:
        assert all(first not in candidate.fields for candidate in found)
    else:
        assert set(found[0].fields) == set(req.allowed)
        source = req.observations[-1] if variant == "update" else req.observations[0]
        assert found[0].fields[first].value == source.text.split("=", 1)[1]
        assert found[0].fields[first].evidence == [source.event_id]
    assert all(
        (c.entity, c.principal, c.recipient, c.purpose)
        == (
            req.binding.entity,
            req.binding.principal,
            req.binding.recipient,
            req.binding.purpose,
        )
        for c in found
    )


@pytest.mark.parametrize("scene", list(PROFILES))
@pytest.mark.parametrize(
    "fault",
    [
        "missing",
        "empty",
        "wrong_actor",
        "wrong_scope",
        "conflict",
        "withdrawal",
        "duplicate",
    ],
)
def test_faults(scene: SceneName, fault: str) -> None:
    req = request(scene)
    row = req.observations[0]
    key = req.allowed[0]
    changes: dict[str, dict[str, Any]] = {
        "wrong_actor": {"actor": "bystander"},
        "wrong_scope": {"access": ["other/audience/purpose"]},
        "conflict": {
            "source": "independent",
            "text": f"更正 {key}=conflicting",
            "id": "new",
            "event_id": "new",
        },
        "withdrawal": {
            "text": f"撤回 {key}",
            "revision": 99,
            "id": "new",
            "event_id": "new",
        },
        "duplicate": {"id": "again"},
    }
    rows = [] if fault == "empty" else req.observations[1:]
    if fault in {"conflict", "withdrawal", "duplicate"}:
        rows = [row, *rows]
    if fault in changes:
        rows = [*rows, row.model_copy(update=changes[fault])]
    batch = provide(req.model_copy(update={"observations": rows}))
    if fault == "duplicate":
        assert batch.candidates == supply(req)
    else:
        assert all(key not in candidate.fields for candidate in batch.candidates)
        assert batch.status == ("no_facts" if fault == "empty" else "partial")
    assert row.text not in str(batch.metrics())
    assert req.binding.principal not in str(batch.metrics())


def test_budget_empty_and_revision_binding() -> None:
    req = request()
    req.allowed = ["minutes", "place"]
    result = provide(req)
    assert len(result.candidates) == 3
    assert result.status == "ok"
    assert all(set(c.fields) <= set(req.allowed) for c in result.candidates)
    assert result.candidates[:1] == supply(req.model_copy(update={"limit": 1}))
    scopes: list[dict[str, Any]] = [
        {"tenant_id": "other"},
        {"revision": 2},
        {"policy_version": "new"},
        {"grant_version": "new"},
    ]
    for scope in scopes:
        other = req.model_copy(update={"binding": req.binding.model_copy(update=scope)})
        assert result.pool_id != provide(other).pool_id
    assert provide(req.model_copy(update={"allowed": []})).status == "denied"


@pytest.mark.parametrize(
    ("mode", "status"),
    [
        ("ok", "ok"),
        ("late", "timeout"),
        ("unavailable", "unavailable"),
        ("timeout", "timeout"),
        ("alien", "denied"),
        ("mismatch", "denied"),
        ("malformed", "invalid_source"),
    ],
)
def test_bounded_source(mode: str, status: str) -> None:
    req = request()
    time_ns = 0

    class Adapter:
        def fetch(
            self, binding: Binding, at: str, allowed: tuple[str, ...], deadline_ns: int
        ) -> ProviderRequest:
            nonlocal time_ns
            assert binding == req.binding
            assert at == req.at
            assert set(allowed) == set(req.allowed)
            if mode == "late":
                time_ns = deadline_ns
            elif mode == "timeout":
                raise TimeoutError
            elif mode == "unavailable":
                raise OSError
            elif mode == "alien":
                return req.model_copy(
                    update={
                        "binding": binding.model_copy(update={"tenant_id": "other"})
                    }
                )
            elif mode == "mismatch":
                return req.model_copy(update={"allowed": ["equipment"]})
            elif mode == "malformed":
                bad = req.observations[0].model_copy(
                    update={
                        "text": '{"op":"确认","values":{"minutes":"5","minutes":"1"}}'
                    }
                )
                return req.model_copy(update={"observations": [bad]})
            return req

    batch = provide(req, source=Adapter(), clock=lambda: time_ns, timeout_ms=1)
    assert batch.status == status
    assert batch.candidates == (supply(req) if status == "ok" else [])
    if mode == "late":
        assert batch.metrics()["elapsed_ns"] == 1_000_000


def test_conflicting_receipts_bad_policy_and_hidden_rows() -> None:
    req = request()
    first = req.observations[0]
    req.allowed = ["minutes"]
    for changes in [
        {"id": "dup", "text": "更正 minutes=50"},
        {"event_id": "other", "text": "更正 minutes=50"},
        {"kind": "permission", "event_id": "p", "id": "p", "text": "invalid"},
    ]:
        extra = first.model_copy(update=changes)
        assert (
            provide(req.model_copy(update={"observations": [first, extra]})).status
            == "invalid_source"
        )
    hidden_rows: list[dict[str, Any]] = [
        {"entity": "elsewhere"},
        {"access": ["*"]},
        {"access": ["foreign/fitness/workout"]},
    ]
    for hidden in hidden_rows:
        assert not supply(
            req.model_copy(update={"observations": [first.model_copy(update=hidden)]})
        )


def test_structured_correction_tie_proof_and_late_replay() -> None:
    req = request(variant="update")
    req.allowed = ["minutes"]
    older = req.observations[0]
    newer = req.observations[-1]
    revision = newer.model_copy(
        update={"text": '{"op":"更正","values":{"minutes":"30"}}'}
    )
    twin = revision.model_copy(
        update={"id": "A", "event_id": "A", "source": "independent"}
    )
    req.observations = [twin, revision, older]
    [candidate] = supply(req)
    assert candidate.fields["minutes"].value == "30"
    assert candidate.fields["minutes"].evidence == ["A"]
    req.at = older.available_at
    [prior] = supply(req)
    assert prior.fields["minutes"].value == "45"
    assert prior.fields["minutes"].evidence == [older.event_id]


def test_permissions_restore_and_mixed_row() -> None:
    req = request(variant="revoke")
    first, *_, revoked = req.observations
    req.allowed = ["minutes", "place"]
    mixed = first.model_copy(update={"text": "确认 minutes=45;place=家"})
    req.observations = [mixed, revoked]
    batch = provide(req)
    assert not batch.candidates
    assert batch.missing == {"denied": 1, "mixed_scope": 1}
    req.observations.append(
        revoked.model_copy(
            update={
                "text": "恢复授权 minutes",
                "id": "r",
                "event_id": "rr",
                "revision": 99,
            }
        )
    )
    [complete, *_] = supply(req)
    assert set(complete.fields) == set(req.allowed)


def test_oversized_value_is_not_truncated_or_replaced() -> None:
    req = request()
    req.observations[0].text = "确认 minutes=" + "1" * 1001
    batch = provide(req)
    assert batch.status == "construction_failed"
    assert not batch.candidates
