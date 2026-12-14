"""Reserved checkpoints must survive admission, dispatch and finite quotas."""

from unittest import TestCase
from unittest.mock import patch

from dbe.engine import build, replay, run, sign
from dbe.scenarios import dinner, generate


def packets(bundle):
    return [
        (t["at"], t["id"], t["public_digest"], t["reference_digest"])
        for t in bundle["tasks"]
    ]


class ReservedTests(TestCase):
    def test_retains_late_regressions_and_records_quota_loss(self):
        s = generate("authorization", 7)
        original = build(s, "fixed", quota=6)
        limited = build(s, "reserved", quota=6)
        self.assertEqual(packets(original), packets(limited))
        self.assertEqual(limited["quality"]["targets"], 5)
        self.assertEqual(limited["quality"]["coverage"], 0)
        self.assertEqual(
            [g["reason"] for g in limited["quality"]["gaps"]], ["quota"] * 5
        )
        self.assertNotEqual(packets(limited), packets(build(s, "dynamic", quota=6)))
        for extra in range(6):
            selected = build(s, "reserved", quota=6 + extra)
            self.assertTrue(set(packets(original)) <= set(packets(selected)))
            self.assertEqual(len(selected["tasks"]), 6 + extra)
            self.assertEqual(selected["quality"]["stages"]["generated"], extra)
            self.assertEqual(packets(selected), sorted(packets(selected)))
            self.assertTrue(set(packets(limited)) <= set(packets(selected)))
            limited = selected

    def test_underfunding_rejected_even_without_a_detector(self):
        with self.assertRaisesRegex(ValueError, "reserved quota"):
            build(dinner(), "reserved", quota=5, detector=False)

    def test_incremental_transient_question_and_replay(self):
        s = dinner(transient=True)
        key = b"reserved-checkpoint-test" * 2
        release = sign(build(s, "reserved", quota=7), key)
        result = run(release, "miss_partial", key)
        self.assertEqual(result["metrics"]["calls"], 7)
        self.assertEqual(result["metrics"]["passed"], 6)
        failures = [
            r["at"][11:16] for r in result["rows"] if not r["verdict"]["passed"]
        ]
        self.assertEqual(failures, ["09:23"])
        self.assertEqual(replay(result, release, key), result)

    def test_optional_probes_share_only_the_surplus(self):
        s = dinner()
        opts = dict(channels=["negative", "metamorphic", "counterfactual"])
        fixed = build(s, "fixed")
        result = build(s, "reserved", quota=7, **opts)
        self.assertTrue(set(packets(fixed)) < set(packets(result)))
        self.assertEqual(len(result["tasks"]), 7)
        self.assertEqual(
            len(build(s, "reserved", quota=20, detector=False)["tasks"]), 6
        )

    def test_no_future_gold_or_invisible_input_changes_the_public_prefix(self):
        s = dinner()
        expected = build(s, "reserved", quota=7)
        twin = dinner(transient=True)
        twin["observations"].append(
            {
                **s["observations"][0],
                "id": "invisible",
                "event_id": "invisible",
                "access": ["another/team/private"],
                "text": "确认 location=HIDDEN",
                "available_at": "2026-12-08T09:13:00+08:00",
                "observed_at": "2026-12-08T09:13:00+08:00",
            }
        )
        with patch("dbe.oracle.targets", return_value=[]):
            actual = build(twin, "reserved", quota=7)
        self.assertEqual(
            [p for p in packets(expected) if p[0][11:16] <= "09:23"],
            [p for p in packets(actual) if p[0][11:16] <= "09:23"],
        )

    def test_dual_time_question_and_stale_window(self):
        s = dinner(transient=True)
        opts = {"valid_times": {s["fixed"][-1]: s["fixed"][0]}}
        fixed = build(s, "fixed", **opts)
        selected = build(s, "reserved", quota=7, delay=180, **opts)
        self.assertTrue(set(packets(fixed)) < set(packets(selected)))
        extra = set(packets(selected)) - set(packets(fixed))
        self.assertEqual([p[0][11:16] for p in extra], ["09:27"])
        self.assertIn(
            "missed_window", {g["reason"] for g in selected["quality"]["gaps"]}
        )


def test_study_ledger_and_regrade(tmp_path):
    from dbe.archive import LocalArchive, audit
    from probes.budget_study import densify, run_stream, summarize

    s = generate("dinner", 0)
    assert densify({"fixed": s["fixed"]})["fixed"][1][11:16] == "09:05"
    assert densify({"fixed": s["fixed"]}, late=True)["fixed"][2][11:16] == "09:15"
    archive = LocalArchive(tmp_path / "executions.jsonl.gz")
    try:
        row = run_stream(s, archive)
    finally:
        manifest = archive.seal()
    report = summarize(
        [row],
        {"families": ["dinner"], "bootstrap": {"seed": 42, "draws": 100}},
    )
    assert audit(archive.path, manifest)["attempts"] == sum(
        a["calls"] for a in report["strategies"].values()
    )
    assert all(a["additional_calls"] == 0 for a in report["matched_calls"])
    assert not any(a["lost"] for a in report["against_fixed"])
    assert all(
        a["targets"] == a["scored"] + sum(a["gaps"].values())
        for a in report["strategies"].values()
    )


def test_delay_budget_keeps_target_ledger(monkeypatch, tmp_path):
    from probes import budget_delay

    monkeypatch.setattr(
        budget_delay,
        "development_config",
        lambda: {"families": ["conflict"], "development_seeds": [0]},
    )
    report = budget_delay.benchmark(tmp_path / "delay")
    assert all(a["targets"] == 3 and a["failures"] == 0 for a in report["arms"])
    high = [a for a in report["arms"] if a["quota"] == 11]
    assert high[0]["scored"] == 3
    assert high[1]["scored"] == 2
    assert high[1]["gaps"] == {"missed_window": 1}
