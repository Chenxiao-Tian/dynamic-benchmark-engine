"""Public development fixtures. Oracle comparison never changes detection."""

from __future__ import annotations

import ast
from collections import Counter
from copy import deepcopy
from pathlib import Path

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from dbe.detect import detect
from dbe.scenarios import (
    FAMILIES,
    _order,
    compile_scenario,
    components,
    compose,
    dinner,
    generate,
    recipes,
)


def test_detector_has_no_private_dependencies():
    tree = ast.parse(Path("dbe/detect.py").read_text())
    for node in ast.walk(tree):
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            assert not any(
                x in ast.unparse(node)
                for x in (
                    "oracle",
                    "engine",
                    "grading",
                    "scenarios",
                    "runtime",
                    "examples",
                )
            )


@pytest.mark.parametrize(("arm", "changes"), [("A", 3), ("B", 2), ("C", 2), ("D", 3)])
def test_dinner_ingress(arm, changes):
    original = dinner(arm)
    stream = detect(compile_scenario(original))
    assert len(stream) == len(original["observations"])
    assert sum(c["positive"] for c in stream) == changes
    assert [r["kind"] for r in stream[-3:]] == ["stale", "irrelevant", "duplicate"]
    assert stream[1]["kind"] == "suggestion"
    if arm in "AD":
        assert stream[3]["fields"] == ["location"]
        assert (
            stream[3]["before"]["time"]
            == stream[3]["after"]["time"]
            == "2026-12-12T18:00:00+08:00"
        )
        assert stream[3]["evidence"] == ["e3"]
    elif arm == "C":
        assert stream[3]["kind"] == "duplicate"
    assert dinner("A") == dinner("D")


def test_short_lived_state_and_future_blindness():
    ordinary, brief = detect(dinner()), detect(dinner(transient=True))
    assert ordinary[:4] == brief[:4]
    assert [r["after"]["location"] for r in brief] == list(
        "AAB CBBB B".replace(" ", "")
    )
    assert brief[4]["evidence"] == ["e4"]


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        ("已确认地点为餐厅D。", "update"),
        ("建议改为地点X", "suggestion"),
        ("“已确认地点为餐厅D”", "unrecognized"),
        ("未确认地点为餐厅D", "unrecognized"),
        ("确认 location=A;location=C", "unrecognized"),
        ('{"op":"确认","values":{"location":"A","location":"X"}}', "unrecognized"),
        ('{"op":"确认","values":{"location":"Z"}}', "update"),
    ],
)
def test_raw_native_input(source, expected):
    s = dinner()
    s["observations"][3].update(id="unseen", event_id="unseenProof", text=source)
    row = detect(s)[3]
    assert row["kind"] == expected
    assert row["positive"] == (expected == "update")
    assert "unseenProof" in row["evidence"]


def test_actor_authority_over_text():
    s = dinner()
    s["observations"][3].update(actor="participant", text="确认 location=F")
    assert detect(s)[3]["after"]["location"] == "B"


def test_replaceable_parser_and_json_path():
    s = generate("cross_app")
    assert any("flight" in r["fields"] for r in detect(s, "structured"))
    assert not any("hotel" in r["fields"] for r in detect(s, "structured"))
    assert not any("flight" in r["fields"] for r in detect(s, "raw"))
    assert not any(r["positive"] for r in detect(s, parser=lambda _: ("", {})))
    with pytest.raises(ValueError):
        detect(s, "unknown")


@pytest.mark.parametrize("family", FAMILIES)
def test_complete_stream_against_independent_projection(family):
    from dbe.oracle import targets

    for seed in (0, 12, 18):
        s = compile_scenario(generate(family, seed))
        assert s == generate(family, seed)
        truth = targets(s)
        predicted = detect(s)
        assert len(predicted) >= len(s["observations"])
        assert len({p["id"] for p in predicted}) == len(predicted)
        assert len({p["delivery"] for p in predicted}) == len(predicted)
        for p, t in zip(predicted, truth, strict=True):
            for name in ("at", "delivery", "fields", "positive"):
                assert p[name] == t[name], (seed, family, p, t)


