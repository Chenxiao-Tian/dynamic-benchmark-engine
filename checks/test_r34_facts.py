"""Independent fact and permission invariants for the R3.4 scoped reviewer."""

from itertools import permutations

import pytest

from dbe.models import Observation
from dbe.r34_facts import snapshot

AUDIENCE = "client/atelier/repair"


def tick(hour):
    return f"2026-03-19T{hour:02d}:00:00+08:00"


def row(key, hour, value, **overrides):
    data = dict(
        id=f"notice-{key}",
        event_id=f"event-{key}",
        occurred_at=tick(hour),
        available_at=tick(hour),
        observed_at=tick(hour),
        valid_from=tick(hour),
        access=[AUDIENCE],
        actor="owner",
        source="desk",
        entity="job",
        revision=0,
        kind="fact",
        text=f"确认 color={value}",
    )
    data.update(overrides)
    return Observation.model_validate(data).model_dump()


def permission(key, hour, entity, grant, **overrides):
    op = "恢复授权" if grant else "撤销授权"
    return row(
        key, hour, "", entity=entity, text=f"{op} color", kind="permission", **overrides
    )


def view(*rows, hour=12, profile="person"):
    return snapshot(list(rows), tick(hour), "job", profile, AUDIENCE, ["color"])[
        "color"
    ]


def test_truth_is_scoped_and_provenance_preserved():
    base = row(1, 7, "red", entity="person")
    noise = [
        row(2, 8, "amber", entity="other-job"),
        row(3, 9, "white", access=["client/atelier/refund"]),
        row(4, 10, "black", entity="other-person"),
        permission(5, 11, "unlinked", False),
    ]
    assert view(base, *noise) == {
        "event_id": "event-1",
        "id": "notice-1",
        "state": "known",
        "entity": "person",
        "source": "desk",
        "value": "red",
        "occurred_at": tick(7),
        "available_at": tick(7),
    }
    assert view(base, *noise, profile=None)["state"] == "missing"


def test_late_delivery_correction_and_expiry_do_not_restore_superseded_facts():
    old = row(1, 6, "red", available_at=tick(11))
    fix = row(
        2,
        7,
        "",
        revision=1,
        text="更正 color=blue",
        available_at=tick(9),
        valid_from=tick(10),
        valid_to=tick(12),
    )
    prior = row(3, 8, "green", entity="person")
    for order in permutations([old, fix, prior]):
        assert view(*order, hour=9)["value"] == "green"
        assert view(*order, hour=10)["value"] == "blue"
        assert view(*order, hour=11)["value"] == "blue"
        after = view(*order, hour=12)
        assert after["state"] == "expired"
        assert all(value is None for key, value in after.items() if key != "state")


def test_booking_conflict_shadows_profile_and_higher_authority_breaks_tie():
    prior = row(1, 9, "black", entity="person")
    a = row(2, 7, "pink", source="shop", revision=3)
    b = row(3, 7, "green", source="kiosk")
    assert view(a, b, prior)["state"] == "conflict"
    assert view(a, b, prior)["value"] is None
    assert view(a, dict(b, actor="service"), prior)["value"] == "pink"
    assert view(a, dict(b, text="确认 color=pink"), prior)["value"] == "pink"


def test_higher_revision_beats_later_event_within_one_source_only():
    early = row(1, 5, "plum", revision=2)
    later = row(2, 6, "hazel", revision=1)
    assert view(early, later)["value"] == "plum"
    assert view(early, dict(later, source="kiosk"))["value"] == "hazel"


@pytest.mark.parametrize("origin", ["job", "person"])
@pytest.mark.parametrize("ban", ["job", "person"])
def test_revocation_dominates_both_entities_until_same_entity_restores(origin, ban):
    base = row(1, 6, "red", entity=origin)
    denied = permission(2, 7, ban, False, available_at=tick(9))
    unrelated = permission(3, 9, "job" if ban == "person" else "person", True)
    restored = permission(4, 10, ban, True, revision=1, valid_to=tick(12))
    assert view(base, denied, hour=8)["value"] == "red"
    hidden = view(base, denied, unrelated, hour=9)
    assert hidden["state"] == "revoked"
    assert all(value is None for key, value in hidden.items() if key != "state")
    assert view(base, denied, unrelated, restored, hour=10)["value"] == "red"
    assert view(base, denied, unrelated, restored, hour=12)["state"] == "revoked"


def test_concurrent_revoke_wins_and_cannot_be_forged_by_service():
    base = row(1, 7, "red")
    revoke = permission(2, 9, "person", False)
    allow = permission(3, 9, "person", True, source="portal")
    assert view(base, revoke, allow)["state"] == "revoked"
    with pytest.raises(ValueError):
        view(base, revoke, dict(allow, actor="service"))
    with pytest.raises(ValueError):
        view(base, dict(revoke, kind="fact"))


def test_proof_redelivery_cannot_change_payload_or_timestamp_of_first_delivery():
    base = row(1, 6, "teal")
    retry = dict(base, id="retry", available_at=tick(9))
    assert view(retry, base) == view(base)
    mutated = dict(retry, text="确认 color=ochre")
    assert view(base, mutated, hour=7) == view(base)
    with pytest.raises(ValueError):
        view(base, mutated)
    with pytest.raises(ValueError):
        view(base, base)


def test_fields_remain_literal_and_input_is_unchanged():
    rows = [
        row(i, 6, "", text=f"确认 {field}=1")
        for i, field in enumerate(["amount_1", "amount_2", "departure"])
    ]
    source = [dict(r) for r in rows]
    result = snapshot(rows, tick(9), "job", None, AUDIENCE, ["total", "departure"])
    assert result["total"]["state"] == "missing"
    assert result["departure"]["value"] == "1"
    assert rows == source
    assert list(result) == ["total", "departure"]


@pytest.mark.parametrize("audience", ["*", "a/b/*", "a//b", "a", "a/b/c/d"])
def test_explicit_audience_only(audience):
    with pytest.raises(ValueError):
        snapshot([], tick(9), "job", None, audience, ["color"])


def test_explicit_profile_link_and_no_wildcard():
    with pytest.raises(ValueError):
        view(row(1, 7, "green", access=["*"]))
    with pytest.raises(ValueError):
        view(profile="job")
