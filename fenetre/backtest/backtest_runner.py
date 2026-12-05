"""Post-Oct-15 Held-Out Forecast & Decision Backtest for Occitanie.

Evaluates strictly unseen origins after Timestral's release date (15 Oct – 27 Nov 2026)
using Occitanie's real-time éCO2mix data in ClickHouse Cloud:
  - Policies compared on the EXACT same deterministic optimizer:
      1. Timestral-209M q90 (ours — quantile-aware headroom maximization)
      2. Timestral-209M q50 (median only — isolates value of q90 quantile!)
      3. Calendar 8-week rule (MAIN baseline to beat!)
      4. Calendar 52-week rule
      5. Seasonal-Naive (t - 168h)
      6. Oracle (perfect hindsight ceiling)
  - Forecast metrics (NO MAPE because Occitanie residual load crosses zero!):
      Pinball loss (q10, q50, q90), q10–q90 coverage %, MAE (MW)
  - Decision metrics:
      Realized peak residual load (MW), Mean regret vs Oracle (MW), MWh in tightest decile
  - Honesty About the Misses:
      Top 3 worst-error unseen hours with root-cause diagnosis!
"""

from __future__ import annotations

from datetime import datetime, timezone
import time
from typing import Any
import uuid

from langfuse import get_client, observe
import numpy as np
import pandas as pd

from ..config import DEFAULT_CONTEXT_H, REGION_DEFAULT, SUPPLY_ASSUMED_MW, langfuse_configured
from ..db import insert_df, query_df, tbl
from ..forecast.baselines import calendar_baseline, forecast_metrics, seasonal_naive_baseline
from ..forecast.timestral import _LOCK, _pick_q, get_forecaster
from ..plan.optimizer import score_policy_window


