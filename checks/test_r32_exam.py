import json
import socket
import struct
from concurrent.futures import ThreadPoolExecutor
from time import monotonic

import pytest

from dbe.context_demo import fixture
from dbe.context_flow import run
from dbe.context_profiles import PROFILES
from dbe.context_types import Demo, Paper
from dbe.exam import freeze
from dbe.r3_contract import Batch
from dbe.shadow_bridge import (
    MAX_BYTES,
    LocalProvider,
    Request,
    Response,
    read_frame,
    write_frame,
)


@pytest.mark.parametrize("scene", list(PROFILES))
@pytest.mark.parametrize("variant", ["base", "update", "switch"])
def test_same_exam_before_either_supplier(scene, variant):
    x = fixture(Demo(scene=scene, variant=variant))
    exam = freeze(x.task)
    private = exam.inspect()
    assert private["status"] == "waiting" and private["plan"]["reference"]
    private["plan"]["reference"].clear()
    assert exam.inspect()["plan"]["reference"]
    rubric = exam.rubric()
    assert rubric["items"] and "reference" not in json.dumps(rubric)

    def empty(req):
        assert (
            not {"brief", "question", "reference", "plan", "score", "required"}
            & req.model_dump().keys()
        )
        return []

    a = run(x, provider=empty, expected_exam=exam)
    b = run(x, expected_exam=exam)
    assert a.internal["reason"] == "empty_pool" and b.permit
    assert a.internal["exam_id"] == b.internal["exam_id"] == exam.exam_id


def test_frozen_paper_fences_drift_before_provider_call():
    x = fixture(Demo(variant="base"))
    exam = freeze(x.task)

    def never(req):
        pytest.fail("called before verifying sealed exam")

    for y in [
        fixture(Demo(variant="switch")),
        fixture(Demo(variant="update")),
        fixture(Demo(variant="base", count=1)),
    ]:
        assert (
            run(y, provider=never, expected_exam=exam).internal["reason"]
            == "stale_revision"
        )
    cfg = dict(
        version="changed",
        allowed=list(PROFILES["fitness"].labels),
        scene="fitness",
        purpose="workout",
    )
    assert (
        run(x, provider=never, expected_exam=exam, policy=cfg).internal["reason"]
        == "stale_revision"
    )


def test_reject_omission_and_preference_promoted():
    x = fixture(Demo(variant="base"))
    fields = ["minutes", "place", "equipment"]
    x.task.proposals = [
        Paper(id="miss", fields=fields[:2]),
        Paper(id="over", fields=fields + ["format"]),
    ]
    exam = freeze(x.task)
    assert exam.rubric()["status"] == "abstain"
    assert {r["reason"] for r in exam.inspect()["plan"]["papers"]} == {
        "missing",
        "promoted",
    }
    assert not run(x, provider=lambda r: pytest.fail()).permit


@pytest.mark.parametrize(
    "kind", ["duplicate", "large", "unknown", "stale", "silent", "short"]
)
def test_no_fallback_if_provider_incomplete(kind):
    def reply(conn):
        with conn:
            req = Request.model_validate(read_frame(conn, monotonic() + 3))
            if kind == "silent":
                conn.recv(1)
                return
            if kind == "large":
                conn.sendall(struct.pack("!I", MAX_BYTES + 1))
                return
            if kind == "short":
                conn.sendall(b"12")
                return
            if kind == "stale":
                batch = Batch(binding=req.body.binding, candidates=[])
                write_frame(
                    conn,
                    Response(request_digest="0" * 64, batch=batch),
                    monotonic() + 1,
                )
                return
            data = (
                b'{"schema_version":"d1-shadow/1","batch":1,"batch":2}'
                if kind == "duplicate"
                else b'{"schema_version":"unsupported","note":"not-logged"}'
            )
            conn.sendall(struct.pack("!I", len(data)) + data)

    with ThreadPoolExecutor(1) as pool:
        a, b = socket.socketpair()
        future = pool.submit(reply, b)
        r = run(
            fixture(Demo()),
            provider=LocalProvider(a, 100 if kind == "silent" else 1500),
        )
        future.result(4)
    assert not r.permit and "not-logged" not in str(r.internal)
    assert r.internal["reason"] == ("timeout" if kind == "silent" else "invalid_batch")


def test_separate_supplier_process():
    from probes.shadow_bridge import example

    result = example()
    assert result["status"] == "ready" and result["dispatched"] == 0


def test_budget_changes_checks_never_hard_scope():
    from dbe.check_budget import CheckBudget

    x = fixture(Demo(count=50))
    affordable = CheckBudget(max_units=4)
    costly = CheckBudget(max_units=4, units={"format": 3})
    a = freeze(x.task, budget=affordable)
    b = freeze(x.task, budget=costly)
    assert a.exam_id != b.exam_id
    assert a.inspect()["plan"]["required"] == b.inspect()["plan"]["required"]
    assert a.inspect()["plan"]["optional"] == ["format"]
    assert b.inspect()["plan"]["optional"] == []
    out = run(x, expected_exam=b, budget=costly)
    assert out.permit and "format" not in out.permit.projection
    assert run(x, expected_exam=b).internal["reason"] == "stale_revision"
    assert not run(x, budget=CheckBudget(max_units=2)).permit


def test_fifty_rubrics_and_closed_form_control():
    from itertools import combinations
    from random import Random

    from dbe.check_budget import CheckBudget

    keys = list(PROFILES["fitness"].labels)
    setup = {k: "optional" for k in keys}
    setup["place"] = "required"
    x = fixture(Demo(variant="base", confirmed=setup))
    random = Random(7417)
    for _ in range(25):
        budget = CheckBudget(
            max_units=random.randint(1, 12),
            units={k: random.randint(1, 3) for k in keys},
        )
        options = [k for k in keys if k != "place"]
        allowed = [
            (10 + 2 * n - c, -c)
            for n in range(8)
            for subset in combinations(options, n)
            if (c := budget.cost(["place", *subset])) <= budget.max_units
        ]
        for count in (1, 50):
            x.task.count = count
            plan = freeze(x.task, budget=budget).inspect()["plan"]
            assert len({tuple(p["bonus"]) for p in plan["papers"]}) == count
            if not allowed:
                assert plan["status"] == "abstain"
            else:
                win = plan["papers"][0]
                assert win["selected"] and (
                    win["score"],
                    -win["verification_units"],
                ) == max(allowed)


def test_reviewer_paper_route_is_separate_and_never_computes_packages(
    tmp_path, monkeypatch
):
    from fastapi.testclient import TestClient

    from dbe import local_pilot

    monkeypatch.setattr(
        local_pilot, "run", lambda *a, **kw: pytest.fail("supplier access")
    )
    with TestClient(local_pilot.create_app(str(tmp_path / "test.db"))) as c:
        path = "/api/r32/exam"
        for role in ["operator", "approver", "consumer", "reviewer"]:
            c.post("/session", data=dict(tenant="demo", role=role))
            res = c.post(path, json={"count": 50, "variant": "update"})
            if role != "reviewer":
                assert res.status_code == 403
                continue
            body = res.json()
            assert body["provider_calls"] == 0 and body["status"] == "waiting"
            assert (
                body["comparison"]["margin"] == 1 and len(body["rubric"]["items"]) == 4
            )
            assert not {"reference", "preview", "packages", "winner"} & body.keys()
            assert res.headers["cache-control"] == "no-store"