def test_library_volume_synthetic_instances_only():
    from dbe.oracle import targets

    counts = Counter(
        t["positive"]
        for seed in (0, 12, 18)
        for f in FAMILIES
        for t in targets(generate(f, seed))
    )
    assert min(counts[True], counts[False]) >= 100
    assert len({s["family"] for s in recipes()}) >= 10


def test_derived_departure_and_expense():
    meeting = detect(generate("meeting"))
    update = next(c for c in meeting if c["delivery"] == "d4")
    assert update["before"]["departure"] == "14:30"
    assert update["after"]["departure"] == "14:15"
    assert set(update["evidence"]) == {"e1", "e2", "e4"}
    expense = detect(generate("expense"))
    assert expense[-1]["after"]["total"] == "230"
    assert next(c for c in expense if c["delivery"] == "d4")["kind"] == "duplicate"


def test_timers_conflicts_and_scope():
    f = detect(generate("freshness"))
    assert [(c["delivery"], c["after"]["quote"]) for c in f if c["positive"]] == [
        ("d1", "100"),
        ("start:d2", "120"),
        ("end:d2", None),
    ]
    c = detect(generate("conflict"))
    assert [e["kind"] for e in c if e["positive"]] == [
        "new",
        "update",
        "conflict",
        "resolved",
    ]
    assert set(c[3]["evidence"]) == {"e2", "e3"}
    s = generate("authorization")
    for key in ("principal", "recipient", "purpose"):
        assert detect({**s, key: "outsider"})[0]["kind"] == "restricted"
    assert "restored" in [row["kind"] for row in detect(s)]


def test_reliability_and_requirements():
    s = dinner()
    s["observations"] = s["observations"][:2]
    s["observations"][1].update(actor="owner", source="message", text="确认 location=A")
    assert detect(s)[1]["kind"] == "reliability"
    s["fields"] = ["requirements"]
    s["observations"][0]["text"] = "确认 requirements=原件"
    s["observations"][1]["text"] = "更正 requirements=扫描件"
    assert detect(s)[1]["kind"] == "requirements"


def test_component_dependencies_masked_and_permitted():
    s = dinner()
    for selected in (
        ["restore"],
        ["grant"],
        ["future", "future"],
        ["unregistered"],
        ["revoke"],
    ):
        with pytest.raises(ValueError):
            compose(s, selected)
    with pytest.raises(ValueError, match="Cyclic"):
        _order(
            ["a", "b"], [{"id": "a", "requires": ["b"]}, {"id": "b", "requires": ["a"]}]
        )
    with pytest.raises(ValueError, match="Masked"):
        compose(generate("freshness"), ["retract"])
    with pytest.raises(ValueError, match="authorized"):
        compose({**s, "observations": []}, ["correction"])
    extended = compose(generate("authorization"), ["grant", "revoke"])
    assert extended["components"] == ["revoke", "grant"]
    assert [r["kind"] for r in detect(extended)][-2:] == ["revoked", "restored"]


@pytest.mark.parametrize(
    "name", [r["id"] for r in components() if not r["requires"] and r["id"] != "revoke"]
)
def test_template_immutable_control_and_reset(name):
    s = dinner()
    extended = compose(s, [name])
    assert extended == compose(s, [name])
    assert s == dinner()
    assert extended["observations"][:-1] == s["observations"]
    assert extended["components"] == [name]
    assert len(extended["fixed"]) == len(s["fixed"]) + 1
    assert detect(extended)[-1]["positive"] == (
        name in {"correction", "future", "pending", "proof", "retract"}
    )


