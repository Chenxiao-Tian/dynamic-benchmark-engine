"""Integration tests for bounded synthetic HTTP trials and offline reconciliation."""

from __future__ import annotations

import json
import threading
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

import pytest

from dbe import runtime
from examples.sut import server
from probes import field_trial as trial


def test_example_ignores_configured_endpoint_and_offline_is_dispatch_free(
    tmp_path, monkeypatch
):
    monkeypatch.setenv("DBE_SUT_URL", "http://127.0.0.1:1/context")
    out = tmp_path / "demo"
    result = trial.collect(out, families=["dinner", "authorization"], repeats=2)
    data = result["summary"]
    assert result["checks_passed"] and data["items"] == 18
    assert data["all_passed"] == data["any_passed"] == 18
    assert data["attempts"] == data["passed"] == result["receipts"]["matched"] == 36
    assert data["vs_latest"]["wins"] > 0 and data["vs_rule"]["losses"] == 0
    assert data["latency_ms"]["max"] >= data["latency_ms"]["p95"] >= 0
    assert data["answer_changes"] == data["outcome_changes"] == 0
    assert set(result["by_family"]) == {"dinner", "authorization"}
    assert result["budget"]["estimated_micros"] is None
    assert "127.0.0.1" not in json.dumps(result)
    with patch.object(runtime, "invoke", side_effect=AssertionError):
        assert trial.verify(out, trial.file_hash(out / "comparison.json")) == result
        with pytest.raises(ValueError, match="pin"):
            trial.verify(out, "f" * 64)
        (out / "service.json").write_text("[]")
        with pytest.raises(ValueError, match="receipt"):
            trial.verify(out)
    with pytest.raises(FileExistsError):
        trial.collect(out, families=["dinner"])


def test_missing_receipts_and_failed_calls_never_drop_from_denominator(
    tmp_path, monkeypatch
):
    class Partial(server.Handler):
        def do_POST(self):
            # First pass succeeds without receipts. Second pass returns HTTP 503.
            if calls[0] < 7:
                calls[0] += 1
                super().do_POST()
            else:
                self.respond(503)

    calls = [0]
    monkeypatch.delenv("DBE_RECEIPTS", raising=False)
    out = tmp_path / "errors"
    with ThreadingHTTPServer(("127.0.0.1", 0), Partial) as sut:
        monkeypatch.setenv("DBE_SUT_URL", f"http://127.0.0.1:{sut.server_port}/context")
        thread = threading.Thread(target=sut.serve_forever, daemon=True)
        thread.start()
        try:
            report = trial.collect(
                out,
                families=["dinner"],
                repeats=2,
                receipts=tmp_path / "missing.jsonl",
                system_id="test-v1",
                unit_micros=100,
                budget_micros=1400,
            )
        finally:
            sut.shutdown()
            thread.join()
    assert not report["checks_passed"]
    assert report["receipts"]["missing"] == 14
    assert report["summary"]["errors"] == {"unavailable": 7}
    assert report["summary"]["passed"] == 7
    assert report["summary"]["attempts"] == 14
    assert report["summary"]["any_passed"] == 7
    assert report["summary"]["all_passed"] == 0
    assert report["summary"]["outcome_changes"] == 7
    assert report["budget"]["estimated_micros"] == 1400
    assert trial.verify(out) == report
    assert trial.main(["verify", "--out", str(out)]) == 1


def test_exact_receipt_join_rejects_duplicate_extra_mismatch_and_malformed(tmp_path):
    receipt = dict(invocation="a", request_digest="0" * 64, submission_digest="1" * 64)
    second = dict(receipt, invocation="b")
    receipts = tmp_path / "service.jsonl"
    receipts.write_text(
        "".join(
            json.dumps(doc) + "\n"
            for doc in [
                receipt,
                receipt,
                dict(second, submission_digest="2" * 64),
                dict(receipt, invocation="c"),
                dict(receipt, raw="sensitive"),
            ]
        )
        + '{"invocation":"a",'
        + json.dumps(receipt)[1:]
        + "\n"
    )
    snapshot = trial.snapshot(receipts)
    assert "sensitive" not in json.dumps(snapshot)
    result = trial.join({"a": receipt, "b": second}, snapshot)
    assert not result["complete"]
    for field in ("duplicate", "extra", "mismatch"):
        assert result[field] == 1
    assert result["malformed"] == 2


