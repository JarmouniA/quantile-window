"""The web UI's run end to end: real ToolBox, optimizer, critic, runbook and proposal row shaping; scripted Mistral
agent, fake Timestral batch, fake ClickHouse, Langfuse off. No network."""
import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from unittest import mock

from fenetre import config, llm
from fenetre.agents import pipeline
from fenetre.approval import proposals
from fenetre.forecast import timestral

ORIGIN = datetime(2026, 12, 5, 13, 0, tzinfo=timezone.utc)


def bundle(origin="", horizon_h=168, run_id=""):
    pts = []
    for h in range(horizon_h):
        t = ORIGIN + timedelta(hours=h)
        q90 = 5200.0 if 16 <= t.hour < 20 else 4200.0          # evenings are tight
        if t.date() == datetime(2026, 12, 8).date() and 10 <= t.hour < 14:
            q90 = 7600.0                                         # the habit's midday is cloudy: tighter still
        pts.append({"ts": t.strftime("%Y-%m-%d %H:%M"), "q10": q90 - 900, "q50": q90 - 450, "q90": q90})
    series = {k: {"forecast_id": f"FC-{k[:3].upper()}-1", "points": pts} for k in ("residual_load", "consumption", "wind", "solar")}
    timestral.register_points("FC-RES-1", pts)
    return {"run_id": run_id, "region": "Occitanie", "origin": ORIGIN.strftime("%Y-%m-%d %H:%M"), "horizon_h": horizon_h,
            "context_h": 2160, "latency_ms": 1234.5, "sql_ms": 3.0, "series": series,
            "forecast_ids": {k: v["forecast_id"] for k, v in series.items()}}


def resp(text=None, calls=()):
    tcs = [{"id": f"c{i}", "name": n, "arguments": json.dumps(a)} for i, (n, a) in enumerate(calls)]
    return llm.LLMResult(raw=None, output=None, text=text, tool_calls=tcs, usage={"prompt_tokens": 1000, "completion_tokens": 100,
                         "total_tokens": 1100}, stop_reason=None, latency_ms=5, model="mistral-large-test", attempts=1,
                         conversation_id="conv-1")


class Agent:
    """Scripted orchestrator: forecast, read_jobs, plan, then cites the plan's real numbers (or a wrong one)."""

    def __init__(self, wrong=False):
        self.n, self.plan, self.wrong = 0, None, wrong

    def __call__(self, **kw):
        self.n += 1
        for item in kw.get("inputs") if isinstance(kw.get("inputs"), list) else []:
            out = json.loads(item["result"])
            if "plans" in out:
                self.plan = out
        trig = "2026-12-05T13:00:00+00:00"
        if self.n == 1:
            return resp(calls=[("forecast", {"region": "Occitanie", "origin": trig, "horizon_h": 168})])
        if self.n == 2:
            return resp(calls=[("read_jobs", {"region": "Occitanie"})])
        if self.n == 3:
            return resp(calls=[("plan", {"forecast_id": "FC-RES-1", "job_ids": ["REQ-J02"], "supply_assumed_mw": 8505.0})])
        p1, habit = self.plan["plans"][0]["min_margin_q10_mw"], self.plan["habit"]["min_margin_q10_mw"]
        value = p1 + 500 if self.wrong else p1
        return resp(text=json.dumps({"plan_id": "P1", "reasons": [f"P1 keeps {value} MW of worst-case margin, against {habit} MW at the usual midday slot."],
                                     "numbers_cited": [{"value": value, "unit": "MW", "source_ref": "plan:P1.min_margin_q10_mw"},
                                                       {"value": habit, "unit": "MW", "source_ref": "plan:habit.min_margin_q10_mw"}]}))


class PipelineTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        s = config.get_settings()
        self.rows, self.agent_rows, self.events, self.margins = [], [], [], []
        self.patches = [
            mock.patch.object(config, "_cached", s.__class__(**{**s.__dict__, "experiments_dir": self.tmp.name,
                                                                 "orchestrator_agent_id": "ag-1", "langfuse_public_key": None})),
            mock.patch.object(llm, "_langfuse", None),
            mock.patch.object(pipeline, "_bundle", side_effect=bundle),
            mock.patch.object(pipeline, "_weather", return_value={"temp_c": 9.0, "wind_100m_ms": 6.0, "cloud_cover_pct": 80}),
            mock.patch.object(pipeline, "insert_df", side_effect=lambda t, df: self.agent_rows.append(df.to_dict("records")[0])),
            mock.patch.object(proposals, "insert_df", side_effect=lambda t, df: self.rows.append(df.to_dict("records")[0])),
            mock.patch("fenetre.plan.optimizer.insert_df", side_effect=lambda t, df: self.margins.append(len(df))),
        ]
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in self.patches:
            p.stop()
        timestral._POINTS.clear()
        self.tmp.cleanup()

    def go(self, agent, **kw):
        with mock.patch.object(llm, "conversation_start", side_effect=agent), \
                mock.patch.object(llm, "conversation_append", side_effect=agent):
            return pipeline.run_planning_pipeline(asset="OCC-HYD-04", mw=100.0, duration_h=4, horizon_h=168, job_id="J02",
                                                  emit=lambda ev, d: self.events.append((ev, d)), **kw)

    def test_grounded_choice_becomes_a_clickhouse_proposal_and_a_page_result(self):
        r = self.go(Agent())
        self.assertEqual(r["status"], "proposed")
        plan = r["recommended_plan"]
        self.assertEqual(plan["plan_id"], "P1")
        self.assertNotEqual(plan["moved_h"], 0)                     # moved away from the cloudy midday habit
        self.assertGreater(r["optimizer"]["headroom_gain_vs_midday_mw"], 0)
        for k in ("window_start", "window_end", "peak_q50_gw", "peak_q90_gw", "start_idx", "end_idx", "min_margin_q10_mw"):
            self.assertIn(k, plan)
        self.assertEqual(r["critic_history"][-1]["passed"], True)
        self.assertEqual(r["grounding_pass_rate"], 1.0)
        # conversation_start/append are patched above the wrapper, so no tokens are counted here (test_llm_cost.py
        # covers counting); the page still gets the fields, labelled as an estimate
        self.assertIn("estimate", r["cost_source"])
        self.assertIn("cost_usd", r)
        self.assertEqual(len(self.rows), 1)                          # the requested job's row, in `proposals`
        row = self.rows[0]
        self.assertEqual((row["proposal_id"], row["job_id"], row["status"], row["asset"]),
                         (r["proposal_id"], "REQ-J02", "proposed", "OCC-HYD-04"))
        self.assertEqual(self.agent_rows[0]["proposal_id"], r["proposal_id"])
        self.assertEqual(self.margins, [168])                       # P1's hourly margins in `margin_index`
        steps = {d["step"] for ev, d in self.events if ev == "agent"}
        self.assertEqual(steps, {"orchestrator", "forecaster", "risk", "planner", "critic"})

    def test_injected_mismatch_is_caught_then_replanned(self):
        r = self.go(Agent(), inject_mismatch=True)
        self.assertEqual([c["passed"] for c in r["critic_history"]], [False, True])
        self.assertTrue(r["critic_history"][0]["injected_test"])
        self.assertEqual([x["status"] for x in self.rows], ["rejected", "proposed"])

    def test_no_proposal_raises_with_the_reason(self):
        with self.assertRaises(pipeline.PipelineStopped) as cm:
            self.go(Agent(wrong=True))
        self.assertIn("needs_human", str(cm.exception))
        self.assertEqual({x["status"] for x in self.rows}, {"rejected"})
        self.assertEqual(self.agent_rows[0]["critic_pass"], 0)

    def test_habit_slot_leaves_48h_notice_at_noon_paris(self):
        self.assertEqual(pipeline.habit_slot(ORIGIN).isoformat(), "2026-12-08T12:00:00+01:00")


if __name__ == "__main__":
    unittest.main()