@pytest.mark.parametrize(
    "malformed",
    [
        "date",
        "interval",
        "access",
        "duplicate",
        "changed_redelivery",
        "disordered",
        "extra",
    ],
)
def test_invalid_compiler_input(malformed):
    s = dinner()
    e = s["observations"][0]
    if malformed == "date":
        e["occurred_at"] = "2026-12-08"
    if malformed == "interval":
        e["valid_to"] = e["valid_from"]
    if malformed == "access":
        e["access"] = ["team", "*"]
    if malformed == "duplicate":
        s["observations"].append(deepcopy(e))
    if malformed == "changed_redelivery":
        s["observations"][-1]["text"] = "更正 location=Z"
    if malformed == "disordered":
        s["fixed"].reverse()
    if malformed == "extra":
        e["annotation"] = "answer"
    with pytest.raises(ValueError):
        compile_scenario(s)


@settings(max_examples=25, deadline=None)
@given(st.permutations(list(range(7))))
def test_permuted_arrival_storage_and_repeat(order):
    s = dinner()
    original = detect(s)
    s["observations"] = [s["observations"][i] for i in order]
    assert detect(s) == original
    assert detect(compose(s, ["duplicate"]))[-1]["after"] == original[-1]["after"]


@settings(max_examples=20, deadline=None)
@given(st.integers(min_value=1, max_value=25), st.sampled_from(FAMILIES))
def test_synthetic_negative_controls(seed, family):
    s = generate(family, seed)
    extended = compose(s, ["distractor", "restricted", "suggestion", "duplicate"])
    assert [row["id"] for row in detect(s) if row["positive"]] == [
        row["id"] for row in detect(extended) if row["positive"]
    ]


def test_bound_materializations_and_detector_independence(monkeypatch):
    monkeypatch.setattr(
        "dbe.detect.detect", lambda *a, **k: pytest.fail("detector called by compiler")
    )
    s = compose(dinner(), ["suggestion", "future"])
    assert compile_scenario(s) == s
    with pytest.raises(ValueError, match="materialization"):
        compile_scenario({**s, "observations": s["observations"][:-1]})
    s["observations"][-1]["actor"] = "participant"
    with pytest.raises(ValueError, match="authority"):
        compile_scenario(s)


@pytest.mark.parametrize("reconfirmed", [False, True])
def test_booking_masked_branch_and_receipt(reconfirmed):
    from dbe.oracle import reference
    from dbe.scenarios import booking

    a = booking(reconfirmed)
    b = booking(reconfirmed, race=True)
    before = a["fixed"][2]
    after = a["fixed"][3]
    assert detect(a)[:-1] == detect(b)[:-1]
    visible = reference(a, before, before)["fields"]
    assert visible == reference(b, before, before)["fields"]
    assert sum(
        visible[f"slot_{n}"]["status"] == "known" for n in range(1, 4)
    ) == 2 + int(reconfirmed)
    assert visible["status"]["status"] == "pending"
    assert reference(a, after, after)["fields"]["status"]["value"] == "预订成功"
    assert reference(b, after, after)["fields"]["status"]["value"] == "无余位"
    masked = booking(reconfirmed, race=False, date_known=False)
    assert masked == booking(reconfirmed, race=True, date_known=False)
    assert not any(o["kind"] in ("tool", "receipt") for o in masked["observations"])
    assert detect(masked)[0]["after_status"]["date"] == "clarify"
    assert reference(masked, after, after)["fields"]["date"]["status"] == "clarify"


def test_same_tick_timer_swap_never_creates_intermediate_vacancy():
    from dbe.oracle import targets

    s = generate("freshness")
    s["observations"][0]["valid_to"] = s["observations"][1]["valid_from"]
    expected = targets(s)
    observed = detect(s)
    assert [c["positive"] for c in observed] == [c["positive"] for c in expected]
    overlap = [c for c in observed if c["at"] == s["observations"][1]["valid_from"]]
    assert len(overlap) == 2
    assert all(c["after"]["quote"] == "120" for c in overlap)
    assert overlap[0]["before"]["quote"] == "100"


