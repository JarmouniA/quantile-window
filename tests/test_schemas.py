import json
import unittest

from fenetre.agents.schemas import (
    Approval, Choice, CriticVerdict, ForecastRequest, ForecastResult, PlanRequest, PlanResult,
    Proposal, ValidationError,
)

PLAN_RESULT = {
    "plans": [{
        "plan_id": "P1",
        "assignments": [{"job_id": "J7", "start": "2026-11-22T02:00+01:00", "end": "2026-11-22T10:00+01:00",
                         "mw": 120.0, "moved_h": -40}],
        "min_margin_q10_mw": 812.5, "min_margin_q50_mw": 1104.0, "mwh_in_tightest_decile": 0.0,
    }],
    "infeasible_jobs": [], "stub": True,
}
CHOICE = {"plan_id": "P1", "reasons": ["highest q10 margin"],
          "numbers_cited": [{"value": 812.5, "unit": "MW", "source_ref": "plan:P1.min_margin_q10_mw"}]}
PROPOSAL = {
    "proposal_id": "prop-1", "run_id": "run-1", "forecast_ids": ["fc-1"], "plan_id": "P1", "job_id": "J7",
    "action": "shift", "window_start": "2026-11-22T02:00+01:00", "window_end": "2026-11-22T10:00+01:00",
    "numbers_used": CHOICE["numbers_cited"], "reasoning": "r",
}


class RoundTrip(unittest.TestCase):
    def test_all_contracts_round_trip(self):
        cases = [
            (ForecastRequest, {"region": "bretagne", "series": "residual_load", "origin": "2026-11-20T00:00+01:00",
                               "horizon_h": 168, "covariates": "calendar"}),
            (ForecastResult, {"forecast_id": "fc-1", "run_id": "run-1", "region": "bretagne",
                              "series": "residual_load", "origin": "2026-11-20T00:00+01:00", "horizon_h": 168,
                              "quantiles": [0.1, 0.5, 0.9], "rows_written": 504, "model": "timestral",
                              "model_size": "", "latency_ms": 900, "stub": True}),
            (PlanRequest, {"run_id": "run-1", "forecast_id": "fc-1", "job_ids": ["J7"], "supply_assumed_mw": 4000.0,
                           "flex_h": 72, "max_concurrent": 3, "min_notice_h": 48}),
            (PlanResult, PLAN_RESULT),
            (Choice, CHOICE),
            (CriticVerdict, {"pass": False, "mismatches": [{"value": 900, "where": "reasons[0]"}],
                             "runbook_flags": [{"rule_id": "R2", "text": "t"}], "loop": 1}),
            (Proposal, PROPOSAL),
            (Approval, {"proposal_id": "prop-1", "approver": "A. Engineer", "decision": "approve",
                        "reason": "", "at": "2026-12-05T14:00:00+01:00"}),
        ]
        for cls, d in cases:
            with self.subTest(cls=cls.__name__):
                out = cls.from_dict(json.loads(json.dumps(d))).to_dict()
                for k, v in d.items():
                    self.assertEqual(out[k], v)

    def test_pass_alias(self):
        v = CriticVerdict.from_dict({"pass": True, "mismatches": [], "runbook_flags": [], "loop": 0})
        self.assertTrue(v.passed)
        self.assertIn("pass", v.to_dict())


class Rejects(unittest.TestCase):
    def bad(self, cls, d, needle):
        with self.assertRaises(ValidationError) as cm:
            cls.from_dict(d)
        self.assertIn(needle, str(cm.exception))

    def test_unknown_and_missing_keys(self):
        self.bad(Choice, {**CHOICE, "extra": 1}, "unknown keys")
        self.bad(Choice, {"plan_id": "P1", "reasons": ["x"]}, "numbers_cited: missing")

    def test_naive_origin(self):
        self.bad(ForecastRequest, {"region": "b", "series": "residual_load", "origin": "2026-11-20T00:00",
                                   "horizon_h": 24}, "UTC offset")

    def test_horizon_bounds(self):
        self.bad(ForecastRequest, {"region": "b", "series": "residual_load", "origin": "2026-11-20T00:00+01:00",
                                   "horizon_h": 169}, "horizon_h")

    def test_number_as_prose(self):
        c = json.loads(json.dumps(CHOICE))
        c["numbers_cited"][0]["value"] = "812.5"
        self.bad(Choice, c, "expected number")

    def test_bad_source_ref(self):
        c = json.loads(json.dumps(CHOICE))
        c["numbers_cited"][0]["source_ref"] = "P1.min_margin_q10_mw"
        self.bad(Choice, c, "source_ref")

    def test_approved_needs_who_and_when(self):
        self.bad(Proposal, {**PROPOSAL, "status": "approved"}, "approver")

    def test_pass_with_flags(self):
        self.bad(CriticVerdict, {"pass": True, "mismatches": [], "runbook_flags": [{"rule_id": "R1", "text": "t"}],
                                 "loop": 0}, "cannot pass")

    def test_job_over_24h(self):
        d = json.loads(json.dumps(PLAN_RESULT))
        d["plans"][0]["assignments"][0]["end"] = "2026-11-23T10:00+01:00"
        self.bad(PlanResult, d, "24 h")

    def test_bool_is_not_number(self):
        c = json.loads(json.dumps(CHOICE))
        c["numbers_cited"][0]["value"] = True
        self.bad(Choice, c, "expected number")


if __name__ == "__main__":
    unittest.main()


class PortAdditions(unittest.TestCase):
    """context_h and PlanResult.habit."""

    def test_context_h_optional_and_bounded(self):
        base = {"region": "Occitanie", "series": "residual_load", "origin": "2026-11-20T00:00+01:00", "horizon_h": 168}
        self.assertIsNone(ForecastRequest.from_dict(base).context_h)
        self.assertEqual(ForecastRequest.from_dict({**base, "context_h": 2160}).context_h, 2160)
        with self.assertRaises(ValidationError):
            ForecastRequest.from_dict({**base, "context_h": 40000})

    def test_habit_round_trips_and_is_validated(self):
        habit = dict(PLAN_RESULT["plans"][0], plan_id="habit")
        r = PlanResult.from_dict({**PLAN_RESULT, "habit": habit})
        self.assertEqual(r.to_dict()["habit"]["plan_id"], "habit")
        self.assertIsNone(PlanResult.from_dict(PLAN_RESULT).habit)
        with self.assertRaises(ValidationError):
            PlanResult.from_dict({**PLAN_RESULT, "habit": {**habit, "min_margin_q10_mw": "high"}})
