"""Statistical Baselines & Pinball/Coverage Metrics for Occitanie Backtest.

Baselines:
  - calendar_8w:    weekday x hour mean + empirical q10/q90 over previous 8 weeks (MAIN baseline to beat!)
  - calendar_52w:   weekday x hour mean + empirical q10/q90 over previous 52 weeks
  - seasonal_naive: value(t - 168h)
  - oracle:         actual values (decision ceiling only)

Metrics (NO percentage errors because Occitanie residual load crosses zero!):
  - pinball loss at q10, q50, q90 (and mean pinball)
  - q10–q90 empirical coverage % (nominal 80%)
  - MAE (MW)
"""

from __future__ import annotations

import numpy as np
import pandas as pd


def pinball_loss(y_true: np.ndarray, y_pred: np.ndarray, q: float) -> float:
    diff = y_true - y_pred
    return float(np.mean(np.maximum(q * diff, (q - 1.0) * diff)))


def forecast_metrics(actual: np.ndarray, q10: np.ndarray, q50: np.ndarray, q90: np.ndarray) -> dict[str, float]:
    p10 = pinball_loss(actual, q10, 0.10)
    p50 = pinball_loss(actual, q50, 0.50)
    p90 = pinball_loss(actual, q90, 0.90)
    mae = float(np.mean(np.abs(actual - q50)))
    cov = float(np.mean((actual >= q10) & (actual <= q90)) * 100.0)
    return {
        "mae_mw": round(mae, 1),
        "pinball_q10": round(p10, 1),
        "pinball_q50": round(p50, 1),
        "pinball_q90": round(p90, 1),
        "mean_pinball": round((p10 + p50 + p90) / 3.0, 1),
        "coverage_pct": round(cov, 1),
    }


def calendar_baseline(
    hist_df: pd.DataFrame,
    target_hours: pd.DatetimeIndex,
    weeks: int = 8,
    col: str = "residual_load",
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """For each (weekday, hour), compute empirical q10, mean (q50), and q90 over last `weeks` weeks."""
    end_ts = hist_df["ts_utc"].max()
    win = hist_df[hist_df["ts_utc"] > (end_ts - pd.Timedelta(weeks=weeks))].copy()
    win["dow"] = win["ts_utc"].dt.dayofweek
    win["hr"] = win["ts_utc"].dt.hour

    grouped = win.groupby(["dow", "hr"])[col]
    stats_q10 = grouped.quantile(0.10).to_dict()
    stats_q50 = grouped.mean().to_dict()
    stats_q90 = grouped.quantile(0.90).to_dict()
    fallback_q10 = float(win[col].quantile(0.10))
    fallback_q50 = float(win[col].mean())
    fallback_q90 = float(win[col].quantile(0.90))

    q10_arr, q50_arr, q90_arr = [], [], []
    for ts in target_hours:
        key = (int(ts.dayofweek), int(ts.hour))
        vals = sorted(
            [
                float(stats_q10.get(key, fallback_q10)),
                float(stats_q50.get(key, fallback_q50)),
                float(stats_q90.get(key, fallback_q90)),
            ]
        )
        q10_arr.append(vals[0])
        q50_arr.append(vals[1])
        q90_arr.append(vals[2])
    return np.array(q10_arr, dtype=np.float32), np.array(q50_arr, dtype=np.float32), np.array(q90_arr, dtype=np.float32)


def seasonal_naive_baseline(
    hist_df: pd.DataFrame,
    horizon_h: int = 168,
    col: str = "residual_load",
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Repeat value(t - 168h) with empirical 8w residual spread for bands."""
    vals = hist_df[col].to_numpy(dtype=np.float32)
    last_week = vals[-168:] if len(vals) >= 168 else vals
    q50 = np.resize(last_week, horizon_h).astype(np.float32)
    spread = float(np.std(vals[-336:] - vals[-504:-168])) * 1.28 if len(vals) >= 504 else 450.0
    return q50 - spread, q50, q50 + spread
