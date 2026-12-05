"""runbook module: parse each rule's "Broken when" condition and decide it in code from rule facts."""
import unittest
from pathlib import Path

from fenetre.agents import critic, runbook, stubs

ROOT = Path(__file__).resolve().parents[1]
JOB = {"job_id": "J1", "action": "shift", "notice_h": 36.0, "start_hour_local": 11, "overlaps_tightest_window": False,
       "overlaps_same_asset": [], "overlaps_same_corridor": ["J2"], "overlaps_same_crew": None,
       "within_job_window": True}
FACTS = {"plan_id": "P1", "decision_time": "x", "tightest_window": [None, None], "max_concurrent_jobs": 4,
         "assignments": [JOB]}
TEXT = """R1. Zone. Broken when `overlaps_same_corridor` is a non-empty list.
R2. Crew. Broken when `overlaps_same_crew` is a non-empty list.
R3. Notice. Kept jobs are exempt.
    Broken when `action` = "shift" and `notice_h` < 48.
R4. Day shift. Broken when `start_hour_local` < 6 or `start_hour_local` >= 18.
R5. Concurrency. Broken when the plan's `max_concurrent_jobs` > 3.
R6. Be careful near holidays.
"""


class RunbookTest(unittest.TestCase):
    def flags(self, text=TEXT, facts=FACTS):
        return [(f.rule_id, f.text) for r in runbook.parse(text) if r.condition for f in runbook.evaluate(r, facts)]

    def test_parses_rule_ids_and_conditions(self):
        rules = runbook.parse(TEXT)
        self.assertEqual([r.rule_id for r in rules], ["R1", "R2", "R3", "R4", "R5", "R6"])
        self.assertIsNone(rules[-1].condition)  # prose rule: left to the Mistral critic

    def test_decides_job_and_plan_rules_with_the_facts_in_the_flag(self):
        self.assertEqual(self.flags(), [
            ("R1", "J1: overlaps_same_corridor = ['J2'], which breaks R1"),
            ("R3", "J1: action = 'shift', notice_h = 36.0, which breaks R3"),
            ("R5", "plan: max_concurrent_jobs = 4, which breaks R5")])

    def test_unknown_facts_never_break_a_rule(self):
        self.assertNotIn("R2", [r for r, _ in self.flags()])

    def test_or_conditions(self):
        late = {**FACTS, "assignments": [{**JOB, "start_hour_local": 19}]}
        self.assertIn("R4", [r for r, _ in self.flags(facts=late)])

    def test_the_real_and_stub_runbooks_parse_fully_and_name_only_known_facts(self):
        for name, text in [("jobs/runbook.md", (ROOT / "jobs" / "runbook.md").read_text()), ("stub", stubs.RUNBOOK)]:
            for r in runbook.parse(text):
                self.assertIsNotNone(r.condition, f"{name} {r.rule_id}: condition not parsed")
                for fact in r.facts():
                    self.assertIn(fact, critic.FACTS, f"{name} {r.rule_id}: unknown fact {fact!r}")


if __name__ == "__main__":
    unittest.main()
