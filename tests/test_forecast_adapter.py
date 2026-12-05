"""timestral.forecast(): the entry point the ToolBox calls. Fake ClickHouse and a fake Timestral model; no network."""
import unittest
from unittest import mock

import numpy as np
import pandas as pd

from fenetre.agents.schemas import ForecastRequest, ForecastResult
from fenetre.forecast import timestral as ts


class _T:  # what Timestral returns per quantile: indexable, then .cpu().numpy()
    def __init__(self, a):
        self.a = a

    def __getitem__(self, k):
        return _T(self.a[k])

    def cpu(self):
        return self

    def numpy(self):
        return np.asarray(self.a)


class FakeForecaster:
    quantile_levels = (0.1, 0.5, 0.9)

    def forecast(self, ctx, prediction_length):
        base = 3000 + 1500 * np.sin(np.arange(prediction_length) / 24 * 2 * np.pi)  # one daily cycle
        stack = lambda off: _T(np.broadcast_to(base + off, (ctx.shape[0], 1, prediction_length)))  # noqa: E731
        out = mock.Mock(quantile_levels=self.quantile_levels, median=stack(0))
        out.quantile = lambda q: stack({0.1: -400, 0.9: 400}[q])
        return out


class ForecastAdapterTest(unittest.TestCase):
    def setUp(self):
        self.queries, self.inserts = [], []
        hist = pd.DataFrame({"ts_utc": pd.date_range("2026-08-01", periods=500, freq="h"), "val": np.full(500, 3000.0)})

        def query_df(sql, params=None, label="", note=""):
            self.queries.append((label, params))
            return hist.iloc[::-1].reset_index(drop=True), {"duration_ms": 1.0}

        self.patches = [mock.patch.object(ts, "query_df", side_effect=query_df),
                        mock.patch.object(ts, "insert_df", side_effect=lambda t, df: self.inserts.append((t, len(df)))),
                        mock.patch.object(ts, "get_forecaster", return_value=FakeForecaster())]
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in self.patches:
            p.stop()
        ts._POINTS.clear()

    def test_origin_with_offset_is_converted_to_utc_for_sql(self):
        ts.forecast(ForecastRequest.from_dict({"region": "occitanie", "series": "residual_load",
                                               "origin": "2026-11-20T00:00+01:00", "horizon_h": 48}))
        label, params = self.queries[0]
        self.assertEqual(params["origin"], "2026-11-19 23:00:00")  # not 00:00: the old code dropped the offset
        self.assertEqual(params["r"], "Occitanie")                 # job-book spelling mapped to the ClickHouse one
        self.assertEqual(params["ctx"], ts.DEFAULT_CONTEXT_H)

    def test_result_is_the_contract_plus_a_citable_summary(self):
        out = ts.forecast(ForecastRequest.from_dict({"region": "Occitanie", "series": "residual_load",
                                                     "origin": "2026-11-20T00:00+01:00", "horizon_h": 48, "context_h": 300}))
        summary = out.pop("summary")
        r = ForecastResult.from_dict(out)
        self.assertEqual((r.rows_written, r.horizon_h, r.origin, r.stub), (48, 48, "2026-11-20T00:00+01:00", False))
        self.assertEqual(r.context_h, 500)                         # rows actually used
        self.assertEqual(self.queries[0][1]["ctx"], 300)
        self.assertEqual(summary["peak_q90_mw"], 4900.0)
        self.assertLess(summary["tightest_window_start"], summary["tightest_window_end"])
        self.assertEqual(len(ts.forecast_points(r.forecast_id)), 48)  # cached for plan(); no second query
        self.assertEqual(len(self.queries), 1)
        self.assertEqual(self.inserts[0][1], 48)

    def test_tightest_window_is_the_top_decile_block_around_the_peak(self):
        pts = [{"ts": f"2026-11-20 {h:02d}:00", "q10": 0, "q50": 0, "q90": v}
               for h, v in enumerate([1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 9, 10, 9, 1, 1, 1, 1])]
        self.assertEqual(ts.tightest_window(pts), ("2026-11-20T17:00:00+00:00", "2026-11-20T20:00:00+00:00"))
        self.assertIsNone(ts.tightest_window([]))


if __name__ == "__main__":
    unittest.main()
