"""STUB backends: fixed, fake data so the agents run without ClickHouse, the forecaster, the optimizer or the job book.

Every value here is invented for plumbing tests and is labelled `"stub": true` in every output. None of it is a forecast,
a plan or a real job. USE_STUBS=0 swaps forecast and plan for the real functions (tools.real_backends).
"""
from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any, Dict, List

from fenetre.agents import schedule
from fenetre.agents.schemas import ForecastRequest, PlanRequest

# Invented numbers (MW). Only plumbing: the critic must be able to resolve them, nothing more.
FORECAST_SUMMARY = {"peak_q90_mw": 2900.0, "peak_q50_mw": 2712.4, "min_q10_mw": 1450.0}
TIGHTEST_WINDOW_H = (16, 22)  # hours after the origin: the stub forecast's tightest window
JOBS = [  # job_id, asset, asset_type, corridor, mw, duration_h, earliest offset from origin (h)
    ("J1", "import-line-A", "import_line", "north", 120.0, 6, 14),
    ("J2", "local-unit-B", "local_unit", "west", 40.0, 2, 30),
    ("J3", "import-line-C", "import_line", "north", 200.0, 10, 50),
    ("J4", "local-unit-D", "local_unit", "south", 75.0, 4, 80),
]
PLAN_SHAPES = [  # plan_id, candidate shifts (h) tried in order per job, q10 margin, q50 margin, MWh in tightest decile
    ("P1", (0,), 300.0, 520.0, 35.0),        # the habit: every job kept
    ("P2", (24,), 412.5, 610.0, 0.0),        # everything one day later
    ("P3", (48, 72), 380.0, 590.0, 12.0),    # two days later; 72 h if 48 h clashes with a placed job (asset/zone/crew)
]
RUNBOOK = """# STUB RUNBOOK (placeholder when jobs/runbook.md is missing). Each rule names the fact that decides it.

Decision time = the forecast origin. Each job in a plan has an action: "keep" (start unchanged) or "shift" (moved to
the plan's window). A fact equal to null means the data cannot decide the rule: the rule is not flagged.

R1. Corridor: two jobs on the same corridor must not overlap in time.
    Broken when `overlaps_same_corridor` is a non-empty list.
R2. Notice: a shifted job must start at least 48 h after the decision time. Kept jobs are exempt.
    Broken when `action` = "shift" and `notice_h` < 48.
R3. Tightest window: no import-line job may overlap the forecast's tightest window.
    Broken when `asset_type` = "import_line" and `overlaps_tightest_window` = true.
R4. Job window: every job must run inside its own allowed window.
    Broken when `within_job_window` = false.
R5. Concurrency: at most 3 jobs may run at the same time.
    Broken when the plan's `max_concurrent_jobs` > 3.
"""


def runbook(args: Dict[str, Any], ctx) -> str:
    return RUNBOOK


def _origin(outputs: Dict[str, Any]) -> datetime:
    fc = outputs.get("forecast") or {}
    return datetime.fromisoformat(fc.get("origin") or "2026-11-20T00:00:00+01:00")


def forecast(req: ForecastRequest, ctx) -> Dict[str, Any]:
    return {"forecast_id": f"stub-fc-{ctx.run_id}-{req.region}-{req.series}", "run_id": ctx.run_id,
            "region": req.region, "series": req.series, "origin": req.origin, "horizon_h": req.horizon_h,
            "quantiles": [0.1, 0.5, 0.9], "rows_written": 0, "model": "STUB (not Timestral)", "model_size": "",
            "latency_ms": 0, "stub": True, "summary": {**FORECAST_SUMMARY, **_window(req.origin)}}


def _window(origin: str) -> Dict[str, str]:
    t0 = datetime.fromisoformat(origin)
    return {"tightest_window_start": (t0 + timedelta(hours=TIGHTEST_WINDOW_H[0])).isoformat(),
            "tightest_window_end": (t0 + timedelta(hours=TIGHTEST_WINDOW_H[1])).isoformat()}


def jobs(args: Dict[str, Any], ctx) -> List[Dict[str, Any]]:
    t0 = _origin(ctx.outputs)
    out = []
    for job_id, asset, asset_type, corridor, mw, dur, off in JOBS:
        start = t0 + timedelta(hours=off)
        out.append({"job_id": job_id, "asset": asset, "asset_type": asset_type, "corridor": corridor,
                    "mw": mw, "duration_h": dur,
                    "earliest_start": start.isoformat(), "latest_end": (start + timedelta(hours=72 + dur)).isoformat(),
                    "crew": "stub-crew", "constraints": "", "source": "stub"})
    return out


def plan(req: PlanRequest, ctx) -> Dict[str, Any]:
    """A crude stand-in for the optimizer: fixed shifts per plan, first non-clashing candidate. Margins are invented."""
    known = {j["job_id"]: j for j in (ctx.outputs.get("read_jobs") or {}).get("jobs") or []}
    feasible = [known[j] for j in req.job_ids if j in known]
    plans = []
    for plan_id, shifts, q10, q50, mwh in PLAN_SHAPES:
        assigns, placed = [], []
        for j in feasible:
            base = datetime.fromisoformat(j.get("scheduled_start") or j["earliest_start"])  # the habit start
            for shift in shifts:
                start = base + timedelta(hours=shift)
                end = start + timedelta(hours=j["duration_h"])
                if not schedule.clashes(j, start, end, placed):
                    break
            placed.append((j, start, end))
            assigns.append({"job_id": j["job_id"], "start": start.isoformat(), "end": end.isoformat(),
                            "mw": float(j["mw"]), "moved_h": shift})
        plans.append({"plan_id": plan_id, "assignments": assigns, "min_margin_q10_mw": q10,
                      "min_margin_q50_mw": q50, "mwh_in_tightest_decile": mwh})
    return {"plans": plans, "infeasible_jobs": [j for j in req.job_ids if j not in known], "stub": True}
