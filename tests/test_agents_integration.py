"""Orchestrator + real ToolBox (stubs) + real critic, with scripted Mistral responses. Proves the wiring; no network."""
import dataclasses
import functools
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from fenetre import llm
from fenetre.agents import critic, orchestrator as orch, tools
from fenetre.config import get_settings

ORIGIN = "2026-11-20T00:00:00+01:00"


def resp(text=None, calls=()):
    tcs = [{"id": f"c{i}", "name": n, "arguments": json.dumps(a)} for i, (n, a) in enumerate(calls)]
    return llm.LLMResult(raw=None, output=None, text=text, tool_calls=tcs, usage=None, stop_reason=None,
                         latency_ms=1, model="scripted", attempts=1, conversation_id="conv-1")


def choice(value, plan_id="P3"):  # P3 is the stub plan that breaks no stub rule; P2 breaks R2 (notice)
    return resp(text=json.dumps({"plan_id": plan_id, "reasons": [f"{plan_id} keeps {value} MW of worst-case margin."],
                                 "numbers_cited": [{"value": value, "unit": "MW",
                                                    "source_ref": f"plan:{plan_id}.min_margin_q10_mw"}]}))


class IntegrationTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.s = dataclasses.replace(get_settings(), use_stubs=True, experiments_dir=self.tmp.name,
                                     proposals_stub_path=str(Path(self.tmp.name) / "p.jsonl"),
                                     jobs_dir=str(Path(self.tmp.name) / "none"), orchestrator_agent_id="ag-1")
        self.tb = tools.ToolBox("run-i", settings=self.s)

    def tearDown(self):
        self.tmp.cleanup()

    @staticmethod
    def no_llm(*a, **k):
        raise AssertionError("every stub rule has a condition: the LLM check must not run")

    def run_script(self, answers, inject=False):
        fc_id = f"stub-fc-run-i-bretagne-residual_load"
        script = iter([
            resp(calls=[("forecast", {"region": "bretagne", "origin": ORIGIN, "horizon_h": 168})]),
            resp(calls=[("read_jobs", {"region": "bretagne"})]),
            resp(calls=[("plan", {"forecast_id": fc_id, "job_ids": ["J1", "J2", "J3", "J4"],
                                  "supply_assumed_mw": 3300})]),
            *answers])
        fake = lambda **kw: next(script)  # noqa: E731
        review = functools.partial(critic.review, runbook_check=self.no_llm)
        with mock.patch.object(llm, "conversation_start", side_effect=fake), \
                mock.patch.object(llm, "conversation_append", side_effect=fake):
            return orch.run({"region": "bretagne", "origin": ORIGIN, "supply_assumed_mw": 3300}, run_id="run-i",
                            toolbox=self.tb, tool_defs=tools.TOOL_DEFS, review=review, inject=inject, settings=self.s)

    def test_grounded_choice_becomes_a_stub_labelled_proposal(self):
        r = self.run_script([choice(380.0)])
        self.assertEqual(r.status, orch.PROPOSED, r.reason)
        self.assertTrue(r.stub)
        self.assertEqual({p["plan_id"] for p in r.proposals}, {"P3"})

    def test_invented_number_is_rejected_then_fixed(self):
        r = self.run_script([choice(450.0), choice(380.0)])
        self.assertEqual(r.status, orch.PROPOSED, r.reason)
        self.assertEqual([v["pass"] for v in r.verdicts], [False, True])

    def test_a_rule_break_is_caught_in_code(self):
        r = self.run_script([choice(412.5, "P2"), choice(380.0)])
        self.assertEqual(r.verdicts[0]["runbook_flags"][0]["rule_id"], "R2")
        self.assertEqual(r.status, orch.PROPOSED, r.reason)

    def test_injected_mismatch_is_caught_by_the_real_critic(self):
        r = self.run_script([choice(380.0), choice(380.0)], inject=True)
        self.assertTrue(r.injected_test)
        self.assertEqual([v["pass"] for v in r.verdicts], [False, True])
        self.assertTrue(r.verdicts[0]["injected_test"])


if __name__ == "__main__":
    unittest.main()
