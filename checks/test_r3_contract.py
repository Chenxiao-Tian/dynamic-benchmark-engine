from copy import deepcopy

import pytest
from pydantic import ValidationError

from dbe.context_demo import fixture
from dbe.context_flow import run
from dbe.context_provider import provide
from dbe.context_types import Demo
from dbe.r3_contract import Batch, Goal, Permit, ProviderRequest, snapshot


def test_narrow_policy_omits_bonus_without_mutating_sealed_audit():
    inputs = []
    x = fixture(Demo())
    cfg = dict(
        scene="fitness",
        purpose="workout",
        version="trial",
        allowed=["place", "minutes", "equipment"],
    )

    def spy(req):
        inputs.append(req)
        return provide(req)

    y = run(x, policy=cfg, provider=spy)
    assert y.internal["status"] == "ready", y.internal
    assert set(y.internal["preview"]) == set(cfg["allowed"])
    assert len(inputs) == 1 and len(inputs[0].observations) == 4
    assert set(inputs[0].model_dump()) == {
        "binding",
        "at",
        "allowed",
        "observations",
        "limit",
    }
    assert not run(x, policy=dict(cfg, allowed=["place"]), provider=spy).permit
    assert len(inputs) == 1


def test_scope_revalidation_and_replay():
    x = fixture(Demo())
    out = run(x)
    p = out.permit
    assert p and Permit.model_validate_json(p.model_dump_json()) == p
    assert snapshot(x.task) == snapshot(
        x.task.model_copy(
            update=dict(count=1, observations=list(reversed(x.task.observations)))
        )
    )
    assert snapshot(x.task) != snapshot(x.task.model_copy(update=dict(brief="换目标")))
    with pytest.raises(ValidationError):
        Permit.model_validate(
            dict(p.model_dump(), binding=dict(p.binding.model_dump(), entity="wrong"))
        )
    with pytest.raises(ValidationError):
        Goal(required=["place"], forbidden=["place"])
    with pytest.raises(ValidationError):
        ProviderRequest(
            binding=p.binding, at=x.task.at, allowed=[], observations=[], reference={}
        )
    x.expected_plan_id = "0" * 64
    assert run(x).internal["reason"] == "stale_revision"


def test_supply_cannot_change_paper_or_cross_scope():
    x = fixture(Demo())

    def late(req):
        return Batch(
            binding=req.binding.model_copy(update={"revision": 3}), candidates=[]
        )

    a = run(x)
    b = run(x, provider=late)
    c = run(x, provider=lambda req: [])
    assert not b.permit and b.internal["reason"] == "stale_revision"
    assert c.internal["reason"] == "empty_pool"
    assert a.internal["plan_id"] == b.internal["plan_id"] == c.internal["plan_id"]
    assert a.internal["papers"] == b.internal["papers"] == c.internal["papers"]

    def delay(req):
        raise TimeoutError()

    assert run(x, provider=delay).internal["reason"] == "timeout"
    assert (
        run(x, provider=lambda req: deepcopy(x.candidates)).internal["reason"]
        == "invalid_batch"
    )


@pytest.mark.parametrize(
    "scene", ["breakfast", "ride", "fitness", "shopping", "meeting"]
)
@pytest.mark.parametrize("variant", ["base", "update", "switch"])
def test_source_budget_is_not_one_full_packet_and_only_tiny_subsets(scene, variant):
    x = fixture(Demo(scene=scene, variant=variant, count=1))
    result = run(x)
    eligible = [r for r in result.internal["packages"] if r["eligible"]]
    assert len(eligible) >= 2
    assert len(eligible[0]["fields"]) < 8
    assert eligible[0]["score"] == 32
    assert eligible[-1]["score"] == 30
