"""Timestral-209M Zero-Shot Forecaster for Occitanie Residual Load, Consumption, Wind & Solar."""

from __future__ import annotations

from datetime import datetime, timezone
import threading
import time
from typing import Any
import uuid

from langfuse import observe
import numpy as np
import pandas as pd

from .. import llm
from ..config import DEFAULT_CONTEXT_H, REGION_DEFAULT, TIMESTRAL_MODEL_ID, TIMESTRAL_MODEL_SIZE
from ..db import insert_df, query_df, tbl
from ..agents.schemas import ForecastRequest, ForecastResult

_FORECASTER = None
_LOCK = threading.Lock()
_POINTS: dict[str, list[dict[str, Any]]] = {}  # forecast_id -> hourly points, so plan() need not re-query ClickHouse


def get_forecaster():
    """The Timestral model, loaded once. Imported lazily so the rest of the package works without the weights."""
    global _FORECASTER
    with _LOCK:
        if _FORECASTER is None:
            from timestral import TimestralForecaster

            _FORECASTER = TimestralForecaster.from_pretrained(TIMESTRAL_MODEL_ID, device="cpu")
    return _FORECASTER


def to_utc_naive(origin: str) -> pd.Timestamp:
    """An ISO timestamp as naive UTC (the ClickHouse convention). A naive input is taken as UTC already."""
    ts = pd.Timestamp(origin)
    return ts.tz_convert("UTC").tz_localize(None) if ts.tzinfo is not None else ts


def canonical_region(region: str) -> str:
    """'occitanie' (job book, agent) and 'Occitanie' (éCO2mix, ClickHouse) are the same region."""
    return REGION_DEFAULT if (region or "").strip().lower() == REGION_DEFAULT.lower() else region


# ---------------------------------------------------------------- summary and points (shared with plan())
def tightest_window(points: list[dict[str, Any]]) -> tuple[str, str] | None:
    """The contiguous block of hours around the q90 peak where q90 stays in the horizon's top 10%.

    This is the "tightest window" the runbook's R4 refers to. Returned as ISO UTC [start, end)."""
    if not points:
        return None
    q90 = np.array([float(p["q90"]) for p in points])
    thresh = float(np.quantile(q90, 0.90))
    i = j = int(np.argmax(q90))
    while i > 0 and q90[i - 1] >= thresh:
        i -= 1
    while j + 1 < len(q90) and q90[j + 1] >= thresh:
        j += 1
    start = pd.Timestamp(points[i]["ts"]).tz_localize("UTC")
    end = pd.Timestamp(points[j]["ts"]).tz_localize("UTC") + pd.Timedelta(hours=1)
    return start.isoformat(), end.isoformat()


def summary_from_points(points: list[dict[str, Any]]) -> dict[str, Any]:
    """Numbers the agent may cite (forecast:summary.<key>) and the tightest window the critic's facts use."""
    out: dict[str, Any] = {
        "peak_q90_mw": round(max(float(p["q90"]) for p in points), 1),
        "peak_q50_mw": round(max(float(p["q50"]) for p in points), 1),
        "min_q10_mw": round(min(float(p["q10"]) for p in points), 1),
    }
    win = tightest_window(points)
    if win:
        out["tightest_window_start"], out["tightest_window_end"] = win
    return out


def register_points(forecast_id: str, points: list[dict[str, Any]]) -> None:
    _POINTS[forecast_id] = points


def forecast_points(forecast_id: str) -> list[dict[str, Any]]:
    """Hourly q10/q50/q90 of a stored forecast: from this process's cache, else from the `forecasts` table."""
    if forecast_id in _POINTS:
        return _POINTS[forecast_id]
    df, _ = query_df(
        f"SELECT target_ts, q10, q50, q90 FROM {tbl('forecasts')} WHERE forecast_id = %(f)s ORDER BY target_ts",
        {"f": forecast_id},
        label="clickhouse:forecast_points",
        note=f"stored quantiles of {forecast_id}",
    )
    if df.empty:
        raise LookupError(f"no rows in {tbl('forecasts')} for forecast_id={forecast_id}")
    pts = [{"ts": pd.Timestamp(r.target_ts).strftime("%Y-%m-%d %H:%M"), "q10": float(r.q10), "q50": float(r.q50),
            "q90": float(r.q90)} for r in df.itertuples()]
    _POINTS[forecast_id] = pts
    return pts


def _pick_q(levels: tuple[float, ...], target: float) -> float:
    return min(levels, key=lambda q: abs(q - target))


def get_latest_origin(region: str = REGION_DEFAULT) -> pd.Timestamp:
    df, _ = query_df(
        f"SELECT max(ts_utc) AS max_ts FROM {tbl('residual_hourly')} WHERE region = %(r)s",
        {"r": region},
        label="clickhouse:latest_origin",
        note="Latest available UTC hour in Occitanie",
    )
    if df.empty or pd.isna(df["max_ts"].iloc[0]):
        raise RuntimeError(f"No rows found in {tbl('residual_hourly')} for region={region}")
    # Floor to start of next clean hour after last available reading
    return pd.Timestamp(df["max_ts"].iloc[0]).floor("h")


