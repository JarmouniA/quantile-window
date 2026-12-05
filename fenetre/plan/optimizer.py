"""Deterministic max-min margin optimizer for Occitanie maintenance windows.

    margin_q10(t) = supply_assumed - jobs_mw(t) - residual_q90(t)
    margin_q50(t) = supply_assumed - jobs_mw(t) - residual_q50(t)

- plan(req): the top 3 plans for a set of jobs plus the habit (the agents' `plan` tool, the web UI)
- window_stats(): display fields for one job window (web UI)
- score_policy_window(): one window chosen from a policy's forecast, scored on actuals (decision backtest)
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import logging
from typing import Any, Optional
from zoneinfo import ZoneInfo

from langfuse import observe
import numpy as np
import pandas as pd

from ..agents import schedule
from ..agents.schemas import Assignment, Plan, PlanRequest, PlanResult
from ..config import SUPPLY_ASSUMED_MW
from ..db import insert_df, tbl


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


# ====================================================================== plan(): the whole job book
# Greedy max-min margin over every job of the request, on the same margin as above:
#     margin_q10(t) = supply_assumed - jobs_mw(t) - residual_q90(t)
# Hard constraints are the runbook's code-decidable rules, so the critic does not reject what code already knew:
# one job at a time per asset / corridor / crew (R1-R3), no overlap with the forecast's tightest window (R4), a moved
# job starts >= min_notice_h after the origin (R5), inside its own window (R6), at most max_concurrent jobs (R7),
# starts 06:00-18:00 Paris time (R8); plus +/- flex_h around the scheduled start and inside the forecast horizon.

log = logging.getLogger("fenetre.optimizer")
PARIS = ZoneInfo("Europe/Paris")
DAY_SHIFT_HOURS = (6, 18)  # local start hours allowed: [6, 18)


def _utc(v: Any) -> Optional[datetime]:
    """Aware UTC datetime from an ISO string or datetime; a naive value is taken as UTC (the ClickHouse convention)."""
    if v is None or v == "":
        return None
    dt = v if isinstance(v, datetime) else datetime.fromisoformat(str(v).replace("Z", "+00:00"))
    return dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt.astimezone(timezone.utc)


def _iso_paris(dt: datetime) -> str:
    return dt.astimezone(PARIS).isoformat(timespec="minutes")


class _Grid:
    """The forecast horizon as hourly arrays, with the plan-level scoring the plans and the habit share."""

    def __init__(self, points: list[dict[str, Any]], supply: float):
        self.t0 = _utc(pd.Timestamp(points[0]["ts"]).to_pydatetime())
        self.n = len(points)
        self.q50 = np.array([float(p["q50"]) for p in points])
        self.q90 = np.array([float(p["q90"]) for p in points])
        self.supply = float(supply)
        self.top_decile = self.q90 >= float(np.quantile(self.q90, 0.90))
        from ..forecast.timestral import tightest_window

        win = tightest_window(points)
        self.tight = (_utc(win[0]), _utc(win[1])) if win else None

    def idx(self, dt: datetime) -> float:
        return (dt - self.t0).total_seconds() / 3600.0

    def at(self, k: int) -> datetime:
        return self.t0 + timedelta(hours=k)

    def stats(self, placed: list[tuple[dict[str, Any], int, int]]) -> dict[str, float]:
        """Plan statistics over the hours when at least one job is out (all hours if none is)."""
        jobs_mw = np.zeros(self.n)
        for job, k0, k1 in placed:
            jobs_mw[k0:k1] += float(job["mw"])
        busy = jobs_mw > 0 if jobs_mw.any() else np.ones(self.n, dtype=bool)
        return {"min_margin_q10_mw": round(float(np.min((self.supply - jobs_mw - self.q90)[busy])), 1),
                "min_margin_q50_mw": round(float(np.min((self.supply - jobs_mw - self.q50)[busy])), 1),
                "mwh_in_tightest_decile": round(float(np.sum(jobs_mw[self.top_decile])), 1)}


def _duration(job: dict[str, Any]) -> int:
    return int(np.ceil(float(job["duration_h"])))


def _candidates(job: dict[str, Any], grid: _Grid, req: PlanRequest) -> list[int]:
    """Start indices allowed for this job before looking at the other jobs."""
    dur = _duration(job)
    sched, e0, e1 = _utc(job.get("scheduled_start")), _utc(job.get("earliest_start")), _utc(job.get("latest_end"))
    origin = grid.t0
    out = []
    for k in range(0, grid.n - dur + 1):
        s0, s1 = grid.at(k), grid.at(k + dur)
        moved = sched is None or s0 != sched
        if sched is not None and abs((s0 - sched).total_seconds()) > req.flex_h * 3600:
            continue
        if moved and (s0 - origin).total_seconds() < req.min_notice_h * 3600:
            continue
        if (e0 and s0 < e0) or (e1 and s1 > e1):
            continue
        if not DAY_SHIFT_HOURS[0] <= s0.astimezone(PARIS).hour < DAY_SHIFT_HOURS[1]:
            continue
        if grid.tight and schedule.overlap(s0, s1, *grid.tight):
            continue
        out.append(k)
    return out


def _place(job: dict[str, Any], grid: _Grid, req: PlanRequest, placed: list[tuple[dict[str, Any], int, int]],
           cands: list[int], exclude: list[tuple[int, int]] = ()) -> Optional[int]:
    """Best start for `job` given the jobs already placed: max of the window's minimum q10 margin, earliest on ties."""
    dur, mw = _duration(job), float(job["mw"])
    jobs_mw = np.zeros(grid.n)
    for other, k0, k1 in placed:
        jobs_mw[k0:k1] += float(other["mw"])
    count = np.zeros(grid.n, dtype=int)
    for _, k0, k1 in placed:
        count[k0:k1] += 1
    spans = [(o, grid.at(k0), grid.at(k1)) for o, k0, k1 in placed]
    best, best_score = None, -np.inf
    for k in cands:
        if any(k < x1 and x0 < k + dur for x0, x1 in exclude):
            continue
        if count[k:k + dur].max(initial=0) + 1 > req.max_concurrent:
            continue
        if schedule.clashes(job, grid.at(k), grid.at(k + dur), spans):
            continue
        score = float(np.min(grid.supply - jobs_mw[k:k + dur] - mw - grid.q90[k:k + dur]))
        if score > best_score + 1e-9:
            best, best_score = k, score
    return best


