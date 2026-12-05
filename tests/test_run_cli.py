"""The CLI seam, end to end: `python -m fenetre.agents.run` with the real job book, ToolBox, critic and orchestrator.
Only Mistral's answers are scripted (both agents share one script, in call order). No network, Langfuse off."""
import contextlib
import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from fenetre import config, llm
from fenetre.agents import run

ORIGIN = "2026-11-23T00:00:00+01:00"  # the week of the habit cluster (J18-J23)


def resp(text=None, calls=()):
    tcs = [{"id": f"c{i}", "name": n, "arguments": json.dumps(a)} for i, (n, a) in enumerate(calls)]
    return llm.LLMResult(raw=None, output=None, text=text, tool_calls=tcs, usage=None, stop_reason=None,
                         latency_ms=1, model="scripted", attempts=1, conversation_id="conv-1")


def choice(plan_id, value):
    return resp(text=json.dumps({"plan_id": plan_id, "reasons": [f"{plan_id} keeps {value} MW of worst-case margin."],
                                 "numbers_cited": [{"value": value, "unit": "MW",
                                                    "source_ref": f"plan:{plan_id}.min_margin_q10_mw"}]}))


TOOLS = [
    resp(calls=[("forecast", {"region": "occitanie", "origin": ORIGIN, "horizon_h": 168})]),
    resp(calls=[("read_jobs", {"region": "occitanie"})]),
    resp(calls=[("plan", {"forecast_id": "stub-fc-run-cli-occitanie-residual_load",
                          "job_ids": ["J18", "J19", "J20", "J21", "J22", "J23"], "supply_assumed_mw": 5000})]),
]


class RunCliTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        env = {"USE_STUBS": "1", "EXPERIMENTS_DIR": self.tmp.name, "JOBS_DIR": "",
               "PROPOSALS_STUB_PATH": str(Path(self.tmp.name) / "proposals.jsonl"),
               "MISTRAL_ORCHESTRATOR_AGENT_ID": "ag-orch", "MISTRAL_CRITIC_AGENT_ID": "ag-critic",
               "LANGFUSE_PUBLIC_KEY": "", "LANGFUSE_SECRET_KEY": ""}
        self.env = mock.patch.dict(os.environ, env)
        self.env.start()
        config.get_settings(reload=True)

    def tearDown(self):
        self.env.stop()
        config.get_settings(reload=True)
        self.tmp.cleanup()

    def cli(self, script, *extra):
        it = iter(script)
        out = io.StringIO()
        with mock.patch.object(llm, "conversation_start", side_effect=lambda **kw: next(it)), \
                mock.patch.object(llm, "conversation_append", side_effect=lambda **kw: next(it)), \
                mock.patch.object(llm, "_langfuse", None), contextlib.redirect_stdout(out), \
                contextlib.redirect_stderr(io.StringIO()):
            code = run.main(["--region", "occitanie", "--origin", ORIGIN, "--supply-mw", "5000",
                             "--run-id", "run-cli", *extra])
        return code, out.getvalue()

    def proposals(self):
        p = Path(self.tmp.name) / "proposals.jsonl"
        return [json.loads(x) for x in p.read_text().splitlines()] if p.exists() else []

    def test_rule_break_is_rejected_then_the_clean_plan_is_proposed(self):
        code, out = self.cli(TOOLS + [choice("P2", 412.5), choice("P3", 380.0)])  # rules decided in code: no LLM critic call
        self.assertEqual(code, 0, out)
        self.assertIn("STUB DATA", out)
        rows = self.proposals()
        self.assertEqual({p["status"] for p in rows if p["plan_id"] == "P2"}, {"rejected"})
        proposed = [p for p in rows if p["status"] == "proposed"]
        self.assertEqual(sorted(p["job_id"] for p in proposed), ["J18", "J19", "J20", "J21", "J22", "J23"])
        self.assertTrue(all(p["plan_id"] == "P3" for p in proposed))

    def test_three_rejections_stop_and_ask_a_human(self):
        code, out = self.cli(TOOLS + [choice("P1", 300.0)] * 3)  # the habit plan breaks R2/R3 every time
        self.assertEqual(code, 2, out)
        self.assertIn("A human must decide", out)
        self.assertNotIn("proposed", [p["status"] for p in self.proposals()])

    def test_injected_mismatch_is_labelled_and_caught(self):
        code, out = self.cli(TOOLS + [choice("P3", 380.0), choice("P3", 380.0)], "--inject-mismatch")
        self.assertEqual(code, 0, out)
        self.assertIn("INJECTED TEST", out)
        self.assertIn("REJECT [injected test]", out)

    def test_invented_number_never_reaches_a_proposal(self):
        code, out = self.cli(TOOLS + [choice("P3", 999.0), choice("P3", 999.0), choice("P3", 999.0)])
        self.assertEqual(code, 2, out)
        self.assertEqual({p["status"] for p in self.proposals()}, {"rejected"})


if __name__ == "__main__":
    unittest.main()
