"""Synthetic panel exercises. No test participant is a human reviewer."""

import json
from hashlib import sha256
from pathlib import Path
from typing import Any

import pytest

from dbe import oracle, review
from dbe.grading import witness
from dbe.scenarios import dinner, recipes

Row = dict[str, Any]


def read(path: Path) -> Row:
    return json.loads(path.read_bytes())


def write(path: Path, obj: Any) -> Path:
    path.write_text(json.dumps(obj, ensure_ascii=False), encoding="utf-8")
    return path


def submit(path: Path, alias: str) -> Path:
    """Exercise workflow with automated labels explicitly derived from the reference."""
    streams = {s["entity"]: s for s in recipes()}
    data = read(path)
    data["reviewer"] = {
        "alias": alias,
        "kind": "automated",
        "independent": False,
        "prior_exposure": True,
        "seconds": 25,
    }
    for row in data["items"].values():
        packet = row["packet"]
        at = packet["knowledge_as_of"]
        ref = oracle.reference(streams[packet["entity"]], at, at)
        for name, answer in row["answers"].items():
            answer.update(witness(ref)["fields"][name], note="synthetic exercise")
    return write(path.with_name(f"{alias}.json"), data)


@pytest.fixture
def batch(tmp_path: Path):
    directory = tmp_path / "prepare"
    registration = review.prepare(directory)
    plan = directory / "plan.private.json"
    assert sha256(plan.read_bytes()).hexdigest() == registration["plan_sha256"]
    a = submit(directory / "A.json", "r1")
    b = submit(directory / "B.json", "r2")
    return plan, registration["plan_sha256"], a, b


