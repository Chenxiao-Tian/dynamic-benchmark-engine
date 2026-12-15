"""Offline example with trusted approvals and a restricted provider."""

import json
from dataclasses import asdict

from dbe.confirmed_shadow import Approval, Confirmation, assess
from dbe.context_demo import fixture
from dbe.context_provider import provide
from dbe.context_types import Demo
from dbe.r3_contract import snapshot
from dbe.wire import digest


def demo():
    raw = fixture(Demo(variant="base", count=1), include_candidates=False)
    confirmed = fixture(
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
        version="policy01",
        allowed=["minutes", "focus", "place", "format"],
    )
    grant = Confirmation(
        tenant_id="north",
        task_id="job",
        snapshot_id=snapshot(confirmed.task),
        policy_digest=digest(a.model_dump()),
        expires_at="2026-12-08T15:04:00+08:00",
        allowed=["minutes", "focus", "place"],
    )
    output = {}
    for name, x, allowed in (
        ("raw", raw, grant),
        ("no_confirmation", confirmed, None),
        ("confirmed", confirmed, grant),
    ):
        calls = []

        def receive(req, sink=calls):
            sink.append(sorted(req.allowed))
            return provide(req)

        result = assess(
            x,
            tenant_id="north",
            task_id="job",
            approval=lambda: a,
            confirmation=lambda current=allowed: current,
            provider=receive,
        )
        assert not result.dispatch_allowed
        assert calls == ([["focus", "minutes"]] if name == "confirmed" else [])
        output[name] = {"provider_fields_per_call": calls, **asdict(result)}
    return output


if __name__ == "__main__":
    print(json.dumps(demo(), indent=2))