def _greedy(jobs: list[dict[str, Any]], grid: _Grid, req: PlanRequest, cands: dict[str, list[int]],
            exclude: Optional[dict[str, list[tuple[int, int]]]] = None):
    placed, infeasible = [], []
    for job in jobs:
        k = _place(job, grid, req, placed, cands[job["job_id"]], (exclude or {}).get(job["job_id"], []))
        if k is None:
            infeasible.append(job["job_id"])
        else:
            placed.append((job, k, k + _duration(job)))
    return placed, infeasible


def _as_plan(plan_id: str, placed: list[tuple[dict[str, Any], int, int]], grid: _Grid) -> Plan:
    assigns = []
    for job, k0, k1 in sorted(placed, key=lambda x: (x[1], x[0]["job_id"])):
        sched = _utc(job.get("scheduled_start"))
        moved = int(round((grid.at(k0) - sched).total_seconds() / 3600)) if sched else 0
        assigns.append(Assignment(job_id=job["job_id"], start=_iso_paris(grid.at(k0)), end=_iso_paris(grid.at(k1)),
                                  mw=float(job["mw"]), moved_h=moved))
    return Plan(plan_id=plan_id, assignments=assigns, **grid.stats(placed))


def _habit(jobs: list[dict[str, Any]], grid: _Grid) -> Optional[Plan]:
    """Every job at its scheduled start (the planners' habit), constraints ignored, scored like the plans."""
    placed = []
    for job in jobs:
        sched = _utc(job.get("scheduled_start"))
        if sched is None:
            continue
        k = grid.idx(sched)
        if k == int(k) and 0 <= k and k + _duration(job) <= grid.n:
            placed.append((job, int(k), int(k) + _duration(job)))
    return _as_plan("habit", placed, grid) if placed else None


def _load_jobs(job_ids: list[str]) -> list[dict[str, Any]]:
    from ..data.load_jobs import read_jobs

    return [j for j in read_jobs() if j["job_id"] in set(job_ids)]