@observe(name="forecaster-agent-timestral", as_type="tool")
def run_forecast(req: ForecastRequest, run_id: str | None = None, persist: bool = True) -> dict[str, Any]:
    """Pull strictly historical context (< origin) from ClickHouse, run Timestral-209M, store quantiles."""
    req.validate()
    rid = run_id or f"RUN-{datetime.now(timezone.utc).strftime('%H%M%S')}-{uuid.uuid4().hex[:4].upper()}"
    region = canonical_region(req.region)
    context_h = int(req.context_h or DEFAULT_CONTEXT_H)
    origin_ts = to_utc_naive(req.origin) if req.origin else get_latest_origin(region)

    series_col = req.series  # residual_load | consumption | wind | solar
    sql = f"""
    SELECT ts_utc, {series_col} AS val
    FROM {tbl('residual_hourly')}
    WHERE region = %(r)s
      AND ts_utc < toDateTime(%(origin)s)
    ORDER BY ts_utc DESC
    LIMIT %(ctx)s
    """
    df, sql_meta = query_df(
        sql,
        {"r": region, "origin": origin_ts.strftime("%Y-%m-%d %H:%M:%S"), "ctx": context_h},
        label=f"clickhouse:context_{series_col}",
        note=f"{region} {series_col} context < {origin_ts.strftime('%Y-%m-%d %H:%M')} UTC",
    )
    if len(df) < 72:
        raise ValueError(f"Insufficient context rows ({len(df)}) for {region} before {origin_ts}")

    df = df.sort_values("ts_utc").reset_index(drop=True)
    ctx_arr = df["val"].to_numpy(dtype=np.float32, copy=True)[None, None, :]  # (1, 1, T)

    forecaster = get_forecaster()
    t0 = time.perf_counter()
    with _LOCK:
        fc = forecaster.forecast(ctx_arr, prediction_length=int(req.horizon_h))
    latency_ms = round((time.perf_counter() - t0) * 1000.0, 1)

    levels = fc.quantile_levels
    q10 = fc.quantile(_pick_q(levels, 0.10))[0, 0].cpu().numpy()
    q50 = fc.median[0, 0].cpu().numpy()
    q90 = fc.quantile(_pick_q(levels, 0.90))[0, 0].cpu().numpy()

    # Wind/Solar/Consumption cannot be negative; residual_load CAN be negative in Occitanie!
    if series_col != "residual_load":
        q10 = np.maximum(0.0, q10)
        q50 = np.maximum(0.0, q50)
        q90 = np.maximum(0.0, q90)

    forecast_id = f"FC-{series_col[:3].upper()}-{datetime.now(timezone.utc).strftime('%H%M%S')}-{uuid.uuid4().hex[:4].upper()}"
    created_at = datetime.now(timezone.utc).replace(tzinfo=None)
    target_hours = pd.date_range(start=origin_ts, periods=int(req.horizon_h), freq="h")

    rows = []
    points = []
    for i, ts in enumerate(target_hours):
        vals = sorted([float(q10[i]), float(q50[i]), float(q90[i])])
        rows.append(
            {
                "forecast_id": forecast_id,
                "run_id": rid,
                "region": region,
                "series": series_col,
                "origin": origin_ts.to_pydatetime(),
                "horizon_h": int(req.horizon_h),
                "target_ts": ts.to_pydatetime(),
                "q10": round(vals[0], 1),
                "q50": round(vals[1], 1),
                "q90": round(vals[2], 1),
                "model": TIMESTRAL_MODEL_ID,
                "model_size": TIMESTRAL_MODEL_SIZE,
                "context_h": int(len(df)),
                "latency_ms": float(latency_ms),
                "created_at": created_at,
            }
        )
        points.append(
            {
                "ts": ts.strftime("%Y-%m-%d %H:%M"),
                "q10": round(vals[0], 1),
                "q50": round(vals[1], 1),
                "q90": round(vals[2], 1),
            }
        )

    if persist:
        insert_df(tbl("forecasts"), pd.DataFrame(rows))

    register_points(forecast_id, points)
    result = ForecastResult(
        forecast_id=forecast_id,
        run_id=rid,
        region=region,
        series=series_col,
        origin=req.origin or origin_ts.tz_localize("UTC").isoformat(),  # as requested, with its offset
        horizon_h=int(req.horizon_h),
        quantiles=[0.1, 0.5, 0.9],
        rows_written=len(rows) if persist else 0,
        model=TIMESTRAL_MODEL_ID,
        model_size=TIMESTRAL_MODEL_SIZE,
        context_h=int(len(df)),
        latency_ms=int(round(latency_ms)),
        stub=False,
    ).validate()
    return {
        "meta": result.to_dict(),
        "summary": summary_from_points(points),
        "points": points,
        "sql_ms": sql_meta["duration_ms"],
    }


