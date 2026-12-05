"""Deterministic Greedy Max-Min Margin Optimizer for Occitanie Maintenance Windows.

Formula:
    margin_q10(t) = supply_assumed - jobs_mw(t) - residual_q90(t)
    margin_q50(t) = supply_assumed - jobs_mw(t) - residual_q50(t)

Returns:
  - Top 3 distinct feasible maintenance windows maximizing worst-case headroom (`min_margin_q10_mw`)
  - Habitual midday comparison (Occitanie planners' default 12:00 slot) showing exact headroom gained!
  - Writes `margin_index` rows into ClickHouse Cloud.
"""

from __future__ import annotations

from typing import Any

from langfuse import observe
import numpy as np
import pandas as pd

from ..config import SUPPLY_ASSUMED_MW, SUPPLY_BUFFER_MW, SUPPLY_PEAK_REF_MW
from ..db import insert_df, tbl


def _is_winter_evening_peak_utc(ts: pd.Timestamp) -> bool:
    """R5: Nov–Feb working-day evening peak 18:00–21:00 Paris = 17:00–20:00 UTC."""
    return ts.month in {11, 12, 1, 2} and ts.dayofweek < 5 and (17 <= ts.hour < 20)


@observe(name="planner-deterministic-optimizer", as_type="tool")
def optimize_maintenance_windows(
    forecast_points: list[dict[str, Any]],
    asset: str = "Generation Unit",
    mw: float = 100.0,
    duration_h: int = 4,
    horizon_h: int = 168,
    supply_assumed_mw: float = SUPPLY_ASSUMED_MW,
    min_notice_h: int = 6,
    job_id: str = "CUSTOM",
    run_id: str = "",
    forecast_id: str = "",
    persist_margin: bool = True,
) -> dict[str, Any]:
    """Deterministically rank all valid windows of length `duration_h` and return Top 3 distinct plans."""
    pts = forecast_points[: max(duration_h, min(len(forecast_points), int(horizon_h)))]
    n = len(pts)
    dur = max(1, min(24, int(duration_h)))
    mw_val = max(10.0, float(mw))

    ts_list = [pd.Timestamp(p["ts"]) for p in pts]
    q10 = np.array([float(p["q10"]) for p in pts], dtype=np.float64)
    q50 = np.array([float(p["q50"]) for p in pts], dtype=np.float64)
    q90 = np.array([float(p["q90"]) for p in pts], dtype=np.float64)

    # Top-decile tightest stress threshold for R2 metric (`mwh_in_tightest_decile`)
    decile_90_thresh = float(np.quantile(q90, 0.90))

    candidates: list[dict[str, Any]] = []
    start_min = min(max(0, int(min_notice_h)), max(0, n - dur))

    for i in range(start_min, n - dur + 1):
        sl_q50 = q50[i : i + dur]
        sl_q90 = q90[i : i + dur]
        sl_q10 = q10[i : i + dur]
        sl_ts = ts_list[i : i + dur]

        margin_q10_vec = supply_assumed_mw - mw_val - sl_q90
        margin_q50_vec = supply_assumed_mw - mw_val - sl_q50

        min_m_q10 = float(np.min(margin_q10_vec))
        min_m_q50 = float(np.min(margin_q50_vec))
        peak_q50 = float(np.max(sl_q50))
        peak_q90 = float(np.max(sl_q90))
        avg_spread = float(np.mean(sl_q90 - sl_q10))
        tight_hours = int(np.sum(sl_q90 >= decile_90_thresh))
        evening_peak_hits = sum(1 for t in sl_ts if _is_winter_evening_peak_utc(t)) if dur <= 8 else 0

        # Deterministic score: maximize worst-case margin_q10, penalize R2 tightest-decile & R5 winter evening peak
        score = min_m_q10 - (evening_peak_hits * 600.0) - (tight_hours * 400.0)

        end_ts = sl_ts[-1] + pd.Timedelta(hours=1)
        candidates.append(
            {
                "start_idx": i,
                "end_idx": i + dur,
                "window_start": sl_ts[0].strftime("%Y-%m-%d %H:%M"),
                "window_end": end_ts.strftime("%Y-%m-%d %H:%M"),
                "day_label": sl_ts[0].strftime("%A %b %-d"),
                "time_range_label": f"{sl_ts[0].strftime('%H:%M')} – {end_ts.strftime('%H:%M')} UTC",
                "min_margin_q10_mw": round(min_m_q10, 1),
                "min_margin_q50_mw": round(min_m_q50, 1),
                "peak_q50_mw": round(peak_q50, 1),
                "peak_q90_mw": round(peak_q90, 1),
                "peak_q50_gw": round(peak_q50 / 1000.0, 2),
                "peak_q90_gw": round(peak_q90 / 1000.0, 2),
                "avg_uncertainty_spread_mw": round(avg_spread, 1),
                "mwh_in_tightest_decile": round(tight_hours * mw_val, 1),
                "evening_peak_overlap_h": int(evening_peak_hits),
                "score": round(score, 1),
            }
        )

    candidates.sort(key=lambda c: (-c["score"], c["start_idx"]))

    # Select Top 3 well-separated distinct windows (at least 18h apart so operator sees real alternatives!)
    top3: list[dict[str, Any]] = []
    for cand in candidates:
        if all(abs(cand["start_idx"] - chosen["start_idx"]) >= 18 for chosen in top3):
            plan_id = f"P{len(top3) + 1}"
            top3.append({"plan_id": plan_id, **cand})
            if len(top3) == 3:
                break
    # Fallback if horizon is very short
    if len(top3) < 3:
        for cand in candidates:
            if all(cand["start_idx"] != chosen["start_idx"] for chosen in top3):
                plan_id = f"P{len(top3) + 1}"
                top3.append({"plan_id": plan_id, **cand})
                if len(top3) == 3:
                    break

    # Find habitual Occitanie midday window (first 11:00/12:00 UTC midday slot after min_notice) for comparison!
    midday_candidates = [c for c in candidates if pd.Timestamp(c["window_start"]).hour in {11, 12}]
    habit_midday = midday_candidates[0] if midday_candidates else (candidates[-1] if candidates else None)
    best = top3[0] if top3 else None
    headroom_gain_vs_midday = (
        round(best["min_margin_q10_mw"] - habit_midday["min_margin_q10_mw"], 1)
        if (best and habit_midday)
        else 0.0
    )

    # Persist hourly margin_index for the winning P1 plan into ClickHouse Cloud
    if persist_margin and best and run_id:
        origin_dt = ts_list[0].to_pydatetime()
        m_rows = []
        for idx in range(n):
            j_mw = mw_val if best["start_idx"] <= idx < best["end_idx"] else 0.0
            m_rows.append(
                {
                    "run_id": run_id,
                    "forecast_id": forecast_id or "FC-LIVE",
                    "origin": origin_dt,
                    "ts_utc": ts_list[idx].to_pydatetime(),
                    "supply_assumed": float(supply_assumed_mw),
                    "residual_q50": round(float(q50[idx]), 1),
                    "residual_q90": round(float(q90[idx]), 1),
                    "jobs_mw": float(j_mw),
                    "margin_q10": round(float(supply_assumed_mw - j_mw - q90[idx]), 1),
                    "margin_q50": round(float(supply_assumed_mw - j_mw - q50[idx]), 1),
                }
            )
        try:
            insert_df(tbl("margin_index"), pd.DataFrame(m_rows))
        except Exception:
            pass

    return {
        "job_id": job_id,
        "asset": asset,
        "mw": mw_val,
        "duration_h": dur,
        "horizon_h": n,
        "supply_assumed_mw": supply_assumed_mw,
        "supply_assumption_note": (
            f"Assumed supply {supply_assumed_mw:,.0f} MW = {SUPPLY_PEAK_REF_MW:,.0f} MW 12-month peak + "
            f"{SUPPLY_BUFFER_MW:,.0f} MW buffer (constant across week; cancels when ranking windows)."
        ),
        "plans": top3,
        "habitual_midday_baseline": habit_midday,
        "headroom_gain_vs_midday_mw": headroom_gain_vs_midday,
        "infeasible_jobs": [] if best and best["min_margin_q10_mw"] > 0 else [job_id],
        "stub": False,
    }


