"""approval/proposals.py: an agent Proposal becomes a `proposals` row approve.py can read. Fake ClickHouse."""
import unittest
from datetime import datetime
from unittest import mock

from fenetre.agents.schemas import Proposal
from fenetre.approval import proposals as store
from fenetre.forecast import timestral

PTS = [{"ts": f"2026-11-25 {h:02d}:00", "q10": 3000.0, "q50": 3500.0 + h, "q90": 4000.0 + h} for h in range(24)]
OUTPUTS = {
    "forecast": {"forecast_id": "fc-1", "origin": "2026-11-25T00:00+00:00"},
    "read_jobs": {"jobs": [{"job_id": "J7", "region": "occitanie", "asset": "OCC-HYD-04", "mw": 150.0, "duration_h": 6.0,
                            "scheduled_start": "2026-11-29T12:00:00+01:00"}]},
    "plan": {"plans": [{"plan_id": "P1", "min_margin_q10_mw": 3900.0, "min_margin_q50_mw": 4300.0,
                        "mwh_in_tightest_decile": 0.0, "assignments": []}]},
}


def proposal(status="proposed", reasoning="Chosen plan: P1."):
    return Proposal.from_dict({"proposal_id": "prop-run-1-L0-J7", "run_id": "run-1", "forecast_ids": ["fc-1"], "plan_id": "P1",
                               "job_id": "J7", "action": "shift", "window_start": "2026-11-25T11:00+01:00",
                               "window_end": "2026-11-25T17:00+01:00", "numbers_used": [
                                   {"value": 3900.0, "unit": "MW", "source_ref": "plan:P1.min_margin_q10_mw"}],
                               "reasoning": reasoning, "status": status})


class StoreTest(unittest.TestCase):
    def setUp(self):
        timestral.register_points("fc-1", PTS)

    def tearDown(self):
        timestral._POINTS.clear()

    def test_row_has_every_column_from_tool_outputs(self):
        rows = []
        with mock.patch.object(store, "insert_df", side_effect=lambda t, df: rows.append((t, df.to_dict("records")[0]))):
            out = store.record_proposal(proposal(), OUTPUTS)
        table, row = rows[0]
        self.assertEqual(table, out["stored_in"])
        self.assertTrue(table.endswith(".proposals"))
        self.assertEqual((row["region"], row["asset"], row["mw"], row["duration_h"]), ("Occitanie", "OCC-HYD-04", 150.0, 6))
        self.assertEqual((row["margin_q10_mw"], row["margin_q50_mw"]), (3900.0, 4300.0))
        self.assertEqual(row["window_start"], datetime(2026, 11, 25, 10, 0))   # UTC, naive: the table's convention
        self.assertEqual(row["original_start"], datetime(2026, 11, 29, 11, 0))
        self.assertEqual((row["peak_q50_mw"], row["peak_q90_mw"]), (3515.0, 4015.0))  # hours 10..15 UTC
        self.assertEqual((row["critic_pass"], row["status"], row["approver"]), (1, "proposed", ""))

    def test_rejected_row_carries_the_critic_note(self):
        row = store.proposal_row(proposal("rejected", "[rejected by critic: R4 on J7]\nChosen plan: P1."), OUTPUTS)
        self.assertEqual((row["critic_pass"], row["critic_summary"]), (0, "rejected by critic: R4 on J7"))

    def test_unknown_plan_or_job_raises(self):
        with self.assertRaises(KeyError):
            store.proposal_row(proposal(), {**OUTPUTS, "plan": {"plans": []}})


if __name__ == "__main__":
    unittest.main()