@observe(name="planner-plan-job-book", as_type="tool")
def plan(req: PlanRequest, *, jobs: Optional[list[dict[str, Any]]] = None,
         forecast_points: Optional[list[dict[str, Any]]] = None, persist_margin: bool = True) -> dict[str, Any]:
    """plan(): up to 3 feasible plans for the requested jobs, best (greedy) first, plus the habit.

    P1 is the greedy plan (jobs by MW descending, ties by id). P2 and P3 force the largest, then the second largest
    placed job into its best window that does not overlap its P1 window (one job only: P3 avoids both earlier
    windows), the other jobs placed greedily around it. Identical plans are dropped.
    `jobs` and `forecast_points` default to the job book and the stored forecast. With `persist_margin`, P1's hourly
    margins go to ClickHouse `margin_index` (a failed write is logged, not raised: the plan itself is still valid)."""
    req.validate()
    if forecast_points is None:
        from ..forecast.timestral import forecast_points as stored_points

        forecast_points = stored_points(req.forecast_id)
    if not forecast_points:
        raise ValueError(f"forecast {req.forecast_id} has no hourly points")
    by_id = {j["job_id"]: j for j in (jobs if jobs is not None else _load_jobs(req.job_ids))}
    missing = [j for j in req.job_ids if j not in by_id]
    todo = sorted((by_id[j] for j in req.job_ids if j in by_id), key=lambda j: (-float(j["mw"]), j["job_id"]))

    grid = _Grid(forecast_points, req.supply_assumed_mw)
    cands = {j["job_id"]: _candidates(j, grid, req) for j in todo}
    p1, infeasible = _greedy(todo, grid, req, cands)
    variants = [p1]
    order = [job for job, _, _ in sorted(p1, key=lambda x: (-float(x[0]["mw"]), x[0]["job_id"]))]
    if len(order) == 1:
        job = order[0]
        avoid = [(k0, k1) for _, k0, k1 in p1]
        for _ in range(2):
            alt, _ = _greedy(todo, grid, req, cands, {job["job_id"]: list(avoid)})
            if not any(j["job_id"] == job["job_id"] for j, _, _ in alt):
                break
            variants.append(alt)
            avoid += [(k0, k1) for j, k0, k1 in alt if j["job_id"] == job["job_id"]]
    else:
        for job in order[:2]:
            k0, k1 = next((a, b) for j, a, b in p1 if j["job_id"] == job["job_id"])
            alt, _ = _greedy(todo, grid, req, cands, {job["job_id"]: [(k0, k1)]})
            if any(j["job_id"] == job["job_id"] for j, _, _ in alt):
                variants.append(alt)

    plans, seen = [], set()
    for placed in variants:
        key = tuple(sorted((j["job_id"], k0) for j, k0, _ in placed))
        if key in seen:
            continue
        seen.add(key)
        plans.append(_as_plan(f"P{len(plans) + 1}", placed, grid))
    result = PlanResult(plans=plans[:3], infeasible_jobs=missing + infeasible, stub=False, habit=_habit(todo, grid))
    if persist_margin and variants[0]:
        _persist_margin(req, grid, variants[0], forecast_points)
    return result.validate().to_dict()


def _persist_margin(req: PlanRequest, grid: _Grid, placed: list[tuple[dict[str, Any], int, int]],
                    points: list[dict[str, Any]]) -> None:
    """P1's hour-by-hour margin_q10/q50 in `margin_index`, for the ClickHouse console."""
    jobs_mw = np.zeros(grid.n)
    for job, k0, k1 in placed:
        jobs_mw[k0:k1] += float(job["mw"])
    origin = grid.t0.replace(tzinfo=None)
    rows = [{"run_id": req.run_id, "forecast_id": req.forecast_id, "origin": origin,
             "ts_utc": pd.Timestamp(p["ts"]).to_pydatetime(), "supply_assumed": grid.supply,
             "residual_q50": round(float(grid.q50[k]), 1), "residual_q90": round(float(grid.q90[k]), 1),
             "jobs_mw": float(jobs_mw[k]), "margin_q10": round(float(grid.supply - jobs_mw[k] - grid.q90[k]), 1),
             "margin_q50": round(float(grid.supply - jobs_mw[k] - grid.q50[k]), 1)} for k, p in enumerate(points)]
    try:
        insert_df(tbl("margin_index"), pd.DataFrame(rows))
    except Exception as e:  # noqa: BLE001 - the plan is valid without this display table
        log.warning("margin_index not written for %s: %s: %s", req.run_id, type(e).__name__, e)


def window_stats(points: list[dict[str, Any]], start: str, end: str) -> dict[str, Any]:
    """Display fields for one job window (web UI): hour indices, UTC labels and the q50/q90 peaks inside it."""
    t0 = _utc(pd.Timestamp(points[0]["ts"]).to_pydatetime())
    s0, s1 = _utc(start), _utc(end)
    k0 = max(0, int((s0 - t0).total_seconds() // 3600))
    k1 = min(len(points), max(k0 + 1, int((s1 - t0).total_seconds() // 3600)))
    sl = points[k0:k1]
    p50 = max(float(p["q50"]) for p in sl)
    p90 = max(float(p["q90"]) for p in sl)
    return {"start_idx": k0, "end_idx": k1,
            "window_start": s0.strftime("%Y-%m-%d %H:%M"), "window_end": s1.strftime("%Y-%m-%d %H:%M"),
            "day_label": s0.strftime("%A %b %-d"), "time_range_label": f"{s0:%H:%M} – {s1:%H:%M} UTC",
            "peak_q50_mw": round(p50, 1), "peak_q90_mw": round(p90, 1),
            "peak_q50_gw": round(p50 / 1000.0, 2), "peak_q90_gw": round(p90 / 1000.0, 2)}
