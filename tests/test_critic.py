"""Critic tests at its two seams: check_grounding (pure code) and review (runbook check injected). No network."""
import unittest

from fenetre.agents import critic
from fenetre.agents.schemas import Choice, RunbookFlag

OUTPUTS = {
    "forecast": {"forecast_id": "fc-1", "summary": {"peak_q90_mw": 2900.0, "peak_q50_mw": 2712.4}},
    "read_jobs": {"jobs": [{"job_id": "J3", "mw": 120.0}]},
    "plan": {"plans": [
        {"plan_id": "P1", "min_margin_q10_mw": 300.0, "assignments": [{"job_id": "J3", "mw": 120.0}]},
        {"plan_id": "P2", "min_margin_q10_mw": 412.5, "assignments": [{"job_id": "J3", "mw": 120.0}]}]},
}


def choice(plan_id="P2", reasons=("P2 keeps 412.5 MW of q10 margin.",), cited=((412.5, "plan:P2.min_margin_q10_mw"),)):
    return Choice.from_dict({"plan_id": plan_id, "reasons": list(reasons),
                             "numbers_cited": [{"value": v, "unit": "MW", "source_ref": r} for v, r in cited]})


class GroundingTest(unittest.TestCase):
    def test_grounded_choice_has_no_mismatch(self):
        self.assertEqual(critic.check_grounding(choice(), OUTPUTS), [])

    def test_altered_value_is_a_mismatch(self):
        m = critic.check_grounding(choice(reasons=["P2 keeps 413.5 MW."], cited=[(413.5, "plan:P2.min_margin_q10_mw")]),
                                   OUTPUTS)
        self.assertIn(413.5, [x.value for x in m])

    def test_unresolvable_source_ref_is_a_mismatch(self):
        m = critic.check_grounding(choice(reasons=["ok"], cited=[(412.5, "plan:P9.min_margin_q10_mw")]), OUTPUTS)
        self.assertEqual(len(m), 1)
        self.assertIn("P9", m[0].where)

    def test_number_in_reasons_but_not_cited_is_a_mismatch(self):
        m = critic.check_grounding(choice(reasons=["P2 keeps 412.5 MW, peak is 2900 MW."]), OUTPUTS)
        self.assertEqual([x.value for x in m], [2900.0])

    def test_ids_dates_and_times_are_not_numbers(self):
        r = "P2 moves J3 to 2026-11-22T08:00+01:00 and respects R4; it keeps 412.5 MW."
        self.assertEqual(critic.check_grounding(choice(reasons=[r]), OUTPUTS), [])

    def test_resolves_nested_list_by_id_and_other_tools(self):
        c = choice(reasons=["J3 is 120 MW; peak q90 2,900 MW."],
                   cited=[(120, "plan:P2.assignments.J3.mw"), (2900, "forecast:summary.peak_q90_mw")])
        self.assertEqual(critic.check_grounding(c, OUTPUTS), [])

    def test_rounding_to_the_cited_precision_is_allowed(self):
        c = choice(reasons=["q50 peak 2712 MW."], cited=[(2712, "forecast:summary.peak_q50_mw")])
        self.assertEqual(critic.check_grounding(c, OUTPUTS), [])

    def test_unknown_plan_id_is_a_mismatch(self):
        m = critic.check_grounding(choice(plan_id="P7", reasons=["ok"], cited=[]), OUTPUTS)
        self.assertEqual([x.where for x in m], ["plan_id"])


class ReviewTest(unittest.TestCase):
    RUNBOOK = "R1. No two jobs on the same corridor at once.\nR2. Minimum 48 h notice."

    def test_pass_when_grounded_and_no_flags(self):
        v = critic.review(choice(), OUTPUTS, self.RUNBOOK, loop=0, run_id="r",
                          runbook_check=lambda *a, **k: [])
        self.assertTrue(v.passed)
        self.assertEqual(v.loop, 0)

    def test_grounding_failure_skips_the_llm_check(self):
        calls = []
        v = critic.review(choice(cited=[(1.0, "plan:P2.min_margin_q10_mw")]), OUTPUTS, self.RUNBOOK, loop=1,
                          run_id="r", runbook_check=lambda *a, **k: calls.append(1) or [])
        self.assertFalse(v.passed)
        self.assertEqual(calls, [])
        self.assertEqual(v.loop, 1)

    def test_runbook_flag_fails_the_verdict(self):
        v = critic.review(choice(), OUTPUTS, self.RUNBOOK, loop=0, run_id="r",
                          runbook_check=lambda *a, **k: [RunbookFlag(rule_id="R2", text="J3: notice_h = 30.0, which breaks R2")])
        self.assertFalse(v.passed)
        self.assertEqual([f.rule_id for f in v.runbook_flags], ["R2"])

    def test_flags_on_rules_not_in_the_runbook_are_dropped(self):
        v = critic.review(choice(), OUTPUTS, self.RUNBOOK, loop=0, run_id="r",
                          runbook_check=lambda *a, **k: [RunbookFlag(rule_id="R99", text="invented")])
        self.assertTrue(v.passed)

    def test_flags_that_name_no_job_of_the_plan_are_dropped(self):
        flags = [RunbookFlag(rule_id="R1", text="No job breaks R1"),
                 RunbookFlag(rule_id="R2", text="J3: notice_h = 30.0, which breaks R2")]
        v = critic.review(choice(), OUTPUTS, self.RUNBOOK, loop=0, run_id="r", runbook_check=lambda *a, **k: flags)
        self.assertEqual([f.rule_id for f in v.runbook_flags], ["R2"])

    def test_runbook_check_error_fails_closed(self):
        def boom(*a, **k):
            raise RuntimeError("api down")

        v = critic.review(choice(), OUTPUTS, self.RUNBOOK, loop=0, run_id="r", runbook_check=boom)
        self.assertFalse(v.passed)
        self.assertEqual(v.runbook_flags[0].rule_id, "critic_unavailable")


