"""ToolBox tests at its seam: call(name, args), save_proposal(p), TOOL_DEFS. Stub backends; no network."""
import dataclasses
import json
import tempfile
import unittest
from pathlib import Path

from fenetre.agents import tools
from fenetre.agents.schemas import PlanResult, Proposal
from fenetre.config import get_settings

ORIGIN = "2026-11-20T00:00:00+01:00"


class ToolBoxTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.s = dataclasses.replace(get_settings(), use_stubs=True,
                                     proposals_stub_path=str(Path(self.tmp.name) / "proposals.jsonl"),
                                     jobs_dir=str(Path(self.tmp.name) / "no-jobs-here"))
        self.tb = tools.ToolBox("run-t", settings=self.s)

    def tearDown(self):
        self.tmp.cleanup()

    def full_round(self):
        fc = self.tb.call("forecast", {"region": "bretagne", "origin": ORIGIN, "horizon_h": 168})
        jobs = self.tb.call("read_jobs", {"region": "bretagne"})
        plan = self.tb.call("plan", {"forecast_id": fc["forecast_id"], "job_ids": [j["job_id"] for j in jobs["jobs"]],
                                     "supply_assumed_mw": 3300})
        return fc, jobs, plan

    def test_stub_outputs_are_labelled_and_valid(self):
        fc, jobs, plan = self.full_round()
        self.assertTrue(fc["stub"] and jobs["stub"] and plan["stub"])
        PlanResult.from_dict(plan)  # raises if the stub breaks the contract
        self.assertLessEqual(len(plan["plans"]), 3)
        self.assertTrue(all(h["stub"] for h in self.tb.history))

    def test_outputs_keep_the_latest_result_per_tool(self):
        fc, _, plan = self.full_round()
        self.assertEqual(self.tb.outputs["forecast"], fc)
        self.assertEqual(self.tb.outputs["plan"], plan)

    def test_forecast_summary_has_citable_numbers(self):
        fc, _, _ = self.full_round()
        self.assertIsInstance(fc["summary"]["peak_q90_mw"], float)

    def test_bad_arguments_return_an_error_the_agent_can_read(self):
        out = self.tb.call("forecast", {"region": "bretagne", "origin": "not a date", "horizon_h": 168})
        self.assertIn("error", out)
        self.assertNotIn("forecast", self.tb.outputs)
        self.assertEqual(self.tb.history[-1]["error"], out["error"])

    def test_unknown_tool_is_an_error(self):
        self.assertIn("error", self.tb.call("launch_missiles", {}))

    def test_unknown_job_ids_are_reported_infeasible(self):
        fc, _, _ = self.full_round()
        plan = self.tb.call("plan", {"forecast_id": fc["forecast_id"], "job_ids": ["J1", "J404"],
                                     "supply_assumed_mw": 3300})
        self.assertEqual(plan["infeasible_jobs"], ["J404"])

    def test_backend_crash_becomes_a_visible_error(self):
        def boom(req, ctx):
            raise RuntimeError("clickhouse down")

        tb = tools.ToolBox("run-t", settings=self.s, backends={"forecast": boom})
        out = tb.call("forecast", {"region": "bretagne", "origin": ORIGIN, "horizon_h": 24})
        self.assertIn("clickhouse down", out["error"])

    def test_runbook_stub_lists_rule_ids(self):
        rb = self.tb.call("read_runbook", {})
        self.assertTrue(rb["stub"])
        self.assertTrue(rb["rule_ids"])
        for rid in rb["rule_ids"]:
            self.assertIn(rid, rb["text"])

    def test_real_job_book_file_is_used_and_not_labelled_stub(self):
        d = Path(self.tmp.name) / "jobs"
        d.mkdir()
        (d / "job_book.csv").write_text(
            "job_id,asset,mw,duration_h,earliest_start,latest_end,crew,constraints,source\n"
            "J9,line-A,150,8,2026-11-20T06:00:00+01:00,2026-11-23T18:00:00+01:00,c1,,synthetic\n", encoding="utf-8")
        tb = tools.ToolBox("run-t", settings=dataclasses.replace(self.s, jobs_dir=str(d)))
        jobs = tb.call("read_jobs", {"region": "bretagne"})
        self.assertFalse(jobs["stub"])
        self.assertEqual(jobs["jobs"][0]["job_id"], "J9")
        self.assertEqual(jobs["jobs"][0]["mw"], 150.0)

    def test_read_jobs_keeps_the_region_and_the_forecast_window(self):
        d = Path(self.tmp.name) / "jobs2"
        d.mkdir()
        head = "job_id,region,asset,asset_type,corridor,crew,mw,duration_h,scheduled_start,earliest_start,latest_end,notes,source\n"
        row = "{j},{r},a,local_unit,z,c,10,4,{s},2026-11-01T00:00:00+01:00,2026-12-30T00:00:00+01:00,,synthetic\n"
        (d / "job_book.csv").write_text(head + "".join(row.format(j=j, r=r, s=s) for j, r, s in [
            ("J1", "occitanie", "2026-11-20T11:00:00+01:00"),   # in the window
            ("J2", "occitanie", "2026-11-28T11:00:00+01:00"),   # after origin + 168 h
            ("J3", "bretagne", "2026-11-21T11:00:00+01:00"),    # other region
            ("J4", "occitanie", "2026-11-19T11:00:00+01:00")]), encoding="utf-8")  # before the origin
        tb = tools.ToolBox("run-t", settings=dataclasses.replace(self.s, jobs_dir=str(d)))
        tb.call("forecast", {"region": "occitanie", "origin": ORIGIN, "horizon_h": 168})
        jobs = tb.call("read_jobs", {"region": "Occitanie"})
        self.assertEqual([j["job_id"] for j in jobs["jobs"]], ["J1"])

    def test_save_proposal_appends_a_labelled_row(self):
        fc, _, plan = self.full_round()
        a = plan["plans"][0]["assignments"][0]
        p = Proposal(proposal_id="prop-1", run_id="run-t", forecast_ids=[fc["forecast_id"]], plan_id="P1",
                     job_id=a["job_id"], action="keep", window_start=a["start"], window_end=a["end"],
                     numbers_used=[], reasoning="test").validate()
        ack = self.tb.save_proposal(p)
        self.assertEqual(ack["proposal_id"], "prop-1")
        rows = [json.loads(x) for x in Path(self.s.proposals_stub_path).read_text().splitlines()]
        self.assertEqual(rows[0]["proposal_id"], "prop-1")
        self.assertTrue(rows[0]["stub_store"])

    def test_tool_defs_name_the_agent_tools_only(self):
        names = sorted(d["function"]["name"] for d in tools.TOOL_DEFS)
        self.assertEqual(names, ["forecast", "plan", "read_jobs", "read_runbook"])


