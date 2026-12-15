"""Exercise the full, local, strictly confirmed host path once."""

import json

from probes.r33_approved import witness


def test_host_with_child_and_append_only_controls() -> None:
    data = witness()
    assert data["approvals"] == 2 and data["trial_pairs"] == [12, 12]
    assert not data["production_approved"]
    assert data["external_calls"] == data["outbox_rows"] == data["receiver_rows"] == 0
    paths = data["paths"]
    assert all(
        not r["dispatch_allowed"] and r["candidate_count"] > 0 for r in paths.values()
    )
    valid = paths["confirmed"]
    assert valid["approval_http"] == [200, 200, 200] and valid["status"] == "shadow"
    assert valid["preview_size"] == 2 and valid["history_watermarks"] == [1, 1, 2]
    changed = paths["withdraw_restore"]
    assert (
        changed["approval_http"] == [200, 200, 200] and changed["user_snapshots_equal"]
    )
    assert (
        changed["history_watermarks"] == [1, 1, 3]
        and changed["reason"] == "history_changed"
    )
    retired = paths["superseded"]
    assert retired["approval_http"] == [200, 200, 409]
    assert retired["confirmation_reads"] == 2
    assert all(
        r["status"] == "blocked" and r["preview_size"] == 0 for r in (changed, retired)
    )
    payload = json.dumps(data, ensure_ascii=False)
    for forbidden in (
        "demo01",
        "north-author",
        "second-reviewer",
        "弹力带",
        "policy_digest",
        "snapshot_id",
        "本人确认",
    ):
        assert forbidden not in payload