if __name__ == "__main__":
    unittest.main()


class RuleFactsTest(unittest.TestCase):
    """Facts code computes for every job of the chosen plan, so runbook rules are decided from data, not guessed."""
    O = "2026-11-20T00:00:00+01:00"
    OUT = {
        "forecast": {"forecast_id": "fc", "origin": O,
                     "summary": {"tightest_window_start": "2026-11-20T16:00:00+01:00",
                                 "tightest_window_end": "2026-11-20T22:00:00+01:00"}},
        "read_jobs": {"jobs": [
            {"job_id": "J1", "asset": "line-A", "asset_type": "import_line", "corridor": "north", "crew": "c1",
             "earliest_start": "2026-11-20T08:00:00+01:00", "latest_end": "2026-11-23T08:00:00+01:00"},
            {"job_id": "J2", "asset": "line-A", "asset_type": "import_line", "corridor": "north", "crew": "c2",
             "earliest_start": "2026-11-20T08:00:00+01:00", "latest_end": "2026-11-21T00:00:00+01:00"},
            {"job_id": "J3", "asset": "unit-C", "asset_type": "local_unit", "corridor": "south", "crew": "c1",
             "earliest_start": "2026-11-20T08:00:00+01:00", "latest_end": "2026-11-23T08:00:00+01:00"}]},
        "plan": {"plans": [{"plan_id": "P1", "assignments": [
            {"job_id": "J1", "start": "2026-11-20T18:00:00+01:00", "end": "2026-11-20T20:00:00+01:00", "mw": 1, "moved_h": 10},
            {"job_id": "J2", "start": "2026-11-20T19:00:00+01:00", "end": "2026-11-21T03:00:00+01:00", "mw": 1, "moved_h": 0},
            {"job_id": "J3", "start": "2026-11-22T08:00:00+01:00", "end": "2026-11-22T10:00:00+01:00", "mw": 1, "moved_h": 48}]}]},
    }

    def facts(self):
        f = critic.rule_facts("P1", self.OUT)
        return f, {a["job_id"]: a for a in f["assignments"]}

    def test_action_and_notice_from_the_decision_time(self):
        f, by = self.facts()
        self.assertEqual(f["decision_time"], self.O)
        self.assertEqual((by["J1"]["action"], by["J1"]["notice_h"]), ("shift", 18.0))
        self.assertEqual((by["J2"]["action"], by["J2"]["notice_h"]), ("keep", 19.0))

    def test_tightest_window_overlap(self):
        _, by = self.facts()
        self.assertEqual([by[j]["overlaps_tightest_window"] for j in ("J1", "J2", "J3")], [True, True, False])

    def test_same_corridor_overlap_and_job_window(self):
        f, by = self.facts()
        self.assertEqual(by["J1"]["overlaps_same_corridor"], ["J2"])
        self.assertEqual(by["J3"]["overlaps_same_corridor"], [])
        self.assertFalse(by["J2"]["within_job_window"])  # ends 03:00 after latest_end 00:00
        self.assertTrue(by["J1"]["within_job_window"])
        self.assertEqual(f["max_concurrent_jobs"], 2)

    def test_same_asset_same_crew_and_local_start_hour(self):
        _, by = self.facts()
        self.assertEqual(by["J1"]["overlaps_same_asset"], ["J2"])
        self.assertEqual(by["J1"]["overlaps_same_crew"], [])  # J3 is crew c1 too, but two days later
        self.assertEqual((by["J1"]["start_hour_local"], by["J3"]["start_hour_local"]), (18, 8))

    def test_missing_data_gives_none_not_a_guess(self):
        out = {**self.OUT, "forecast": {"forecast_id": "fc", "origin": self.O, "summary": {}}}
        by = {a["job_id"]: a for a in critic.rule_facts("P1", out)["assignments"]}
        self.assertIsNone(by["J1"]["overlaps_tightest_window"])
