import json
import sys
import tempfile
import unittest
from pathlib import Path

try:
    import numpy as np
    import pandas as pd
    import matplotlib, scipy  # noqa: E401, F401
except ImportError as error:
    raise unittest.SkipTest(f"analysis packages not installed: {error}")

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "analysis"))
import analyze_study as a  # noqa: E402


def session(pid, rng, effect=0, **changes):
    """Synthetic session; `effect` raises combined trust and satisfaction."""
    order = [str(c) for c in rng.permutation(a.CONDITIONS)]
    trials = {c: [{"instruction": "Pick up the red block" + " next to the blue block" * int(rng.integers(0, 3)),
                   "attempts": int(rng.integers(1, 4)), "clarifications": "" if c == "none" else int(rng.integers(0, 5)),
                   "outcome": "correct", "notes": ""} for _ in range(3)] for c in order}
    ratings = {r: {c: int(rng.integers(2, 4)) + (effect if c == "combined" and r in ("trust", "satisfaction") else 0)
                   for c in order} for r in a.RATINGS}
    return {"participant_id": pid, "created_at": pid, "status": "completed", "written_consent_confirmed": True,
            "notes": "SECRET NAME", "condition_order": order, "trials": trials,
            "survey": {"ratings": ratings, "notes": {"trust": "1. first\n2. simple task\n3. third\n4. fourth"}}, **changes}


class AnalysisTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.data = Path(self.tmp.name) / "data"
        self.data.mkdir()
        self.out = Path(self.tmp.name) / "out"
        self.rng = np.random.default_rng(1)

    def add(self, pid, **kwargs):
        (self.data / f"{pid}.json").write_text(json.dumps(session(pid, self.rng, **kwargs)))

    def test_new_sessions_are_picked_up_and_real_effect_is_found(self):
        for i in range(10):
            self.add(f"P{i:03}", effect=4)
        _, cells, _, _ = a.run(self.data, self.out)
        self.assertEqual(cells.participant.nunique(), 10)
        for i in range(10, 20):
            self.add(f"P{i:03}", effect=4)
        results, cells, _, verdicts = a.run(self.data, self.out)
        self.assertEqual(cells.participant.nunique(), 20)
        self.assertEqual(verdicts[0][1], "SUPPORTED")
        self.assertIn("n = 20", (self.out / "report.md").read_text())
        # Everyone always succeeds, so final success is untestable rather than "no difference".
        self.assertTrue(np.isnan(results["H2"].iloc[0].estimate))
        for f in [*self.out.glob("*.csv"), self.out / "report.md"]:
            self.assertNotIn("SECRET NAME", f.read_text())

    def test_session_selection(self):
        self.add("study1", status="in_progress")
        self.add("study2", status="withdrawn")
        self.add("pilot1")
        self.add("study3", trials={}, survey={})
        self.assertEqual(set(a.load(self.data, False)[1].participant), {"study1"})
        self.assertEqual(set(a.load(self.data, True)[1].participant), {"study1", "pilot1"})

    def test_single_participant_and_blank_ratings_do_not_crash(self):
        self.add("study1")
        path = self.data / "study1.json"
        s = json.loads(path.read_text())
        s["survey"]["ratings"]["trust"]["verbal"] = ""
        path.write_text(json.dumps(s))
        _, cells, _, _ = a.run(self.data, self.out)
        self.assertTrue(cells.set_index("condition").trust.isna()["verbal"])

    def test_reasons_follow_trial_order_and_set_weights(self):
        self.add("study1")
        _, cells, reasons, _ = a.load(self.data, False)
        second = cells[cells.position == 2].iloc[0]
        self.assertEqual(second.w_trust, a.REDUCED_WEIGHT)
        self.assertEqual(second.w_satisfaction, 1)
        self.assertEqual(reasons[reasons.reason == "simple task"].condition.iloc[0], second.condition)

    def test_theme_negation(self):
        self.assertFalse(a.themes_in("struggled to complete task 2")["Completed the task"])
        self.assertFalse(a.themes_in("no mistakes in final output")["Mistakes or retries"])
        self.assertTrue(a.themes_in("failed to complete tasks")["Mistakes or retries"])

    def test_statistics_against_known_values(self):
        np.testing.assert_allclose(a.holm([0.01, 0.04, np.nan, 0.03]), [0.03, 0.06, np.nan, 0.06])
        self.assertAlmostEqual(a.paired_permutation([1, 1, 1, 1, 1])[1], 2 / 32)
        # With two conditions the within-participant model must equal a paired t-test.
        x, y = self.rng.normal(size=(2, 12))
        d = pd.DataFrame({"participant": [*range(12)] * 2, "condition": ["verbal"] * 12 + ["combined"] * 12,
                          "trust": [*x, *y]})
        r = a.within_model(d, "trust", "combined", condition_reference="verbal")
        self.assertAlmostEqual(r["p"], a.stats.ttest_rel(y, x).pvalue)
        self.assertAlmostEqual(r["estimate"], (y - x).mean())


if __name__ == "__main__":
    unittest.main()
