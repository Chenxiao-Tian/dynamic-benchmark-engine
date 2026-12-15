"""Exhaust the confirmed-only field subsets in the synthetic shadow service.

Run with python -m probes.r32_scope_matrix. No textual cases, saved labels,
outbound calls or generated datasets. Each subset gets one grant-removal
control. For singletons the only narrower confirmation is no grant at all.
"""

from __future__ import annotations

import json
from collections import Counter
from datetime import datetime, timedelta
from itertools import combinations
from typing import Any, Literal, cast

from dbe.confirmed_shadow import Approval, Confirmation, assess
from dbe.context_demo import fixture
from dbe.context_profiles import PROFILES, SceneName
from dbe.context_provider import Batch, provide
from dbe.context_types import Demo
from dbe.r3_contract import ProviderRequest, snapshot
from dbe.wire import digest


def check_pair(
    approval: Approval, fields: tuple[str, ...], remove: int
) -> Counter[str]:
    scope = set(fields)
    roles: dict[str, Literal["required", "optional", "forbidden", "ignore"]] = {
        k: "required" if k in scope else "forbidden" for k in approval.allowed
    }
    x = fixture(
        Demo(scene=approval.scene, variant="base", count=1, confirmed=roles),
        include_candidates=False,
    )
    task = x.task
    task_id = "scope-" + digest([approval.scene, fields])[:20]
    c = Confirmation(
        tenant_id="simulation",
        task_id=task_id,
        snapshot_id=snapshot(task),
        policy_digest=digest(approval.model_dump()),
        expires_at=(
            datetime.fromisoformat(x.recheck_at) + timedelta(minutes=1)
        ).isoformat(),
        allowed=list(fields),
    )
    # The base fixture emits exactly one single-field record per registered
    # key. Check entire records, independently of the engine's source decoder.
    original = {
        o.text.partition(" ")[2].partition("=")[0]: o for o in task.observations
    }
    assert original.keys() == set(approval.allowed) and len(original) == len(
        task.observations
    )
    expected = {original[k].id: original[k] for k in fields}
    counts: Counter[str] = Counter(denied_provider_calls=0, dispatch_allowed=0)

    def observe(req: ProviderRequest) -> Batch:
        counts["provider_calls"] += 1
        assert len(req.allowed) == len(fields) and set(req.allowed) == scope, task_id
        assert req.binding.tenant_id == c.tenant_id and req.binding.task_id == task_id
        assert req.binding.snapshot_id == c.snapshot_id and req.at == task.at
        assert len(req.observations) == len(expected)
        assert {o.id: o for o in req.observations} == expected, task_id
        counts["records_checked"] += len(expected)
        return provide(req)

    ok = assess(
        x,
        tenant_id=c.tenant_id,
        task_id=task_id,
        approval=lambda: approval,
        confirmation=lambda: c,
        provider=observe,
    )
    assert counts["provider_calls"] == 1, (task_id, ok)
    assert (ok.status, ok.reason, ok.preview_size, ok.dispatch_allowed) == (
        "shadow",
        "verified_preview",
        len(fields),
        False,
    ), (task_id, ok)
    counts["verified_subsets"] += 1
    reduced = list(fields)
    reduced.pop(remove)
    # Confirmation enforces nonempty allowed. None represents a fully
    # withdrawn grant and is tested separately from a nonempty partial grant.
    grant = Confirmation(**dict(c.model_dump(), allowed=reduced)) if reduced else None

    def reject_call(_: ProviderRequest) -> Batch:
        counts["denied_provider_calls"] += 1
        raise AssertionError(f"unexpected provider call on denied case {task_id}")

    denied = assess(
        x,
        tenant_id=c.tenant_id,
        task_id=task_id,
        approval=lambda: approval,
        confirmation=lambda: grant,
        provider=reject_call,
    )
    reason = "policy_denied" if reduced else "unconfirmed_scope"
    assert (
        denied.status,
        denied.reason,
        denied.preview_size,
        denied.dispatch_allowed,
    ) == ("blocked", reason, 0, False), (task_id, denied)
    counts["blocked_subsets"] += 1
    counts[reason] += 1
    counts["dispatch_allowed"] += int(ok.dispatch_allowed) + int(
        denied.dispatch_allowed
    )
    assert counts["denied_provider_calls"] == counts["dispatch_allowed"] == 0
    return counts


def check_scene(scene: SceneName) -> Counter[str]:
    profile = PROFILES[scene]
    a = Approval(
        mode="synthetic_only",
        scene=scene,
        version="scope-matrix-1",
        purpose=profile.purpose,
        allowed=list(profile.labels),
    )
    counts: Counter[str] = Counter()
    n = len(a.allowed)
    for width in range(1, n + 1):
        for i, fields in enumerate(combinations(a.allowed, width)):
            counts.update(check_pair(a, fields, i % width))
    assert (
        counts["verified_subsets"]
        == counts["blocked_subsets"]
        == counts["provider_calls"]
        == 2**n - 1
    )
    assert counts["unconfirmed_scope"] == n and counts["policy_denied"] == 2**n - 1 - n
    assert counts["records_checked"] == n * 2 ** (n - 1)
    return counts


def run() -> dict[str, Any]:
    if not __debug__:
        raise RuntimeError("Run without -O to retain scope checks")
    scenes: dict[str, Counter[str]] = {}
    totals: Counter[str] = Counter()
    for scene in PROFILES:
        counts = check_scene(cast(SceneName, scene))
        scenes[scene] = counts
        totals.update(counts)
    return dict(
        mode="synthetic_confirmed_only",
        control="one_required_grant_removed_per_subset",
        singleton_control="no_confirmation",
        by_scene=scenes,
        total=totals,
        assessments=totals["verified_subsets"] + totals["blocked_subsets"],
    )


if __name__ == "__main__":
    print(json.dumps(run(), indent=2, sort_keys=True))
