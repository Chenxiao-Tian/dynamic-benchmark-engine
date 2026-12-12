from __future__ import annotations

import json
from copy import deepcopy
from pathlib import Path

import pytest

from dbe.engine import build, revise, run, sign
from dbe.evidence import collect, corroborate, verify_archive
from dbe.experiments import compare
from dbe.oracle import packet
from dbe.scenarios import dinner, generate
from dbe.tracks import Check, evaluate

KEY = b"fixture" * 6


def test_http_archive(tmp_path: Path, monkeypatch):
    out = tmp_path / "demo"
    control = collect(out)
    assert control["service_receipts"] == 25 and control["passed"]
    import subprocess
    import sys

    subprocess.run(
        [
            sys.executable,
            "probes/check_e01.py",
            str(out / "trace.json"),
            str(out / "receipts.json"),
        ],
        check=True,
    )
    monkeypatch.setattr(
        "dbe.runtime.invoke", lambda *a, **kw: pytest.fail("unexpected SUT call")
    )
    assert verify_archive(out)["regraded"] == 25

    def read(name):
        return json.loads((out / (name + ".json")).read_text())

    broken = read("service")
    broken[0]["request_digest"] = "0" * 64
    with pytest.raises(ValueError):
        corroborate(read("trace"), broken)
    (out / "runs.json").write_text("[]")
    with pytest.raises(ValueError):
        verify_archive(out)


def test_independent_process_blocks_same_process_bad_truth(monkeypatch):
    from dbe import oracle

    source = oracle.targets
    monkeypatch.setattr(oracle, "targets", lambda s: source(s)[1:])
    with pytest.raises(ValueError, match="target ledger drift"):
        sign(build(dinner()), KEY)


def test_probes_not_counted_twice():
    b = build(dinner(), channels=["negative", "counterfactual", "metamorphic"])
    r = run(sign(b, KEY), "rule", KEY)
    loc = {x["channel"]: x["answer"]["fields"]["location"]["value"] for x in r["rows"]}
    assert loc["counterfactual"] == "B" and loc["metamorphic"] == "C"
    assert r["metrics"]["strict"] == 1 and r["quality"]["stages"]["scored"] == 1
    assert any(t["channel"] == "negative" for t in b["tasks"])


def test_bitemporal_scheduled_and_targeted_replay():
    s = generate("freshness")
    k = s["fixed"][1]
    valid = k.replace("09:10", "09:17")
    original = build(s, "fixed")
    forward = build(s, "fixed", valid_times={k: valid})
    a, b = original["tasks"][1], forward["tasks"][1]
    assert a["id"] != b["id"] and a["reference"]["fields"]["quote"]["value"] == "100"
    assert b["reference"]["fields"]["quote"]["value"] == "120"
    assert packet(s, a)["observations"] == packet(s, b)["observations"]
    report = run(sign(forward, KEY), "rule", KEY, only=b["id"])
    assert report["metrics"]["total"] == report["metrics"]["passed"] == 1


def test_versions_and_invalidation():
    a = generate("authorization")
    b = build(a)
    other = deepcopy(a)
    other["purpose"] = "other"
    x = revise(b, other)
    assert len(x["invalidations"]) == len(b["tasks"])
    assert x["rebuild_equal"] and x["tasks"] == build(other)["tasks"]
    assert set(t["id"] for t in x["tasks"]).isdisjoint(t["id"] for t in b["tasks"])


def test_mutations_must_have_paired_witness():
    test = compare(dinner())
    for arm in test["strategies"]:
        assert arm["tasks"] <= 6 and arm["errors"] == 0
        assert set(arm["witnesses"]) == set(arm["defects"])
        for witness in arm["witnesses"].values():
            assert witness["correct"] != witness["faulty"] and witness["reasons"]


def test_downstream_separation():
    rows = [
        Check(
            track=label,
            item="x",
            expected=["ok"],
            actual=status,
            evidence=["e7"],
            evaluator="reviewer",
        )
        for label, status in [
            ("execution", "ok"),
            ("response", "wrong"),
            ("outcome", None),
        ]
    ]
    data = evaluate(rows)
    assert [data[r.track]["x"]["status"] for r in rows] == ["pass", "fail", "pending"]
    with pytest.raises(ValueError):
        evaluate(rows + rows)


@pytest.mark.parametrize("site", ["C 餐厅", "西湖 3 号店", "Rose-Garden"])
def test_unseen_native_message_is_not_prelabelled(site):
    s = dinner()
    other = s["observations"][3]
    other.update(text=f"地点更正为 {site}，时间不变。", id="o987", event_id="p64")
    approved = sign(build(s), KEY)
    answer = run(approved, "subprocess", KEY)
    assert answer["metrics"]["strict"] == 1
    assert answer["rows"][3]["answer"]["fields"]["location"]["evidence"] == ["p64"]
    assert answer["rows"][3]["answer"]["fields"]["time"]["evidence"] == ["e2"]
    other.update(text=f"建议地点改为 {site}，时间不变。")
    assert len(sign(build(s), KEY)["bundle"]["tasks"]) == 6
