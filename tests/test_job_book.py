"""The committed job book obeys its own contract and is reproducible from its generator."""
import csv
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BOOK = ROOT / "jobs" / "job_book.csv"
COLUMNS = ["job_id", "region", "asset", "asset_type", "corridor", "crew", "mw", "duration_h", "scheduled_start",
           "earliest_start", "latest_end", "notes", "source"]


def rows():
    with BOOK.open(encoding="utf-8", newline="") as f:
        return list(csv.DictReader(f))


class JobBookTest(unittest.TestCase):
    def test_columns_and_size(self):
        with BOOK.open(encoding="utf-8") as f:
            self.assertEqual(f.readline().strip().split(","), COLUMNS)
        self.assertTrue(20 <= len(rows()) <= 30)

    def test_every_job_is_labelled_synthetic_and_short(self):
        for r in rows():
            self.assertEqual(r["source"], "synthetic")
            self.assertLessEqual(float(r["duration_h"]), 24)
            self.assertIn(r["asset_type"], ("local_unit", "grid_element"))

    def test_windows_are_consistent(self):
        for r in rows():
            s, e0, e1 = (datetime.fromisoformat(r[k]) for k in ("scheduled_start", "earliest_start", "latest_end"))
            self.assertEqual(s.timestamp() - e0.timestamp(), 72 * 3600)  # exactly 72 elapsed hours, clock change or not
            self.assertEqual(e1.timestamp() - s.timestamp(), (float(r["duration_h"]) + 72) * 3600)

    def test_spread_over_the_held_out_weeks_mostly_local_units_mostly_4_to_8_h(self):
        rs = rows()
        days = {datetime.fromisoformat(r["scheduled_start"]).date() for r in rs}
        self.assertGreaterEqual(min(days).isoformat(), "2026-10-15")
        self.assertLessEqual(max(days).isoformat(), "2026-12-04")
        weeks = {d.isocalendar()[1] for d in days}
        self.assertGreaterEqual(len(weeks), 7)
        self.assertGreaterEqual(sum(r["asset_type"] == "local_unit" for r in rs) / len(rs), 0.6)
        self.assertGreaterEqual(sum(4 <= float(r["duration_h"]) <= 8 for r in rs) / len(rs), 0.5)

    def test_generator_reproduces_the_committed_file(self):
        with tempfile.TemporaryDirectory() as d:
            out = Path(d) / "jb.csv"
            subprocess.run([sys.executable, str(ROOT / "jobs" / "generate_job_book.py"), "--out", str(out)], check=True)
            self.assertEqual(out.read_bytes(), BOOK.read_bytes())


if __name__ == "__main__":
    unittest.main()
