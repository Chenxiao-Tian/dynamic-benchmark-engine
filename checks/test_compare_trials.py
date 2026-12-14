"""Compare separately sealed local HTTP runs, including known failures."""

import json
import threading
from http.server import ThreadingHTTPServer
from unittest.mock import patch

import pytest

from dbe import runtime
from examples.sut import server
from probes import compare_trials as comparison
from probes import field_trial


@pytest.fixture
def collect(tmp_path, monkeypatch):
    original = server.answer
    with ThreadingHTTPServer(("127.0.0.1", 0), server.Handler) as sut:
        monkeypatch.setenv("DBE_SUT_URL", f"http://127.0.0.1:{sut.server_port}/context")
        thread = threading.Thread(target=sut.serve_forever, daemon=True)
        thread.start()

        def capture(name, failures=(), *, receipts=True, **opts):
            calls = 0

            def answer(packet):
                nonlocal calls
                index = calls
                calls += 1
                result = original(packet)
                if index in failures:
                    for field in result["fields"].values():
                        field.update(status="known", value="NEVER_OUTPUT_THIS")
                return result

            monkeypatch.setattr(server, "answer", answer)
            log = tmp_path / f"{name}.jsonl"
            if receipts:
                monkeypatch.setenv("DBE_RECEIPTS", str(log))
            else:
                monkeypatch.delenv("DBE_RECEIPTS", raising=False)
            out = tmp_path / name
            args = {"families": ["authorization"], "repeats": 2} | opts
            field_trial.collect(out, system_id=name, receipts=log, **args)
            return out, field_trial.file_hash(out / "comparison.json")

        try:
            yield capture
        finally:
            sut.shutdown()
            thread.join()


def cli(base, candidate, capsys):
    args = [
        "--base",
        str(base[0]),
        "--base-sha256",
        base[1],
        "--candidate",
        str(candidate[0]),
        "--candidate-sha256",
        candidate[1],
    ]
    with patch.object(runtime, "invoke", side_effect=AssertionError):
        status = comparison.main(args)
    text = capsys.readouterr().out
    assert "NEVER_OUTPUT_THIS" not in text
    return status, json.loads(text)


def test_equal_totals_cannot_cancel_a_regression(collect, capsys):
    old = collect("old", {0, 1, 2, 12, 13})
    new = collect("new", {1, 2, 3, 12, 13})
    status, report = cli(old, new, capsys)
    assert status == 1 and report["comparable"]
    assert report["base"]["passed"] == report["candidate"]["passed"] == 17
    assert report["candidate"]["authorization_violations"] == 1
    assert report["regressed"] == report["improved"] == 1
    assert report["both_failed"] == 4
    assert len(report["details"]) == 4
    assert any(
        i["candidate"]["outcome_changes"] and i["regressed"] == [1]
        for i in report["details"]
    )
    status, fixed = cli(old, collect("fixed"), capsys)
    assert status == 0 and fixed["improved"] == 5 and fixed["regressed"] == 0


@pytest.mark.parametrize(
    "opts", [{"seed": 1}, {"repeats": 3}, {"max_calls": 99}, {"receipts": False}]
)
def test_unmatched_trials_cannot_be_ranked(collect, capsys, opts):
    status, report = cli(collect("base"), collect("other", **opts), capsys)
    assert status == 2 and not report["comparable"] and "improved" not in report


def test_reject_reused_or_unpinned_evidence(collect, capsys):
    old = collect("base")
    assert cli(old, old, capsys)[0] == 2
    assert cli(old, (old[0], "wrong"), capsys)[0] == 2