def test_masking_and_population(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    def forbidden(*args):
        raise AssertionError("reference used during assignment")

    monkeypatch.setattr(oracle, "reference", forbidden)
    monkeypatch.setattr(oracle, "targets", forbidden)
    review.prepare(tmp_path / "new")
    first, second = [read(tmp_path / "new" / f"{name}.json") for name in "AB"]
    assert first["assignment"] != second["assignment"]
    assert not set(first["items"]) & set(second["items"])
    assert len(first["items"]) == len(second["items"]) == 91
    assert "其他用途" not in json.dumps(first, ensure_ascii=False)
    assert "user/team/finance" not in json.dumps(first, ensure_ascii=False)
    for row in first["items"].values():
        assert set(row) == {"packet", "answers"}
        q = row["packet"]
        assert all(a["status"] is None for a in row["answers"].values())
        assert all(o["available_at"] <= q["knowledge_as_of"] for o in q["observations"])
        if q["entity"] == "authorization":
            assert "09:32:" not in q["knowledge_as_of"]
            if "09:12:" in q["knowledge_as_of"]:
                assert "S-901" not in str(q)
    with pytest.raises(FileExistsError):
        review.prepare(tmp_path / "new")


def test_full_batch_and_replay(tmp_path: Path, batch):
    plan, anchor, a, b = batch
    second = read(b)
    for item in second["items"].values():
        for cell in item["answers"].values():
            cell["evidence"].reverse()
    pair = review.compare(plan, anchor, a, write(b, second), tmp_path / "pair")
    assert pair["disputes"] == 0
    assert not (tmp_path / "pair/C.json").exists()
    pair_file = tmp_path / "pair/pair.private.json"
    args = (plan, anchor, pair_file, pair["pair_sha256"])
    for name in ["report", "repeat"]:
        review.finalize(*args, tmp_path / name)
    result = read(tmp_path / "report/report.private.json")
    assert result == read(tmp_path / "repeat/report.private.json")
    assert result["agreement"]["status_kappa"] == 1.0
    assert result["agreement"]["exact"] == result["fields"] == 138
    assert result["reference"]["matches"] == 138
    assert len(result["families"]) == 10
    assert result["reviewer_seconds_declared"] == 50
    assert result["scope"] == "public_synthetic_development"
    assert result["verified_human_reviews"] == 0
    assert not result["production_approved"]
    pair_file.write_bytes(pair_file.read_bytes() + b" ")
    with pytest.raises(ValueError, match="anchor"):
        review.finalize(*args, tmp_path / "bad")


def location(form: Row) -> Row:
    return next(
        item["answers"]["location"]
        for item in form["items"].values()
        if item["packet"]["entity"] == "dinner"
        and "09:22:" in item["packet"]["knowledge_as_of"]
    )


@pytest.mark.parametrize("decision", ["correct", "unresolved", "contrary"])
def test_blind_arbitration(tmp_path: Path, batch, decision: str):
    plan, anchor, a, b = batch
    edited = read(b)
    location(edited).update(value="arbitrary answer", note="sensitive note")
    pair = review.compare(plan, anchor, a, write(b, edited), tmp_path / "pair")
    assert pair["disputes"] == 1
    packet = tmp_path / "pair/C.json"
    assert "arbitrary answer" not in packet.read_text()
    assert "sensitive note" not in packet.read_text()
    assert len(read(packet)["items"]) == 1
    only = next(iter(read(packet)["items"].values()))
    assert set(only["answers"]) == {"location"}
    args = (plan, anchor, tmp_path / "pair/pair.private.json", pair["pair_sha256"])
    with pytest.raises(ValueError, match="arbiter"):
        review.finalize(*args, tmp_path / "final")
    c = submit(packet, "r3")
    verdict = read(c)
    verdict["reviewer"]["alias"] = "R1"
    with pytest.raises(ValueError, match="distinct"):
        review.finalize(*args, tmp_path / "final", write(c, verdict))
    verdict["reviewer"]["alias"] = "r3"
    if decision == "unresolved":
        location(verdict).update(status="unresolved", value=None, evidence=[])
    elif decision == "contrary":
        location(verdict).update(value="other")
    review.finalize(*args, tmp_path / "final", write(c, verdict))
    result = read(tmp_path / "final/report.private.json")
    assert result["agreement"]["exact"] == 137
    assert result["reference"]["matches"] == 137 + int(decision == "correct")
    assert result["reference"]["unresolved"] == int(decision == "unresolved")
    assert result["reference"]["mismatches"] == int(decision == "contrary")
    assert result["reference"]["match_rate"] == (137 + int(decision == "correct")) / 138
    assert result["reviewer_seconds_declared"] == 75


@pytest.mark.parametrize(
    "fault", ["duplicate", "scope", "omission", "tamper", "proof", "identity", "empty"]
)
def test_reject_invalid_forms(tmp_path: Path, batch, fault: str):
    plan, anchor, a, b = batch
    form = read(b)
    if fault == "duplicate":
        b.write_bytes(b'{"items":{},' + b.read_bytes()[1:])
    else:
        if fault == "scope":
            form["assignment"] = read(a)["assignment"]
        if fault == "omission":
            form["items"].popitem()
        if fault == "tamper":
            next(iter(form["items"].values()))["packet"]["entity"] = "someone"
        if fault == "proof":
            location(form).update(evidence=["hidden-id"])
        if fault == "identity":
            form["reviewer"]["alias"] = "r1"
        if fault == "empty":
            location(form).update(status=None)
        write(b, form)
    with pytest.raises(ValueError):
        review.compare(plan, anchor, a, b, tmp_path / "pair")
    assert not (tmp_path / "pair").exists()


def test_preregistration_and_plan_integrity(tmp_path: Path):
    corpus = write(tmp_path / "external.json", [dinner()])
    study = {
        "study_id": "pilot",
        "selection": "all",
        "decision_rule": "investigate all discrepancies",
        "scenarios_sha256": sha256(corpus.read_bytes()).hexdigest(),
    }
    reg = write(tmp_path / "study.json", study)
    result = review.prepare(tmp_path / "first", corpus, reg)
    assert result["scope"] == "submitted_synthetic_unverified"
    plan = tmp_path / "first/plan.private.json"
    assert read(plan)["development_family_overlap"] == ["dinner"]
    with pytest.raises(ValueError, match="anchor"):
        review.compare(plan, "0" * 64, corpus, corpus, tmp_path / "pair")
    corpus.write_bytes(corpus.read_bytes() + b" ")
    with pytest.raises(ValueError, match="registration"):
        review.prepare(tmp_path / "other", corpus, reg)


def test_two_abstentions_still_need_arbitration(tmp_path: Path, batch):
    plan, anchor, first, second = batch
    for answer in [first, second]:
        doc = read(answer)
        location(doc).update(
            status="unresolved", value=None, evidence=[], note="ambiguous"
        )
        write(answer, doc)
    pair = review.compare(plan, anchor, first, second, tmp_path / "second")
    assert pair["disputes"] == 1
    third = submit(tmp_path / "second/C.json", "r3")
    doc = read(third)
    location(doc).update(note=" ")
    with pytest.raises(ValueError, match="rationale"):
        review.finalize(
            plan,
            anchor,
            tmp_path / "second/pair.private.json",
            pair["pair_sha256"],
            tmp_path / "out",
            write(third, doc),
        )


def test_degenerate_kappa_and_alternative_proofs(tmp_path: Path):
    """Two correct but different proof choices still need an independent decision."""
    s = dinner()
    s["fixed"] = [s["fixed"][0]]
    claim = s["observations"][0]
    s["observations"] = [
        claim,
        dict(claim, id="other", source="duplicate_calendar", event_id="eNew"),
    ]
    source = write(tmp_path / "sample.json", [s])
    reg = write(
        tmp_path / "registration.json",
        {
            "study_id": "proofs",
            "selection": "all",
            "decision_rule": "resolve all differences",
            "scenarios_sha256": sha256(source.read_bytes()).hexdigest(),
        },
    )
    root = tmp_path / "panel"
    anchor = review.prepare(root, source, reg)["plan_sha256"]
    first, second = [submit(root / f"{role}.json", role.lower()) for role in "AB"]
    changed = read(second)
    next(iter(changed["items"].values()))["answers"]["time"]["evidence"] = ["eNew"]
    pair = review.compare(
        root / "plan.private.json",
        anchor,
        first,
        write(second, changed),
        tmp_path / "pair",
    )
    assert pair["disputes"] == 1
    third = submit(tmp_path / "pair/C.json", "judge")
    decision = read(third)
    next(iter(decision["items"].values()))["answers"]["time"]["evidence"] = ["eNew"]
    result = review.finalize(
        root / "plan.private.json",
        anchor,
        tmp_path / "pair/pair.private.json",
        pair["pair_sha256"],
        tmp_path / "out",
        write(third, decision),
    )
    assert result["agreement"]["status_kappa"] is None
    assert result["reference"]["matches"] == 2
