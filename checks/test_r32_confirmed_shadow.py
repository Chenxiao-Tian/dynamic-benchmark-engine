from dataclasses import asdict

import pytest

from dbe.confirmed_shadow import Approval, Confirmation, assess
from dbe.context_demo import fixture
from dbe.context_profiles import PROFILES
from dbe.context_provider import provide
from dbe.context_types import Demo
from dbe.r3_contract import snapshot
from dbe.wire import digest


def example():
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
        version="v-01",
        allowed=list(PROFILES["fitness"].labels),
    )
    c = Confirmation(
        tenant_id="north",
        task_id="job",
        snapshot_id=snapshot(x.task),
        policy_digest=digest(a.model_dump()),
        expires_at="2026-12-08T15:04:00+08:00",
        allowed=["minutes", "focus", "place"],
    )
    return x, a, c


def probe(x, a, c, provider):
    return assess(
        x,
        tenant_id="north",
        task_id="job",
        approval=lambda: a,
        confirmation=lambda: c,
        provider=provider,
    )


def test_positive_authorization_precedes_provider_and_excludes_other_fields():
    x, a, c = example()

    def spy(req):
        assert set(req.allowed) == {"minutes", "focus"}
        assert len(req.observations) == 2
        assert all(
            "place" not in o.text and "format" not in o.text for o in req.observations
        )
        return provide(req)

    assert asdict(probe(x, a, c, spy)) == dict(
        status="shadow",
        reason="verified_preview",
        preview_size=2,
        dispatch_allowed=False,
    )


@pytest.mark.parametrize(
    "field,value",
    [
        ("tenant_id", "wrong"),
        ("task_id", "old"),
        ("snapshot_id", "old"),
        ("expires_at", "2026-12-08T15:00:00+08:00"),
        ("policy_digest", "old"),
        ("allowed", ["minutes"]),
    ],
)
def test_contract_change_stops_before_provider(field, value):
    x, a, c = example()
    setattr(c, field, value)
    assert probe(x, a, c, lambda r: pytest.fail()).status == "blocked"


def test_recheck_merchant_and_explicit_grant():
    x, a, c = example()

    def spy(req):
        c.allowed.remove("focus")
        return provide(req)

    assert probe(x, a, c, spy).reason == "authority_changed"


@pytest.mark.parametrize("scene", list(PROFILES))
def test_raw_string_does_not_authorize_any_external_candidate(scene):
    x, a, c = example()
    y = fixture(Demo(scene=scene, count=1, variant="base"), include_candidates=False)
    assert probe(y, a, c, lambda r: pytest.fail()).status == "clarify"