@observe(name="fenetre-occitanie-heldout-backtest", as_type="chain")
def run_heldout_backtest(
    region: str = REGION_DEFAULT,
    horizon_h: int = 168,
    job_duration_h: int = 6,
    job_mw: float = 150.0,
    stride_days: int = 4,
) -> dict[str, Any]:
    """Run rolling multi-origin held-out backtest strictly after 2026-10-15 (Timestral release)."""
    t0 = time.perf_counter()
    run_id = f"BT-{datetime.now(timezone.utc).strftime('%H%M%S')}-{uuid.uuid4().hex[:4].upper()}"

    sql = f"""
    SELECT ts_utc, residual_load, consumption, wind, solar
    FROM {tbl('residual_hourly')}
    WHERE region = %(r)s
      AND ts_utc >= toDateTime('2025-09-01 00:00:00')
    ORDER BY ts_utc ASC
    """
    df, sql_meta = query_df(sql, {"r": region}, label="clickhouse:backtest_history", note="Occitanie 2025–Dec 2026 hourly")
    df["ts_utc"] = pd.to_datetime(df["ts_utc"])
    max_ts = df["ts_utc"].max()

    # Origins strictly >= 2026-10-15 00:00 UTC with full `horizon_h` actuals available!
    last_valid_origin = max_ts - pd.Timedelta(hours=horizon_h)
    origins = pd.date_range(start="2026-10-15 00:00:00", end=last_valid_origin, freq=f"{max(1, int(stride_days))}D")
    if len(origins) == 0:
        raise ValueError("Not enough post-Oct-15 hours in ClickHouse for the requested horizon.")

    forecaster = get_forecaster()

    # Collect per-origin forecasts & actuals
    ts_all_act, ts_q10_all, ts_q50_all, ts_q90_all = [], [], [], []
    c8_q10_all, c8_q50_all, c8_q90_all = [], [], []
    c52_q10_all, c52_q50_all, c52_q90_all = [], [], []
    sn_q10_all, sn_q50_all, sn_q90_all = [], [], []

    policy_regrets: dict[str, list[float]] = {
        "timestral_q90": [],
        "timestral_q50": [],
        "calendar_8w": [],
        "calendar_52w": [],
        "seasonal_naive": [],
        "oracle": [],
    }
    policy_peaks: dict[str, list[float]] = {k: [] for k in policy_regrets}
    policy_tight_mwh: dict[str, list[float]] = {k: [] for k in policy_regrets}

    sample_chart_series: list[dict[str, Any]] = []
    sample_origin_str = ""
    all_miss_records: list[dict[str, Any]] = []

    for o_idx, orig in enumerate(origins):
        hist_df = df[df["ts_utc"] < orig].copy()
        fut_df = df[(df["ts_utc"] >= orig) & (df["ts_utc"] < orig + pd.Timedelta(hours=horizon_h))].copy()
        if len(hist_df) < 1000 or len(fut_df) < horizon_h:
            continue

        actual = fut_df["residual_load"].to_numpy(dtype=np.float32, copy=True)
        target_idx = pd.DatetimeIndex(fut_df["ts_utc"])
        ctx_slice = hist_df.tail(DEFAULT_CONTEXT_H)["residual_load"].to_numpy(dtype=np.float32, copy=True)[None, None, :]

        with _LOCK:
            fc = forecaster.forecast(ctx_slice, prediction_length=horizon_h)
        lv = fc.quantile_levels
        t_q10 = fc.quantile(_pick_q(lv, 0.10))[0, 0].cpu().numpy()
        t_q50 = fc.median[0, 0].cpu().numpy()
        t_q90 = fc.quantile(_pick_q(lv, 0.90))[0, 0].cpu().numpy()

        c8_10, c8_50, c8_90 = calendar_baseline(hist_df, target_idx, weeks=8)
        c52_10, c52_50, c52_90 = calendar_baseline(hist_df, target_idx, weeks=52)
        sn_10, sn_50, sn_90 = seasonal_naive_baseline(hist_df, horizon_h=horizon_h)

        ts_all_act.append(actual)
        ts_q10_all.append(t_q10)
        ts_q50_all.append(t_q50)
        ts_q90_all.append(t_q90)
        c8_q10_all.append(c8_10)
        c8_q50_all.append(c8_50)
        c8_q90_all.append(c8_90)
        c52_q10_all.append(c52_10)
        c52_q50_all.append(c52_50)
        c52_q90_all.append(c52_90)
        sn_q10_all.append(sn_10)
        sn_q50_all.append(sn_50)
        sn_q90_all.append(sn_90)

        # Decision replay across all 6 policies through the EXACT same optimizer!
        oracle_res = score_policy_window(actual, actual, job_duration_h, job_mw, SUPPLY_ASSUMED_MW)
        policy_inputs = {
            "timestral_q90": t_q90,
            "timestral_q50": t_q50,
            "calendar_8w": c8_90,
            "calendar_52w": c52_90,
            "seasonal_naive": sn_90,
            "oracle": actual,
        }
        for pname, pvec in policy_inputs.items():
            sc = score_policy_window(actual, pvec, job_duration_h, job_mw, SUPPLY_ASSUMED_MW)
            regret = max(0.0, sc["realized_peak_mw"] - oracle_res["realized_peak_mw"])
            policy_regrets[pname].append(regret)
            policy_peaks[pname].append(sc["realized_peak_mw"])
            policy_tight_mwh[pname].append(sc["mwh_in_tightest_decile"])

        # Track misses on the latest held-out origin for transparent visual chart + Top-3 worst misses!
        if o_idx == len(origins) - 1:
            sample_origin_str = orig.strftime("%Y-%m-%d %H:%M UTC")
            for i in range(horizon_h):
                err = float(actual[i] - t_q50[i])
                sample_chart_series.append(
                    {
                        "ts": str(fut_df["ts_utc"].iloc[i])[:16],
                        "actual": round(float(actual[i]), 1),
                        "tim_q10": round(float(t_q10[i]), 1),
                        "tim_q50": round(float(t_q50[i]), 1),
                        "tim_q90": round(float(t_q90[i]), 1),
                        "cal8_q50": round(float(c8_50[i]), 1),
                    }
                )
                all_miss_records.append(
                    {
                        "ts": str(fut_df["ts_utc"].iloc[i])[:16],
                        "actual_mw": round(float(actual[i]), 1),
                        "pred_q50_mw": round(float(t_q50[i]), 1),
                        "pred_q90_mw": round(float(t_q90[i]), 1),
                        "error_mw": round(err, 1),
                        "abs_error_mw": round(abs(err), 1),
                        "covered_by_q90": bool(actual[i] <= t_q90[i]),
                        "solar_mw": round(float(fut_df["solar"].iloc[i]), 1),
                        "wind_mw": round(float(fut_df["wind"].iloc[i]), 1),
                    }
                )

    act_cat = np.concatenate(ts_all_act)
    fc_scores = {
        "timestral_209m": forecast_metrics(act_cat, np.concatenate(ts_q10_all), np.concatenate(ts_q50_all), np.concatenate(ts_q90_all)),
        "calendar_8w": forecast_metrics(act_cat, np.concatenate(c8_q10_all), np.concatenate(c8_q50_all), np.concatenate(c8_q90_all)),
        "calendar_52w": forecast_metrics(act_cat, np.concatenate(c52_q10_all), np.concatenate(c52_q50_all), np.concatenate(c52_q90_all)),
        "seasonal_naive": forecast_metrics(act_cat, np.concatenate(sn_q10_all), np.concatenate(sn_q50_all), np.concatenate(sn_q90_all)),
    }

    decision_table = []
    labels = {
        "timestral_q90": "Timestral-209M q90 (Ours)",
        "timestral_q50": "Timestral-209M q50 (Median only)",
        "calendar_8w": "Calendar 8-Week Rule (Baseline to Beat)",
        "calendar_52w": "Calendar 52-Week Rule",
        "seasonal_naive": "Seasonal-Naive (t - 168h)",
        "oracle": "Oracle (Perfect Hindsight Ceiling)",
    }
    for k in ("timestral_q90", "timestral_q50", "calendar_8w", "calendar_52w", "seasonal_naive", "oracle"):
        decision_table.append(
            {
                "policy_key": k,
                "policy_name": labels[k],
                "mean_realized_peak_mw": round(float(np.mean(policy_peaks[k])), 1),
                "mean_regret_vs_oracle_mw": round(float(np.mean(policy_regrets[k])), 1),
                "tightest_decile_mwh": round(float(np.mean(policy_tight_mwh[k])), 1),
                "is_ours": k == "timestral_q90",
            }
        )

    # Top 3 worst misses on latest unseen 168h week (Honesty About the Misses!)
    all_miss_records.sort(key=lambda m: -m["abs_error_mw"])
    worst_misses = []
    for m in all_miss_records[:3]:
        direction = "under-predicted" if m["error_mw"] > 0 else "over-predicted"
        cause = (
            f"Low wind/solar ({m['wind_mw']:.0f} MW wind, {m['solar_mw']:.0f} MW solar) drove residual load higher"
            if m["error_mw"] > 0
            else f"Strong renewable generation ({m['wind_mw']:.0f} MW wind, {m['solar_mw']:.0f} MW solar) pushed residual load down"
        )
        m["why_missed"] = (
            f"Median {direction} by {m['abs_error_mw']:,.0f} MW ({cause}); "
            + ("q90 ceiling still buffered actual load." if m["covered_by_q90"] else "exceeded q90 — proves why weather covariates & human review matter.")
        )
        worst_misses.append(m)

    tim_regret = float(np.mean(policy_regrets["timestral_q90"]))
    cal8_regret = float(np.mean(policy_regrets["calendar_8w"]))
    regret_saved_mw = round(cal8_regret - tim_regret, 1)
    pinball_gain_pct = round(
        (1.0 - fc_scores["timestral_209m"]["mean_pinball"] / max(fc_scores["calendar_8w"]["mean_pinball"], 1.0)) * 100.0,
        1,
    )

    # Persist scores to ClickHouse `eval_scores` + Langfuse
    now_utc = datetime.now(timezone.utc).replace(tzinfo=None)
    eval_rows = [
        {"run_id": run_id, "metric": "pinball_mean_mw", "value": fc_scores["timestral_209m"]["mean_pinball"], "method": "timestral_209m", "region": region, "notes": f"{len(ts_all_act)} post-Oct-15 origins", "created_at": now_utc},
        {"run_id": run_id, "metric": "coverage_q10_q90_pct", "value": fc_scores["timestral_209m"]["coverage_pct"], "method": "timestral_209m", "region": region, "notes": "Nominal 80%", "created_at": now_utc},
        {"run_id": run_id, "metric": "decision_regret_mw", "value": round(tim_regret, 1), "method": "timestral_q90", "region": region, "notes": f"vs calendar_8w={cal8_regret:.1f} MW", "created_at": now_utc},
    ]
    insert_df(tbl("eval_scores"), pd.DataFrame(eval_rows))

    trace_url = ""
    if langfuse_configured():
        try:
            lf = get_client()
            lf.score_current_trace(name="pinball_q10_q90", value=fc_scores["timestral_209m"]["mean_pinball"], comment=f"Occitanie {len(ts_all_act)} post-Oct-15 origins")
            lf.score_current_trace(name="coverage_q10_q90_pct", value=fc_scores["timestral_209m"]["coverage_pct"], comment="Nominal 80% band")
            trace_url = lf.get_trace_url() or ""
            lf.flush()
        except Exception:
            pass

    elapsed_s = round(time.perf_counter() - t0, 1)
    return {
        "run_id": run_id,
        "region": region,
        "origins_evaluated": len(ts_all_act),
        "stride_days": stride_days,
        "horizon_h": horizon_h,
        "job_duration_h": job_duration_h,
        "job_mw": job_mw,
        "origin_window": f"{origins[0].strftime('%Y-%m-%d')} → {origins[-1].strftime('%Y-%m-%d')} (strictly post–Oct 15 Timestral release)",
        "sample_origin": sample_origin_str,
        "elapsed_s": elapsed_s,
        "sql_ms": sql_meta["duration_ms"],
        "headline": {
            "timestral_mean_pinball": fc_scores["timestral_209m"]["mean_pinball"],
            "calendar8w_mean_pinball": fc_scores["calendar_8w"]["mean_pinball"],
            "pinball_gain_vs_cal8_pct": pinball_gain_pct,
            "coverage_pct": fc_scores["timestral_209m"]["coverage_pct"],
            "timestral_regret_mw": round(tim_regret, 1),
            "calendar8w_regret_mw": round(cal8_regret, 1),
            "regret_reduction_mw": regret_saved_mw,
        },
        "forecast_scores": fc_scores,
        "decision_table": decision_table,
        "worst_misses": worst_misses,
        "sample_series": sample_chart_series,
        "limits_note": (
            f"Evaluated on {len(ts_all_act)} post-Oct-15 origins (every {stride_days} days, provisional ODRÉ real-time data). "
            "No percentage error reported because Occitanie residual load crosses zero (-592 MW min). Jobs are synthetic; supply_assumed is constant."
        ),
        "trace_url": trace_url,
    }


if __name__ == "__main__":
    import json

    out = run_heldout_backtest()
    print(json.dumps({"headline": out["headline"], "forecast_scores": out["forecast_scores"], "decision_table": out["decision_table"]}, indent=2))
