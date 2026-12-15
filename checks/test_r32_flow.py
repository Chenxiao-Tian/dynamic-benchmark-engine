"""New failure witnesses for the R3.1 pilot coordinator."""

from dataclasses import replace

import pytest

from dbe.context_demo import fixture
from dbe.context_flow import run
from dbe.context_provider import provide
from dbe.context_store import ContextStore
from dbe.context_types import Demo
from dbe.store import Conflict, Store


def test_new_confirmation_does_not_rewrite_yesterday():
    x = fixture(Demo(variant="noise", confirmed={"place": "required"}))
    x.task.previous_brief = None
    out = run(x)
    assert out.internal["trigger"]["action"] == "replan"
    assert out.internal["preview"] == {"place": "家"}


def test_provider_cannot_change_budget():
    def changing(req):
        req.limit = 25
        return provide(req)

    out = run(fixture(Demo()), provider=changing)
    assert out.permit is None and out.internal["reason"] == "invalid_batch"


def test_free_form_provider_metrics_never_reach_logs():
    def with_notes(req):
        return replace(provide(req), missing={"unvetted-text": 4})

    out = run(fixture(Demo()), provider=with_notes)
    assert out.permit is None and "unvetted" not in str(out.internal)


def test_skip_checks_existing_task_owner(tmp_path):
    db = Store(str(tmp_path / "case.sqlite"), b"z" * 32)
    db.migrate()
    store = ContextStore(db, "demo")
    out = run(fixture(Demo(variant="base")), storage=store, event_id="begin")
    assert out.permit
    new = fixture(Demo(variant="noise"))
    new.task.principal = "second"
    for row in new.task.observations:
        row.access = ["second/fitness/workout"]
    with pytest.raises(Conflict):
        run(new, storage=store, event_id="reuse")
    assert store.current("simulation")["revision"] == 1