if __name__ == "__main__":
    unittest.main()


class PortAdditionsTest(unittest.TestCase):
    """Requested jobs, the real plan backend, the ClickHouse store."""

    def setUp(self):
        import dataclasses
        import tempfile
        from fenetre.config import get_settings
        self.tmp = tempfile.TemporaryDirectory()
        self.s = dataclasses.replace(get_settings(), use_stubs=True, experiments_dir=self.tmp.name,
                                     proposals_stub_path=self.tmp.name + "/p.jsonl", jobs_dir=self.tmp.name + "/none")

    def tearDown(self):
        self.tmp.cleanup()

    def test_requested_job_is_listed_and_labelled(self):
        from fenetre.agents.tools import ToolBox
        tb = ToolBox("run-x", settings=self.s, requested_jobs=[{"job_id": "REQ-1", "mw": 100.0}])
        tb.call("forecast", {"region": "occitanie", "origin": "2026-11-20T00:00:00+01:00"})
        jobs = tb.call("read_jobs", {"region": "occitanie"})["jobs"]
        self.assertEqual(jobs[-1], {"job_id": "REQ-1", "mw": 100.0, "source": "operator request"})
        clash = ToolBox("run-y", settings=self.s, requested_jobs=[{"job_id": "J1", "mw": 1.0}])
        self.assertIn("already in the job book", clash.call("read_jobs", {"region": "occitanie"})["error"])

    def test_real_plan_backend_gets_this_runs_jobs(self):
        from unittest import mock
        from fenetre.agents import tools
        from fenetre.plan import optimizer
        seen = {}
        with mock.patch.object(optimizer, "plan", side_effect=lambda req, jobs=None: seen.update(jobs=jobs) or
                               {"plans": [], "infeasible_jobs": [], "stub": False}):
            ctx = tools.ToolContext(run_id="r", outputs={"read_jobs": {"jobs": [{"job_id": "J1"}]}}, settings=self.s)
            from fenetre.agents.schemas import PlanRequest
            tools.real_backends()["plan"](PlanRequest.from_dict({"run_id": "r", "forecast_id": "f", "job_ids": ["J1"],
                                                                 "supply_assumed_mw": 1.0}), ctx)
        self.assertEqual(seen["jobs"], [{"job_id": "J1"}])

    def test_use_stubs_0_saves_to_clickhouse(self):
        import dataclasses
        from unittest import mock
        from fenetre.agents.schemas import Proposal
        from fenetre.agents.tools import ToolBox
        from fenetre.approval import proposals
        p = Proposal.from_dict({"proposal_id": "prop-1", "run_id": "run-z", "forecast_ids": ["f"], "plan_id": "P1",
                                "job_id": "J1", "action": "keep", "window_start": "2026-11-25T11:00+01:00",
                                "window_end": "2026-11-25T17:00+01:00", "numbers_used": [], "reasoning": "r"})
        tb = ToolBox("run-z", settings=dataclasses.replace(self.s, use_stubs=False))
        with mock.patch.object(proposals, "record_proposal", return_value={"stored_in": "db.proposals"}) as rec:
            out = tb.save_proposal(p)
        rec.assert_called_once()
        self.assertFalse(out["stub_store"])
        self.assertFalse(Path(self.s.proposals_stub_path).exists())