def forecast(req: ForecastRequest) -> dict[str, Any]:
    """forecast(): Timestral from ClickHouse history, rows stored in `forecasts`, the ForecastResult returned
    with a citable `summary` (outside the contract; the ToolBox keeps it next to the validated result)."""
    ctx = llm.current_run()
    out = run_forecast(req, run_id=ctx.run_id if ctx else None, persist=True)
    return {**out["meta"], "summary": out["summary"]}


def run_all_4_series_for_ui(
    region: str = REGION_DEFAULT,
    origin: str = "",
    horizon_h: int = 168,
    run_id: str | None = None,
) -> dict[str, Any]:
    """Run Timestral-209M across residual_load, consumption, wind, and solar in one clean batch."""
    rid = run_id or f"RUN-{datetime.now(timezone.utc).strftime('%H%M%S')}-{uuid.uuid4().hex[:4].upper()}"
    region = canonical_region(region)
    origin_ts = to_utc_naive(origin) if origin else get_latest_origin(region)

    sql = f"""
    SELECT ts_utc, residual_load, consumption, wind, solar
    FROM {tbl('residual_hourly')}
    WHERE region = %(r)s
      AND ts_utc < toDateTime(%(origin)s)
    ORDER BY ts_utc DESC
    LIMIT %(ctx)s
    """
    df, sql_meta = query_df(
        sql,
        {"r": region, "origin": origin_ts.strftime("%Y-%m-%d %H:%M:%S"), "ctx": DEFAULT_CONTEXT_H},
        label="clickhouse:occitanie_4series_context",
        note=f"Occitanie 4 series ({DEFAULT_CONTEXT_H}h history < {origin_ts.strftime('%Y-%m-%d %H:%M')} UTC)",
    )
    df = df.sort_values("ts_utc").reset_index(drop=True)

    series_names = ["residual_load", "consumption", "wind", "solar"]
    # Batch all 4 series as (4, 1, T) for ultra-fast single Timestral-209M forward pass!
    batch_ctx = np.stack(
        [df[col].to_numpy(dtype=np.float32, copy=True) for col in series_names],
        axis=0,
    )[:, None, :]

    forecaster = get_forecaster()
    t0 = time.perf_counter()
    with _LOCK:
        fc = forecaster.forecast(batch_ctx, prediction_length=int(horizon_h))
    latency_ms = round((time.perf_counter() - t0) * 1000.0, 1)

    levels = fc.quantile_levels
    q10_all = fc.quantile(_pick_q(levels, 0.10))[:, 0].cpu().numpy()
    q50_all = fc.median[:, 0].cpu().numpy()
    q90_all = fc.quantile(_pick_q(levels, 0.90))[:, 0].cpu().numpy()

    target_hours = pd.date_range(start=origin_ts, periods=int(horizon_h), freq="h")
    created_at = datetime.now(timezone.utc).replace(tzinfo=None)

    out_series: dict[str, Any] = {}
    all_rows = []
    forecast_ids: dict[str, str] = {}

    for idx, sname in enumerate(series_names):
        fid = f"FC-{sname[:3].upper()}-{datetime.now(timezone.utc).strftime('%H%M%S')}-{uuid.uuid4().hex[:4].upper()}"
        forecast_ids[sname] = fid
        pts = []
        for i, ts in enumerate(target_hours):
            v10, v50, v90 = float(q10_all[idx, i]), float(q50_all[idx, i]), float(q90_all[idx, i])
            if sname != "residual_load":
                v10, v50, v90 = max(0.0, v10), max(0.0, v50), max(0.0, v90)
            vals = sorted([v10, v50, v90])
            pts.append({"ts": ts.strftime("%Y-%m-%d %H:%M"), "q10": round(vals[0], 1), "q50": round(vals[1], 1), "q90": round(vals[2], 1)})
            all_rows.append(
                {
                    "forecast_id": fid,
                    "run_id": rid,
                    "region": region,
                    "series": sname,
                    "origin": origin_ts.to_pydatetime(),
                    "horizon_h": int(horizon_h),
                    "target_ts": ts.to_pydatetime(),
                    "q10": round(vals[0], 1),
                    "q50": round(vals[1], 1),
                    "q90": round(vals[2], 1),
                    "model": TIMESTRAL_MODEL_ID,
                    "model_size": TIMESTRAL_MODEL_SIZE,
                    "context_h": int(len(df)),
                    "latency_ms": float(latency_ms),
                    "created_at": created_at,
                }
            )
        out_series[sname] = {"forecast_id": fid, "points": pts}
        register_points(fid, pts)

    insert_df(tbl("forecasts"), pd.DataFrame(all_rows))
    return {
        "run_id": rid,
        "region": region,
        "origin": origin_ts.strftime("%Y-%m-%d %H:%M"),
        "horizon_h": int(horizon_h),
        "context_h": int(len(df)),
        "latency_ms": latency_ms,
        "sql_ms": sql_meta["duration_ms"],
        "forecast_ids": forecast_ids,
        "series": out_series,
    }
