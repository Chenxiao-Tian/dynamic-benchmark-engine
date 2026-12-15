"""Real ASGI, storage, local process and re-check path with synthetic actors only."""

import json

from probes.r32_approved_path import witness


def test_approved_single_paper_and_late_invalidation() -> None:
    report = witness()
    assert report["provider"] == "local_child" and report["approvals"] == 2
    assert (
        report["external_calls"]
        == report["outbox_rows"]
        == report["receiver_rows"]
        == 0
    )
    assert not report["production_approved"]
    paths = report["paths"]
    assert (
        paths["confirmed"]["status"] == "shadow"
        and paths["confirmed"]["preview_size"] == 2
    )
    assert paths["withdrawn"]["confirmation_reads"] == 2
    assert paths["withdrawn"]["reason"] == "authority_changed"
    assert paths["superseded"]["approval_http"] == [200, 409]
    for key, case in paths.items():
        assert not case["dispatch_allowed"] and case["candidate_count"] > 0
        if key != "confirmed":
            assert case["status"] == "blocked" and case["preview_size"] == 0
    for private in (
        "actor",
        "policy_digest",
        "snapshot_id",
        "minutes",
        "north",
        "place",
        "reference",
        "evidence",
    ):
        assert private not in json.dumps(report)
