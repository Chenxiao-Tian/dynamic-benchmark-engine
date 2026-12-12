"""Black-box mutation tests for the normalized E01 evidence contract."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from probes import check_e01 as checker

DATA = Path("evidence/e01")


@pytest.fixture
def sample():
    return checker.load(DATA / "trace.json"), checker.load(DATA / "receipts.json")


def test_accepted_trace_and_pre_archive_use(sample, capsys):
    doc, receipts = sample
    assert checker.main([str(DATA / "trace.json"), str(DATA / "receipts.json")]) == 0
    assert json.loads(capsys.readouterr().out)["linked"] == 25
    del doc["illustrative_only"]
    assert checker.check(doc, receipts[::-1]) == 25


@pytest.mark.parametrize(
    "stage",
    ["generated", "validated", "published", "dispatched", "submitted", "scored"],
)
@pytest.mark.parametrize("edit", ["omit", "replace", "duplicate"])
def test_broken_stages(sample, stage, edit):
    doc, receipts = sample
    arm = doc["arms"]["A"]
    edges = arm["target_stages"]
    if edit == "omit":
        del edges[stage]
    elif edit == "replace":
        edges[stage] = [arm["fixed_ids"]["09:25"]]
    else:
        edges[stage] *= 2
    with pytest.raises(ValueError):
        checker.check(doc, receipts)


@pytest.mark.parametrize(
    "field", ["run", "invocation", "item", "request_digest", "submission_digest"]
)
def test_bad_receipt(sample, field):
    doc, receipts = sample
    receipts[0][field] = "0" * 64
    with pytest.raises(ValueError):
        checker.check(doc, receipts)


@pytest.mark.parametrize("edit", ["remove", "repeat", "extra"])
def test_call_conservation(sample, edit):
    doc, receipts = sample
    if edit == "remove":
        receipts.pop()
    elif edit == "repeat":
        receipts[0] = receipts[1]
    else:
        receipts.append({**receipts[0], "invocation": "unrelated"})
    with pytest.raises(ValueError):
        checker.check(doc, receipts)


@pytest.mark.parametrize(
    "edit",
    [
        "fixed_drift",
        "bad_release",
        "alias",
        "disconnected",
        "missing_call",
        "sample",
        "early_divergence",
        "forged_answer",
        "copied_input",
        "wrong_slot",
        "wrong_evidence",
        "loss",
        "fake_success",
        "wrong_answer",
        "denominator_type",
        "bad_digest",
        "duplicate_receipt_id",
    ],
)
def test_experiment_integrity(sample, edit):
    doc, receipts = sample
    a, b, c, d = (doc["arms"][k] for k in "ABCD")
    v = a["verdicts"][0]
    receipt = next(r for r in receipts if r["invocation"] == v["invocation"])
    if edit == "fixed_drift":
        d["fixed_refs"]["09:25"] = b["fixed_refs"]["09:25"]
    elif edit == "bad_release":
        v["release_digest"] = d["release_digest"]
    elif edit == "alias":
        b["run"] = a["run"]
    elif edit == "disconnected":
        d["eligible"] = 0
    elif edit == "missing_call":
        d["verdicts"].pop()
    elif edit == "sample":
        doc["illustrative_only"] = True
    elif edit == "early_divergence":
        v["request_digest"] = receipt["request_digest"] = "a" * 64
    elif edit == "forged_answer":
        v["submission_digest"] = receipt["submission_digest"] = "b" * 64
    elif edit == "copied_input":
        c["stream_digest"] = b["stream_digest"]
    elif edit == "wrong_slot":
        v["slot"] = "09:23"
    elif edit == "wrong_evidence":
        next(x for x in a["verdicts"] if x["slot"] == "09:23")["reference"][1] = "e3"
    elif edit == "loss":
        d["loss"] = None
    elif edit == "fake_success":
        v["pass"] = 1
    elif edit == "wrong_answer":
        v["answer"][2] = "B"
    elif edit == "denominator_type":
        d["eligible"] = True
    elif edit == "bad_digest":
        v["request_digest"] = "z" * 64
    elif edit == "duplicate_receipt_id":
        a["verdicts"][1]["invocation"] = v["invocation"]
    with pytest.raises(ValueError):
        checker.check(doc, receipts)


@pytest.mark.parametrize(
    "text", ['{"n":1,"n":2}', '{"n":NaN}', '{"n":1e9999}', '{"n":Infinity}']
)
def test_unambiguous_json(text, monkeypatch):
    monkeypatch.setattr(Path, "read_text", lambda *_args, **_kwargs: text)
    with pytest.raises(ValueError):
        checker.load("invalid.json")
    assert checker.main(["invalid.json", "invalid.json"]) != 0