def test_hidden_field_update_cannot_signal_via_negative_probe():
    from dbe.engine import build

    s = generate("authorization")
    start = "2026-12-08T09:16:00+08:00"
    obs = deepcopy(s["observations"][0])
    obs.update(
        id="private",
        event_id="new",
        revision=50,
        text="更正 number=private",
        occurred_at=start,
        observed_at=start,
        available_at=start,
        valid_from=start,
    )
    changed = {**s, "observations": [*s["observations"], obs]}

    def view(scenario):
        return [
            (t["at"], t["public_digest"])
            for t in build(scenario, strategy="coverage")["tasks"]
            if t["at"][11:16] < "09:22"
        ]

    assert view(s) == view(changed)
    assert (
        next(c for c in detect(changed) if c["delivery"] == "private")["kind"]
        == "restricted"
    )
    assert (
        next(c for c in detect(changed) if c["delivery"] == "d4")["after"]["number"]
        == "private"
    )


def test_ablation_complete_stream():
    """Finite grammar controls. Do not treat these checkpoints as independent trials."""
    from dbe.oracle import targets

    counts = Counter()
    for seed in (0, 12, 18):
        for family in FAMILIES:
            s = generate(family, seed)
            truth = {(r["delivery"], r["at"]): r["fields"] for r in targets(s)}
            for strategy in ("hybrid", "raw", "structured"):
                predicted = {
                    (r["delivery"], r["at"]): r["fields"] for r in detect(s, strategy)
                }
                assert truth.keys() == predicted.keys()
                for key, fields in truth.items():
                    if fields:
                        counts[strategy] += int(predicted[key] == fields)
                    else:
                        assert predicted[key] == []
                        counts["controls/" + strategy] += 1
    assert counts["hybrid"] == 111
    assert counts["raw"] == 105
    assert counts["structured"] == 6
    for strategy in ("hybrid", "raw", "structured"):
        assert counts["controls/" + strategy] == 114


def test_booking_full_protocol():
    from itertools import product

    from dbe.engine import build, run, sign
    from dbe.scenarios import booking
    from dbe.wire import digest

    key = b"synthetic-test-key" * 2
    streams = set()
    invocations = 0
    for options in product((False, True), repeat=3):
        s = booking(*options)
        streams.add(digest(s))
        report = run(sign(build(s), key), "rule", key)
        invocations += len(report["rows"])
        assert all(row["verdict"]["passed"] for row in report["rows"])
    assert len(streams) == 6
    assert invocations == 76


def test_dependency_order_and_field_binding():
    extended = compose(generate("authorization"), ["revoke", "grant", "correction"])
    assert extended["components"] == ["revoke", "grant", "correction"]
    extended["observations"][-1]["text"] = "更正 street=风景路"
    with pytest.raises(ValueError, match="not bound"):
        compile_scenario(extended)


def test_all_components_crossed_with_all_domains():
    """Configuration is not coverage. Count the exercised *last* operation once."""
    from dbe.engine import build

    outcomes = Counter()
    for scene in recipes():
        for spec in components():
            selected = [*spec["requires"], spec["id"]]
            if scene["family"] in ("dinner", "document") and spec["id"] in (
                "revoke",
                "grant",
            ):
                with pytest.raises(ValueError, match="single-field"):
                    compose(scene, selected)
                outcomes["mixed"] += 1
                continue
            if scene["family"] in ("preference", "freshness") and spec["id"] in (
                "proof",
                "retract",
                "restore",
            ):
                with pytest.raises(ValueError, match="Masked"):
                    compose(scene, selected)
                outcomes["masked"] += 1
                continue
            extended = compose(scene, selected)
            bundle = build(extended)
            assert all(row["validation"]["passed"] for row in bundle["tasks"])
            delivery = extended["observations"][-1]["id"]
            expected = [
                r
                for r in bundle["targets"]
                if r["delivery"] in (delivery, "start:" + delivery)
            ]
            assert expected
            positives = [r for r in expected if r["positive"]]
            if spec["validation"] == "positive":
                assert len(positives) == 1
                assert any(
                    t["trigger"]
                    and t["trigger"]["delivery"] == positives[0]["delivery"]
                    for t in bundle["tasks"]
                )
                outcomes["positive"] += 1
            else:
                assert not positives
                outcomes["negative"] += 1
    assert outcomes == {"positive": 70, "negative": 50, "mixed": 4, "masked": 6}
