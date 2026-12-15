"""End-to-end, synthetic, local preview. No evaluation holdout is loaded."""

import json
from pathlib import Path
from typing import Any

import pytest

from probes import context_pilot


@pytest.fixture(scope="module")
def report() -> dict[str, Any]:
    return context_pilot.build_report()


def test_required_positions(report: dict[str, Any]) -> None:
    matrix = report["matrix"]
    rows = matrix["rows"]
    assert (
        len({(r["scene"], r["variant"], r["late_revocation"]) for r in rows})
        == len(rows)
        == 60
    )
    assert matrix["actions"] == {
        "start": 10,
        "replan": 10,
        "refresh": 10,
        "stop": 20,
        "skip": 10,
    }
    assert matrix["statuses"] == {
        "ready": 15,
        "blocked": 20,
        "unchanged": 5,
        "abstain": 20,
    }
    assert matrix["passed"] == 60, [r for r in rows if r["errors"]]
    assert all(r["elapsed_ns"] > 0 and r["at"] < r["recheck_at"] for r in rows)
    assert all(not r["fields"] for r in rows if r["late_revocation"])


def test_semantic_contrasts_and_controls(report: dict[str, Any]) -> None:
    assert report["ok"]
    assert report["semantics"]["passed"] >= 9
    assert report["controls"]["passed"] >= 9
    assert not report["controls"]["statuses"].get("ready")
    cases = {r["variant"]: r for r in report["semantics"]["rows"]}
    assert cases["synonym"]["action"] == "skip"
    assert cases["activity"]["action"] == "replan"
    assert set(cases["carry"]["fields"]) - set(cases["cancel"]["fields"]) == {"mode"}
    assert cases["preference"]["optional"] == ["partner"]
    assert "partner" in cases["today"]["required"]
    content = json.dumps(report, ensure_ascii=False)
    for secret in (
        "弹力带",
        "demo01",
        "公司前台",
        "会议室 A",
        "proofs",
        "previous_brief",
    ):
        assert secret not in content


def test_report_writer_refuses_overwrite_and_fails_on_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "probe.json"
    monkeypatch.setattr(context_pilot, "build_report", lambda: {"ok": False})
    assert context_pilot.main(["--out", str(path)]) == 1
    assert json.loads(path.read_text()) == {"ok": False}
    with pytest.raises(FileExistsError):
        context_pilot.main(["--out", str(path)])


def test_corrupted_preview_is_detected(monkeypatch: pytest.MonkeyPatch) -> None:
    run = context_pilot.run

    def corrupt(*args: Any, **kwargs: Any) -> Any:
        result = run(*args, **kwargs)
        if result.permit:
            result.internal["preview"]["unrequested"] = "forbidden"
        return result

    monkeypatch.setattr(context_pilot, "run", corrupt)
    row = context_pilot.check_case(next(context_pilot.positions()))
    assert "projection" in row["errors"]
    assert "forbidden" not in str(row)


def test_plan_order_does_not_change_source_pool() -> None:
    from dbe.context_demo import fixture
    from dbe.context_types import Demo, Paper

    x = fixture(Demo(variant="base"))
    fields = ["minutes", "place", "equipment"]
    x.task.proposals = [
        Paper(id="required", fields=fields),
        Paper(id="with_preference", fields=fields, bonus=["format"]),
    ]
    a = context_pilot.run(x).internal
    x.task.proposals.reverse()
    b = context_pilot.run(x).internal
    assert a["status"] == b["status"] == "ready"
    assert a["supply"]["pool_id"] == b["supply"]["pool_id"]
    assert a["preview"] == b["preview"]