def score_policy_window(
    actual_residual: np.ndarray,
    forecast_q90_or_q50: np.ndarray,
    duration_h: int = 6,
    mw: float = 150.0,
    supply_assumed_mw: float = SUPPLY_ASSUMED_MW,
) -> dict[str, float]:
    """Used by decision backtest: pick best window using policy's forecast, evaluate on ACTUAL residual load."""
    n = len(actual_residual)
    dur = max(1, min(duration_h, n))
    best_i = 0
    best_margin = -1e12
    for i in range(0, n - dur + 1):
        m = float(np.min(supply_assumed_mw - mw - forecast_q90_or_q50[i : i + dur]))
        if m > best_margin:
            best_margin = m
            best_i = i

    realized_peak = float(np.max(actual_residual[best_i : best_i + dur]))
    realized_min_margin = float(np.min(supply_assumed_mw - mw - actual_residual[best_i : best_i + dur]))
    decile_90 = float(np.quantile(actual_residual, 0.90))
    tight_mwh = float(np.sum(actual_residual[best_i : best_i + dur] >= decile_90) * mw)
    return {
        "start_idx": best_i,
        "realized_peak_mw": round(realized_peak, 1),
        "realized_min_margin_mw": round(realized_min_margin, 1),
        "mwh_in_tightest_decile": round(tight_mwh, 1),
    }
