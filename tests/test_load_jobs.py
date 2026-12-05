"""load_jobs: the job book (Paris offsets, corridor, lower-case region) into ClickHouse `jobs`. Fake ClickHouse."""
import unittest
from unittest import mock

import pandas as pd

from fenetre.data import load_jobs


class LoadJobsTest(unittest.TestCase):
    def test_book_is_loaded_as_naive_utc_with_corridor(self):
        cmds, frames = [], []
        with mock.patch.object(load_jobs, "command", side_effect=lambda sql, *a: cmds.append(sql)), \
                mock.patch.object(load_jobs, "insert_df", side_effect=lambda t, df: frames.append(df)):
            n = load_jobs.load_jobs_from_csv()
        df = frames[0]
        self.assertEqual(n, len(df))
        self.assertIn("corridor", df.columns)
        self.assertTrue(any("ADD COLUMN IF NOT EXISTS corridor" in c for c in cmds))
        j01 = df[df.job_id == "J01"].iloc[0]  # 2026-10-15T10:00:00+02:00 in the book
        self.assertEqual(j01.scheduled_start, pd.Timestamp("2026-10-15 08:00:00"))
        self.assertIsNone(df.scheduled_start.dt.tz)

    def test_read_jobs_matches_region_case_insensitively(self):
        seen = {}
        row = {"job_id": "J01", "region": "occitanie", "asset": "A", "asset_type": "local_unit", "corridor": "littoral",
               "mw": 70.0, "duration_h": 6, "scheduled_start": "2026-10-15 08:00:00", "earliest_start": "x",
               "latest_end": "y", "crew": "c", "notes": "n", "source": "synthetic"}

        def q(sql, params=None, **k):
            seen["sql"] = sql
            return pd.DataFrame([row]), {}
        with mock.patch.object(load_jobs, "query_df", side_effect=q):
            jobs = load_jobs.read_jobs("Occitanie")
        self.assertIn("lower(region) = lower(", seen["sql"])
        self.assertEqual(jobs[0]["corridor"], "littoral")


if __name__ == "__main__":
    unittest.main()
