"""optimizer.plan(): the multi-job optimizer on a toy week. No ClickHouse, no model."""
import unittest
from datetime import datetime, timedelta, timezone

from fenetre.agents import critic, runbook
from fenetre.agents.schemas import PlanRequest, PlanResult
from fenetre.plan import optimizer as opt

T0 = datetime(2026, 11, 23, 0, 0, tzinfo=timezone.utc)  # Monday 01:00 Paris
SUPPLY = 8000.0


def points(n=168, evening_day=None, evening_mw=7000.0, base=4000.0):
    """Flat residual load, except evenings (17:00-21:00 UTC) at 5000 MW, and one very tight evening."""
    out = []
    for h in range(n):
        t = T0 + timedelta(hours=h)
        q90 = base + (1000.0 if 17 <= t.hour < 21 else 0.0)
        if evening_day is not None and t.date() == (T0 + timedelta(days=evening_day)).date() and 16 <= t.hour < 21:
            q90 = evening_mw
        out.append({"ts": t.strftime("%Y-%m-%d %H:%M"), "q10": q90 - 800, "q50": q90 - 400, "q90": q90})
    return out


def job(jid, start_utc, dur=4, mw=100.0, **kw):
    s = T0 + timedelta(hours=start_utc)
    return {"job_id": jid, "asset": kw.get("asset", f"A-{jid}"), "corridor": kw.get("corridor", f"Z-{jid}"),
            "crew": kw.get("crew", f"C-{jid}"), "mw": mw, "duration_h": dur, "scheduled_start": s.isoformat(),
            "earliest_start": (s - timedelta(hours=72)).isoformat(),
            "latest_end": (s + timedelta(hours=72 + dur)).isoformat()}


def req(ids, **kw):
    return PlanRequest.from_dict({"run_id": "run-o", "forecast_id": "fc-o", "job_ids": ids, "supply_assumed_mw": SUPPLY, **kw})


def run(jobs, pts, **kw):
    return PlanResult.from_dict(opt.plan(req([j["job_id"] for j in jobs], **kw), jobs=jobs, forecast_points=pts,
                                         persist_margin=False))


class ToyWeek(unittest.TestCase):
    def test_build_plan_check_job_moves_out_of_the_tight_evening(self):
        # A job scheduled into the one tight evening (Thu 16:00 UTC) must move out of it.
        pts = points(evening_day=3)
        r = run([job("J7", 3 * 24 + 15, dur=4)], pts)
        a = r.plans[0].assignments[0]
        start = datetime.fromisoformat(a.start).astimezone(timezone.utc)
        self.assertNotEqual(a.moved_h, 0)
        self.assertFalse(start.date() == (T0 + timedelta(days=3)).date() and 12 <= start.hour < 21)
        self.assertGreater(r.plans[0].min_margin_q10_mw, r.habit.min_margin_q10_mw)  # better than the habit

    def test_three_distinct_plans_best_first_and_habit_for_comparison(self):
        r = run([job("J1", 60), job("J2", 84, mw=50.0)], points(evening_day=3))
        self.assertEqual([p.plan_id for p in r.plans], ["P1", "P2", "P3"])
        keys = {tuple((a.job_id, a.start) for a in p.assignments) for p in r.plans}
        self.assertEqual(len(keys), 3)
        self.assertGreaterEqual(r.plans[0].min_margin_q10_mw, max(p.min_margin_q10_mw for p in r.plans[1:]))
        self.assertEqual(r.habit.plan_id, "habit")
        self.assertEqual(r.infeasible_jobs, [])

    def test_hard_rules_hold_in_every_plan(self):
        # Same asset and same crew: never at the same time; at most 1 at once; moves need 48 h notice; day shift.
        jobs = [job("J1", 58, asset="U1"), job("J2", 58, asset="U1"), job("J3", 59, crew="C-J1")]
        r = run(jobs, points(evening_day=2), max_concurrent=1)
        self.assertEqual(r.infeasible_jobs, [])
        self.assertTrue(all(len(p.assignments) == 3 for p in r.plans))  # every job placed, so the check is real
        with open("jobs/runbook.md", encoding="utf-8") as f:
            rb = runbook.parse(f.read())
        outputs = {"forecast": {"origin": T0.isoformat(), "summary": {}},
                   "read_jobs": {"jobs": jobs}, "plan": r.to_dict()}
        for p in r.plans:
            facts = critic.rule_facts(p.plan_id, outputs)
            flags = [f.to_dict() for rule in rb for f in runbook.evaluate(rule, facts)]
            self.assertEqual(flags, [], p.plan_id)

    def test_unknown_and_unplaceable_jobs_are_reported(self):
        late = job("J9", 400)  # scheduled outside the 168 h horizon, window too
        r = PlanResult.from_dict(opt.plan(req(["J1", "J9", "J404"]), jobs=[job("J1", 60), late], forecast_points=points(),
                                          persist_margin=False))
        self.assertEqual(sorted(r.infeasible_jobs), ["J404", "J9"])
        self.assertTrue(all(a.job_id == "J1" for p in r.plans for a in p.assignments))

    def test_assignments_are_paris_time_and_moved_h_is_signed_hours(self):
        r = run([job("J1", 60)], points(evening_day=None))
        a = r.plans[0].assignments[0]
        self.assertTrue(a.start.endswith("+01:00"))
        sched = T0 + timedelta(hours=60)
        self.assertEqual(datetime.fromisoformat(a.start) - sched, timedelta(hours=a.moved_h))

    def test_p1_margins_written_to_margin_index_and_a_failed_write_is_only_logged(self):
        from unittest import mock
        rows = []
        with mock.patch.object(opt, "insert_df", side_effect=lambda t, df: rows.append((t, df))):
            r = PlanResult.from_dict(opt.plan(req(["J1"]), jobs=[job("J1", 60)], forecast_points=points()))
        table, df = rows[0]
        self.assertTrue(table.endswith(".margin_index"))
        self.assertEqual(len(df), 168)
        self.assertEqual(df.jobs_mw.sum(), 100.0 * 4)
        self.assertEqual(df[df.jobs_mw > 0].margin_q10.min(), r.plans[0].min_margin_q10_mw)
        with mock.patch.object(opt, "insert_df", side_effect=RuntimeError("down")), self.assertLogs("fenetre.optimizer"):
            opt.plan(req(["J1"]), jobs=[job("J1", 60)], forecast_points=points())

    def test_window_stats_for_the_ui(self):
        pts = points(evening_day=3)
        w = opt.window_stats(pts, (T0 + timedelta(hours=88)).isoformat(), (T0 + timedelta(hours=92)).isoformat())
        self.assertEqual((w["start_idx"], w["end_idx"], w["peak_q90_mw"], w["peak_q90_gw"]), (88, 92, 7000.0, 7.0))
        self.assertEqual(w["window_start"], "2026-11-26 16:00")


if __name__ == "__main__":
    unittest.main()
