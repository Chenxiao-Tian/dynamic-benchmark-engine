"""Safe offline tests for the optional framework probes. No upstream checkout needed."""

from __future__ import annotations

import json
from datetime import datetime

import pytest

from dbe.scenarios import dinner
from probes.clock import checked, intake, native_clock, projected, unique


def expense_record():
    claim = {
        "amount": 18.20,
        "approval_history": [],
        "approver_id": "x",
        "claim_id": "x",
        "claimant_id": "x",
        "description": "hidden",
        "document_id": "x",
        "status": "x",
        "submission_date": "x",
    }
    return {
        "env_class_name": "CorporateExpenseReimbursementSystem",
        "env_id": "synthetic",
        "task_id": "one",
        "init_config": {
            "claims": {"2": claim, "1": dict(claim, amount=25)},
            "documents": {},
            "users": {},
            "init_config": {},
        },
        "task": "Synthetic pending instructions",
        "checklist_with_func": [{"check_item": "x", "check_func": "do_not_execute"}],
    }


def test_quarantine_and_strict_shape():
    raw = expense_record()
    observed = intake(raw)
    assert observed["pair"] == [2500, 1820]
    assert observed["quarantined"] == 1
    assert observed["state"] == "PENDING_REVIEW"
    assert not any(
        x in json.dumps(observed)
        for x in ("do_not_execute", "hidden", "Synthetic pending instructions")
    )
    with pytest.raises(ValueError, match="envelope"):
        intake(dict(raw, unrecognized="danger"))
    with pytest.raises(ValueError, match="duplicate"):
        json.loads('{"field":1,"field":2}', object_pairs_hook=unique)


@pytest.mark.parametrize("amount", [-10, True, "10", 10.001, 1e40, float("nan")])
def test_invalid_amount(amount):
    raw = expense_record()
    raw["init_config"]["claims"]["1"]["amount"] = amount
    with pytest.raises(ValueError):
        intake(raw)


def test_hash_pin_rejects_unreviewed_clock(tmp_path):
    script = tmp_path / "time_manager.py"
    script.write_text("raise RuntimeError()")
    with pytest.raises(ValueError, match="unreviewed"):
        checked(script, "time_manager")


def test_native_coarse_dispatch_rejects_backfill():
    s = dinner(transient=True)
    start = datetime.fromisoformat(s["fixed"][0])
    events = [
        [
            int((datetime.fromisoformat(o["available_at"]) - start).total_seconds()),
            o["id"],
        ]
        for o in s["observations"]
    ]

    def replay(period):
        return projected(
            s,
            start,
            native_clock(
                {"events": events, "period": period, "steps": 2100 // period + 1}
            ),
        )

    fine, coarse = replay(60), replay(300)
    assert fine["effective_order"] == coarse["effective_order"]
    assert fine["dynamic_queries"] == [["d4", 1380, "C"]]
    assert coarse["dynamic_queries"] == []
    assert coarse["missed"] == {"d4": "missed_window"}
