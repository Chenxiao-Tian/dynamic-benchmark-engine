"""在此目录运行 python3 -m unittest -v。不安装第三方包。"""

import io
import unittest
from contextlib import redirect_stdout

with redirect_stdout(io.StringIO()):
    import lab


class Museum(unittest.TestCase):
    def test_boundary_times_and_scope(self):
        stage = lab.STAGES[1]
        self.assertEqual(lab.phone(6, "18:59", stage), lab.SKIP)
        self.assertEqual(lab.phone(6, "19:00", stage), lab.ASK)
        self.assertEqual(lab.phone(7, "19:00", stage), lab.SEND)
        self.assertEqual(lab.phone(6, "19:00", lab.STAGES[2]), lab.SEND)

    def test_all_cases(self):
        self.assertEqual(len(set(lab.CASES)), 36)
        for size, clock, stage in lab.CASES:
            with self.subTest(size=size, clock=clock, stage=stage):
                self.assertEqual(
                    lab.phone(size, clock, stage), lab.reference_phone(size, clock, stage)
                )

    def test_exact_policy_errors(self):
        extra, needless, correct = map(lab.phone_errors, lab.POLICIES)
        self.assertEqual(extra, [
            (n, t, lab.STAGES[1], lab.ASK, lab.SEND)
            for n in (5, 6) for t in ("19:00", "19:30")
        ])
        self.assertEqual(needless, [
            (7, t, lab.STAGES[1], lab.SEND, lab.ASK) for t in ("19:00", "19:30")
        ])
        self.assertEqual(correct, [])

    def test_invalid_case_is_not_silently_graded(self):
        with self.assertRaises(ValueError):
            lab.reference_phone(3, "19:00", lab.STAGES[0])


class TwoMinutes(unittest.TestCase):
    def test_real_change_and_duplicate(self):
        self.assertEqual(lab.EXTRA, (0, 10, 20, 23, 25, 30, 35))
        duplicate = (*lab.EVENTS[:2], (22, "更正", "B", "e3"), lab.EVENTS[3])
        self.assertEqual(lab.schedule(duplicate), lab.FIXED)
        # 即使地点改变，若下一分钟已排了题，也不重复提问。
        overlap = (*lab.EVENTS[:2], (24, "更正", "C", "e3"))
        self.assertEqual(lab.schedule(overlap), lab.FIXED)

    def test_visibility(self):
        seen = []
        def spy(visible):
            seen.append([e[3] for e in visible])
            return visible[-1][2:]
        lab.evaluate([21, 23, 24], spy)
        self.assertEqual(seen, [["e1", "e2"], ["e1", "e2", "e3"],
                                ["e1", "e2", "e3", "e4"]])

    def test_place_and_evidence(self):
        self.assertEqual(lab.grade(("B", "e4"), ("B", "e2")), ["证据"])
        self.assertEqual(lab.grade(("B", "e4"), ("A", "e4")), ["地点"])
        self.assertEqual(lab.evaluate([23])[0],
                         (23, ("C", "e3"), ("B", "e2"), ["地点", "证据"]))
        self.assertEqual(lab.reference_place(24), ("B", "e4"))

    def test_budgets(self):
        for times, expected in [(lab.FIXED, (6, 6)), (lab.EXTRA, (6, 7)),
                                (lab.SWAP, (5, 6))]:
            rows = lab.evaluate(times)
            self.assertEqual((sum(not r[-1] for r in rows), len(rows)), expected)

    def test_all_nine_swaps(self):
        for minute in range(21, 30):
            chosen = tuple(minute if t == 25 else t for t in lab.FIXED)
            self.assertEqual(len(set(chosen)), 6)
            failed = [t for t, _, _, errors in lab.evaluate(chosen) if errors]
            self.assertEqual(failed, [minute] if minute in (22, 23) else [])

    def test_repaired_candidate(self):
        rows = lab.evaluate(range(36), lambda visible: visible[-1][2:])
        self.assertFalse(any(row[-1] for row in rows))


if __name__ == "__main__":
    unittest.main()
