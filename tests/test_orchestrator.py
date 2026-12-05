"""Orchestrator loop tests: scripted agent responses, fake ToolBox and critic. No network."""
import dataclasses
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from fenetre import llm
from fenetre.agents import orchestrator as orch, tools
from fenetre.agents.schemas import CriticVerdict, Mismatch
from fenetre.config import get_settings

PLAN_OUT = {"plans": [
    {"plan_id": "P1", "min_margin_q10_mw": 300.0, "min_margin_q50_mw": 500.0, "mwh_in_tightest_decile": 10.0,
     "assignments": [{"job_id": "J1", "start": "2026-11-21T08:00+01:00", "end": "2026-11-21T14:00+01:00",
                      "mw": 120.0, "moved_h": 0}]},
    {"plan_id": "P2", "min_margin_q10_mw": 412.5, "min_margin_q50_mw": 600.0, "mwh_in_tightest_decile": 0.0,
     "assignments": [{"job_id": "J1", "start": "2026-11-22T08:00+01:00", "end": "2026-11-22T14:00+01:00",
                      "mw": 120.0, "moved_h": 24},
                     {"job_id": "J2", "start": "2026-11-23T08:00+01:00", "end": "2026-11-23T10:00+01:00",
                      "mw": 40.0, "moved_h": -2}]}],
    "infeasible_jobs": [], "stub": True}
FC_OUT = {"forecast_id": "fc-1", "stub": True, "summary": {"peak_q90_mw": 2900.0}}
GOOD = {"plan_id": "P2", "reasons": ["P2 keeps 412.5 MW of q10 margin."],
        "numbers_cited": [{"value": 412.5, "unit": "MW", "source_ref": "plan:P2.min_margin_q10_mw"}]}


def fixed_backends():
    """The real ToolBox (contracts, history, proposal store) with fixed outputs instead of stubs or real tools."""
    def forecast(req, ctx):
        return {**FC_OUT, "run_id": ctx.run_id, "region": req.region, "series": req.series, "origin": req.origin,
                "horizon_h": req.horizon_h, "quantiles": [0.1, 0.5, 0.9], "rows_written": 0, "model": "test-fixed",
                "model_size": "", "latency_ms": 0}
    return {"forecast": forecast, "plan": lambda req, ctx: PLAN_OUT, "read_jobs": lambda a, ctx: [],
            "read_runbook": lambda a, ctx: "R1. no two jobs at once"}


def tc(name, args, i):
    return {"id": f"c{i}", "name": name, "arguments": json.dumps(args)}


def resp(text=None, tool_calls=None):
    return llm.LLMResult(raw=None, output=None, text=text, tool_calls=tool_calls or [], usage=None,
                         stop_reason=None, latency_ms=1, model="fake", attempts=1, conversation_id="conv-1")


TOOLS_ROUND = [resp(tool_calls=[tc("forecast", {"region": "bretagne", "origin": "2026-11-20T00:00:00+01:00"}, 1)]),
               resp(tool_calls=[tc("read_jobs", {"region": "bretagne"}, 2),
                                tc("plan", {"forecast_id": "fc-1", "job_ids": ["J1", "J2"], "supply_assumed_mw": 3300}, 3)])]


def verdict(passed, loop, mism=()):
    return CriticVerdict(passed=passed, mismatches=[Mismatch(value=v, where=w) for v, w in mism],
                         runbook_flags=[], loop=loop)


class OrchestratorTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.s = dataclasses.replace(get_settings(), experiments_dir=self.tmp.name, orchestrator_agent_id="ag-1",
                                     agent_max_steps=8, agent_max_replans=2)
        self.s = dataclasses.replace(self.s, proposals_stub_path=str(Path(self.tmp.name) / "proposals.jsonl"))
        self.tb = tools.ToolBox("run-t", settings=self.s, backends=fixed_backends())

    def saved(self):
        p = Path(self.s.proposals_stub_path)
        return [json.loads(x) for x in p.read_text().splitlines()] if p.exists() else []

    def tearDown(self):
        self.tmp.cleanup()

    def go(self, script, review=None, inject=False, trigger=None):
        calls = []
        it = iter(script)

        def fake(**kw):
            calls.append(kw)
            return next(it)

        review = review or (lambda c, o, rb, loop, run_id: verdict(True, loop))
        with mock.patch.object(llm, "conversation_start", side_effect=fake), \
                mock.patch.object(llm, "conversation_append", side_effect=fake):
            r = orch.run(trigger or {"region": "bretagne"}, run_id="run-t", toolbox=self.tb, tool_defs=[],
                         review=review, inject=inject, settings=self.s)
        return r, calls

    def test_happy_path_proposes_every_job_of_the_chosen_plan(self):
        r, calls = self.go(TOOLS_ROUND + [resp(text=json.dumps(GOOD))])
        self.assertEqual(r.status, orch.PROPOSED, r.reason)
        self.assertEqual(r.steps, 3)
        by = {p["job_id"]: p for p in r.proposals}
        self.assertEqual(sorted(by), ["J1", "J2"])  # P2 moves J1 and J2: the human approves each
        self.assertEqual((by["J1"]["plan_id"], by["J1"]["action"], by["J1"]["status"]), ("P2", "shift", "proposed"))
        self.assertEqual(by["J1"]["forecast_ids"], ["fc-1"])
        self.assertEqual(by["J1"]["window_start"], "2026-11-22T08:00+01:00")
        self.assertEqual(len(self.saved()), 2)
        self.assertTrue(r.stub)
        self.assertEqual([x["tool_call_id"] for x in calls[2]["inputs"]], ["c2", "c3"])

    def test_the_reasoning_states_why_this_plan_and_what_happens_to_this_job(self):
        seq = iter([verdict(False, 0, [(300.0, "numbers_cited[0]")]), verdict(True, 1)])
        r, _ = self.go(TOOLS_ROUND + [resp(text=json.dumps(dict(GOOD, plan_id="P1")))] + [resp(text=json.dumps(GOOD))],
                       review=lambda *a, **k: next(seq))
        why = {p["job_id"]: p for p in r.proposals}["J1"]["reasoning"]
        for part in ("Chosen plan: P2", "P2 keeps 412.5 MW", "Rejected earlier in this run: P1 (loop 0",
                     "Optimizer plans: P1 min_margin_q10_mw 300.0", "P2 min_margin_q10_mw 412.5",
                     "This job: J1 shift by 24 h", "2026-11-22T08:00+01:00",
                     "Why not P1: rejected by the critic at loop 0"):
            self.assertIn(part, why)
        refs = {n["source_ref"] for n in {p["job_id"]: p for p in r.proposals}["J1"]["numbers_used"]}
        self.assertTrue({"plan:P2.min_margin_q10_mw", "plan:P1.min_margin_q10_mw", "plan:P2.assignments.J1.moved_h"} <= refs)

    def test_trigger_job_id_selects_assignment(self):
        r, _ = self.go(TOOLS_ROUND + [resp(text=json.dumps(GOOD))], trigger={"region": "bretagne", "job_id": "J2"})
        self.assertEqual([(p["job_id"], p["action"]) for p in r.proposals], [("J2", "shift")])

    def test_fenced_json_accepted(self):
        r, _ = self.go(TOOLS_ROUND + [resp(text="```json\n" + json.dumps(GOOD) + "\n```")])
        self.assertEqual(r.status, orch.PROPOSED)

    def test_invalid_json_one_retry_then_ok(self):
        r, calls = self.go(TOOLS_ROUND + [resp(text="P2 is best"), resp(text=json.dumps(GOOD))])
        self.assertEqual(r.status, orch.PROPOSED)
        self.assertIn("schema check", calls[3]["inputs"])

    def test_invalid_json_twice_stops(self):
        r, _ = self.go(TOOLS_ROUND + [resp(text="nope"), resp(text='{"plan_id": "P2"}')])
        self.assertEqual(r.status, orch.STOPPED)
        self.assertIn("invalid Choice JSON twice", r.reason)
        self.assertEqual(self.saved(), [])

    def test_repeated_tool_call_stops(self):
        r, _ = self.go([resp(tool_calls=[tc("forecast", {"region": "bretagne", "h": 1}, 1)]),
                        resp(tool_calls=[tc("forecast", {"h": 1, "region": "bretagne"}, 2)])])
        self.assertEqual(r.status, orch.STOPPED)
        self.assertIn("repeated identical tool call", r.reason)
        self.assertEqual(len(self.tb.history), 1)

    def test_bad_args_json_returned_as_error_not_executed(self):
        bad = resp(tool_calls=[{"id": "c9", "name": "forecast", "arguments": "{oops"}])
        r, calls = self.go([bad] + TOOLS_ROUND + [resp(text=json.dumps(GOOD))])
        self.assertEqual(r.status, orch.PROPOSED)
        self.assertIn("not valid JSON", json.loads(calls[1]["inputs"][0]["result"])["error"])

    def test_reject_then_replan_passes(self):
        seq = iter([verdict(False, 0, [(415, "numbers_cited[0] plan:P2.min_margin_q10_mw: 412.5 != 415")]),
                    verdict(True, 1)])
        r, calls = self.go(TOOLS_ROUND + [resp(text=json.dumps(GOOD)), resp(text=json.dumps(GOOD))],
                           review=lambda *a, **k: next(seq))
        self.assertEqual(r.status, orch.PROPOSED)
        self.assertEqual(r.loops, 1)
        self.assertEqual([p["status"] for p in self.saved()], ["rejected"] * 2 + ["proposed"] * 2)  # 2 jobs in P2
        self.assertIn("REJECTED", calls[3]["inputs"])

    def test_rejects_past_max_replans_asks_human(self):
        r, _ = self.go(TOOLS_ROUND + [resp(text=json.dumps(GOOD))] * 3,
                       review=lambda c, o, rb, loop, run_id: verdict(False, loop, [(1, "x")]))
        self.assertEqual(r.status, orch.NEEDS_HUMAN)
        self.assertEqual(len(r.verdicts), 3)
        self.assertEqual({p["status"] for p in self.saved()}, {"rejected"})
        self.assertEqual(len(self.saved()), 6)  # 3 rejected choices x 2 jobs of P2
        self.assertEqual(r.proposals, [])

    def test_unknown_plan_rejected_without_row_is_visible(self):
        bad = dict(GOOD, plan_id="P9")
        r, _ = self.go(TOOLS_ROUND + [resp(text=json.dumps(bad))] * 3,
                       review=lambda c, o, rb, loop, run_id: verdict(False, loop, [("P9", "plan_id")]))
        self.assertEqual(r.status, orch.NEEDS_HUMAN)
        self.assertIn("no_row", r.rejected[0])

    def test_inject_mismatch_first_loop_only_and_labelled(self):
        seen = []

        def review(c, o, rb, loop, run_id):
            seen.append(c.numbers_cited[0].value)
            return verdict(c.numbers_cited[0].value == 412.5, loop,
                           [] if c.numbers_cited[0].value == 412.5 else [(413.5, "injected")])

        r, _ = self.go(TOOLS_ROUND + [resp(text=json.dumps(GOOD))] * 2, review=review, inject=True)
        self.assertEqual(seen, [413.5, 412.5])
        self.assertTrue(r.injected_test)
        self.assertTrue(r.verdicts[0]["injected_test"])
        self.assertIn("injected test", self.saved()[0]["reasoning"])
        self.assertEqual(r.status, orch.PROPOSED)

    def test_max_steps(self):
        script = [resp(tool_calls=[tc("forecast", {"i": i}, i)]) for i in range(10)]
        r, _ = self.go(script)
        self.assertEqual((r.status, r.steps), (orch.STOPPED, 8))
        self.assertIn("max steps", r.reason)

    def test_ensure_agent_cached_by_config(self):
        s = dataclasses.replace(self.s, orchestrator_agent_id=None)
        agent = mock.Mock(id="ag-new")
        with mock.patch.object(llm, "create_agent", return_value=agent) as ca:
            a1 = orch.ensure_agent([{"type": "function", "function": {"name": "forecast"}}], s)
            a2 = orch.ensure_agent([{"type": "function", "function": {"name": "forecast"}}], s)
        self.assertEqual((a1.agent_id, a2.agent_id, ca.call_count), ("ag-new", "ag-new", 1))
        self.assertEqual(ca.call_args.kwargs["completion_args"]["temperature"], 0.0)

    def test_trigger_labels_supply_assumption(self):
        m = orch.trigger_message({"region": "bretagne", "supply_assumed_mw": 3500})
        self.assertIn("ASSUMPTION", m)


if __name__ == "__main__":
    unittest.main()
