"""Same-input R3.1/R3.2 probes. Import dbe from a single checkout per process.

Python module mode uses the current checkout. To select a historical checkout,
run this file by path with that checkout alone on PYTHONPATH. All probes use
synthetic observations and newly created SQLite databases. No dispatch.
"""

import json
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

from dbe import context_fence
from dbe.context_demo import fixture
from dbe.context_flow import run
from dbe.context_receipts import enqueue_local
from dbe.context_store import ContextStore
from dbe.context_types import Demo, Preview
from dbe.store import Store


def _window(text: str) -> Preview:
    x = fixture(Demo(variant="base", count=1, revoke_before_delivery=True))
    x.updates = x.updates[:1]
    change = x.updates[0]
    change.kind = "permission" if "授权" in text else "message"
    change.text = text
    change.valid_from = x.task.at.replace("15:00:00", "15:02:00")
    change.valid_to = x.task.at.replace("15:00:00", "15:03:00")
    x.recheck_at = x.task.at.replace("15:00:00", "15:04:00")
    return x


def _database_probe(cls: type[ContextStore], retry: bool) -> dict[str, Any]:
    with TemporaryDirectory() as workspace:
        db = Store(str(Path(workspace) / "probe.sqlite"))
        db.migrate()
        store = cls(db, "demo")
        x = fixture(Demo(variant="base", count=1))
        initial = run(x, task_id="queued", event_id="first", storage=store)
        assert initial.permit
        key = enqueue_local(store, initial.permit, x.recheck_at, [])
        if retry:
            signal = run(
                _window("更正 minutes=20"),
                task_id="queued",
                event_id="first",
                storage=store,
            )
        else:
            signal = run(
                fixture(Demo(variant="revoke", count=1)),
                task_id="another",
                event_id="control",
                storage=store,
            )
        current = store.delivery(key)
        return dict(
            control_status=signal.internal["status"],
            control_reason=signal.internal["reason"],
            queue_status=current["status"],
            invalidated=current["invalidated"],
            received=store.local_received(key),
        )


def probe() -> dict[str, Any]:
    windows = {}
    for label, text in (
        ("temporary_correction", "更正 minutes=20"),
        ("new_proof_same_value", "更正 minutes=45"),
        ("temporary_withdrawal", "撤销授权 minutes"),
        ("temporary_retraction", "撤回 minutes"),
        ("optional_change", "更正 format=单次提示"),
        ("irrelevant_note", "无关 通知"),
    ):
        result = run(_window(text)).internal
        windows[label] = dict(
            status=result["status"],
            reason=result["reason"],
            projected_fields=len(result["preview"]),
        )
    shared = getattr(context_fence, "ScopeContextStore", None)
    return dict(
        kind="synthetic_only",
        dispatches=0,
        minutes={"initial": 0, "arrives": 1, "effective": 2, "expires": 3, "check": 4},
        windows=windows,
        duplicate_event=_database_probe(ContextStore, True),
        separate_tasks=_database_probe(ContextStore, False),
        shared_consent=_database_probe(shared, False) if shared else None,
    )


def test_probes() -> None:
    result = probe()
    for name, entry in result["windows"].items():
        if name == "irrelevant_note":
            assert entry["status"] == "ready"
        else:
            assert entry["status"] == "blocked" and entry["projected_fields"] == 0
    assert result["duplicate_event"]["invalidated"]
    assert result["shared_consent"]["invalidated"]
    assert not result["separate_tasks"]["invalidated"]
    for field in ("duplicate_event", "shared_consent", "separate_tasks"):
        assert not result[field]["received"]


if __name__ == "__main__":
    print(json.dumps(probe(), indent=2, sort_keys=True))