@pytest.mark.parametrize(
    "options",
    [
        {"max_calls": 13},
        {"repeats": 1},
        {"families": ["dinner", "dinner"]},
        {"unit_micros": 100, "budget_micros": 1399},
        {"unit_micros": 100},
        {"budget_micros": 0},
        {"system_id": "unpaired"},
        {"system_id": "wrong-address", "receipts": Path("unused.jsonl")},
    ],
)
def test_preflight_rejects_before_dispatch(tmp_path, monkeypatch, options):
    monkeypatch.setenv("DBE_SUT_URL", "https://example.invalid/")
    args = {"families": ["dinner"], "repeats": 2} | options
    with (
        patch.object(runtime, "invoke", side_effect=AssertionError),
        pytest.raises(ValueError),
    ):
        trial.collect(tmp_path / "bad", **args)


def test_archive_and_summary_drift(tmp_path):
    out = tmp_path / "example"
    report = trial.collect(out, families=["dinner"], repeats=2)
    comparison = out / "comparison.json"
    original = comparison.read_bytes()
    report["summary"]["passed"] = 0
    comparison.write_text(json.dumps(report))
    with pytest.raises(ValueError, match="summary"):
        trial.verify(out)
    comparison.write_bytes(original)
    with (out / "executions.jsonl.gz").open("ab") as stream:
        stream.write(b"x")
    with pytest.raises(ValueError, match="archive"):
        trial.verify(out)


def test_valid_receipts_do_not_turn_unstable_answers_into_a_pass(tmp_path, monkeypatch):
    receipts = tmp_path / "dedicated.jsonl"
    monkeypatch.setenv("DBE_RECEIPTS", str(receipts))
    original = server.answer
    calls = 0

    def varying_answer(packet):
        nonlocal calls
        calls += 1
        if calls <= 7:
            return original(packet)
        return {"fields": {}}

    monkeypatch.setattr(server, "answer", varying_answer)
    out = tmp_path / "drift"
    with ThreadingHTTPServer(("127.0.0.1", 0), server.Handler) as sut:
        monkeypatch.setenv("DBE_SUT_URL", f"http://127.0.0.1:{sut.server_port}/context")
        thread = threading.Thread(target=sut.serve_forever, daemon=True)
        thread.start()
        try:
            report = trial.collect(
                out,
                families=["dinner"],
                repeats=2,
                receipts=receipts,
                system_id="two-versions",
            )
        finally:
            sut.shutdown()
            thread.join()
    assert not report["checks_passed"]
    assert report["receipts"]["matched"] == 14
    assert report["checks"]["receipts_complete"]
    assert report["checks"]["transport_complete"]
    assert not report["checks"]["all_repeats_correct"]
    assert report["summary"]["outcome_changes"] == 7
    assert report["summary"]["answer_changes"] == 7
    assert report["summary"]["vs_rule"]["losses"] == 7
    assert trial.verify(out) == report


def test_offline_plan_pin_rejects_scope_drift_before_http(tmp_path, capsys):
    with patch.object(runtime, "invoke", side_effect=AssertionError):
        assert trial.main(["plan", "--families", "dinner", "--repeats", "2"]) == 0
        planned = json.loads(capsys.readouterr().out)
        assert planned["plan"]["http_attempts"] == 14
        with pytest.raises(ValueError, match="predeclared"):
            trial.collect(
                tmp_path / "bad",
                families=["dinner"],
                repeats=3,
                plan_sha256=planned["plan_sha256"],
            )
    report = trial.collect(
        tmp_path / "good",
        families=["dinner"],
        repeats=2,
        plan_sha256=planned["plan_sha256"],
    )
    assert planned["plan"] == report["plan"]
