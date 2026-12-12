"""Independent development vectors and deliberately defective scorers."""

from copy import deepcopy

import pytest

from checks.oracle_audit import audit
from dbe.grading import grade


def test_all_annotated_deliveries_in_isolated_interpreter():
    result = audit()
    assert result["passed"], result["findings"]
    c = result["counts"]
    assert c["families"] == 10
    assert c["ticks"] == c["references_correct"] == c["targets_correct"]
    assert c["positives"] == c["detection_tp"]
    assert c["detection_fp"] == c["detection_fn"] == 0
    assert c["accepted_controls"] and c["rejected_controls"]


def test_audit_counts_exceptions_as_errors():
    def unavailable(_ref, _submission):
        raise RuntimeError("scorer failed")

    result = audit(unavailable)
    assert result["counts"]["errors"] > 0
    assert not result["passed"]


def panel():
    """The three-field witness and individual faults are written without oracle() or witness()."""
    ref = {
        "fields": {
            "meeting": {"status": "known", "value": "14:00", "proofs": [["a"]]},
            "place": {"status": "known", "value": "East", "proofs": [["b"], ["c"]]},
            "leave": {"status": "known", "value": "13:30", "proofs": [["a", "d"]]},
        }
    }
    correct = {
        "fields": {
            "meeting": {"status": "known", "value": "14:00", "evidence": ["a"]},
            "place": {"status": "known", "value": "East", "evidence": ["b"]},
            "leave": {"status": "known", "value": "13:30", "evidence": ["a", "d"]},
        }
    }
    cases = [("canonical", correct, True), ("empty", {}, False)]
    for name, row, patch, expected in [
        ("alternate", "place", {"evidence": ["c"]}, True),
        ("order", "leave", {"evidence": ["d", "a"]}, True),
        ("negated", "place", {"value": "not East"}, False),
        ("outdated", "place", {"value": "West", "evidence": ["old"]}, False),
        ("unsupported", "leave", {"evidence": ["a"]}, False),
        ("overinclusive", "leave", {"evidence": ["a", "d", "b"]}, False),
        ("duplicate", "meeting", {"evidence": ["a", "a"]}, False),
        ("bad_status", "meeting", {"status": "unknown"}, False),
    ]:
        altered = deepcopy(correct)
        altered["fields"][row].update(patch)
        cases.append((name, altered, expected))
    swapped = deepcopy(correct)
    swapped["fields"]["meeting"]["evidence"] = ["b"]
    swapped["fields"]["place"]["evidence"] = ["a"]
    cases.append(("swapped", swapped, False))
    return ref, cases


def _mutant(mode, ref, output):
    if mode == "always_accept":
        return True
    if mode == "always_reject":
        return False
    if mode == "stale":
        ref["fields"]["place"].update(value="West", proofs=[["old"]])
    if mode == "exception_pass":
        try:
            _ = output["fields"]["meeting"]
        except KeyError:
            return True
    if "fields" not in output:
        return False
    if mode == "rigid_first":
        return grade(ref, output)["passed"] and all(
            output["fields"][k]["evidence"] == v["proofs"][0]
            for k, v in ref["fields"].items()
        )
    if mode == "substring":
        return all(
            v["value"] in output["fields"][k]["value"] for k, v in ref["fields"].items()
        )
    if mode == "flattened_proof":
        provided = {e for field in output["fields"].values() for e in field["evidence"]}
        return all(
            v["value"] == output["fields"][k]["value"]
            and any(set(group) <= provided for group in v["proofs"])
            for k, v in ref["fields"].items()
        )
    if mode == "missing_status":
        for field in output["fields"].values():
            field["status"] = "known"
    return grade(ref, output)["passed"]


@pytest.mark.parametrize(
    "scorer",
    [
        "always_accept",
        "always_reject",
        "rigid_first",
        "substring",
        "flattened_proof",
        "stale",
        "exception_pass",
        "missing_status",
    ],
)
def test_probe_panel_rejects_mutated_scorer(scorer):
    ref, cases = panel()
    original = deepcopy((ref, cases))
    for _, output, expected in cases:
        assert grade(ref, output)["passed"] is expected
    errors = [
        name
        for name, output, expected in reversed(cases)
        if _mutant(scorer, deepcopy(ref), deepcopy(output)) is not expected
    ]
    assert errors
    assert (ref, cases) == original
