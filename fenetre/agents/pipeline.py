"""The web UI's run: the orchestrator agent on real tools for one asset an operator wants to schedule.

    res = run_planning_pipeline(asset="OCC-HYD-04", mw=100, duration_h=4, horizon_h=168, job_id="J02", emit=emit)

Same agent, tools, critic and proposal rows as `python -m fenetre.agents.run`, plus what the page draws:

1. One Timestral batch forecasts residual load, consumption, wind and solar from the latest hour in ClickHouse (the
   four charts). Its residual-load series backs the agent's `forecast` tool, so the agent's forecast_id is the one
   charted and Timestral does not run twice.
2. The requested asset becomes a job "REQ-<job_id>" whose habit is the usual midday slot (12:00 Paris, first day with
   the runbook's 48 h notice). The ToolBox lists it next to the job book's jobs in the window.
3. orchestrator.run(): the Mistral agent calls forecast, read_jobs, plan (the real optimizer) and read_runbook, picks a
   plan, the critic checks it (re-plans at most twice), and the requested job's proposal is written to ClickHouse.
4. The result is shaped for web/static/app.js: the chosen and an alternative window for the requested job, with the
   plan's margins (tool outputs) and the window's q50/q90 peaks (display only, from the same forecast).

The web UI always runs on real tools (USE_STUBS is ignored here); the CLI keeps the stub mode for tests.
Live weather is fetched for display only; it is not a tool, so the agent cannot cite it.
"""
from __future__ import annotations

import dataclasses
import json
import time
from contextlib import nullcontext
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Dict, List, Optional

import pandas as pd

from fenetre import llm
from fenetre.agents import critic, orchestrator, tools
from fenetre.agents.run import new_run_id
from fenetre.agents.schemas import Choice, ForecastResult, PlanRequest
from fenetre.config import (REGION_DEFAULT, SUPPLY_ASSUMED_MW, SUPPLY_BUFFER_MW, SUPPLY_PEAK_REF_MW, TIMESTRAL_MODEL_ID,
                            TIMESTRAL_MODEL_SIZE, critic_model, get_settings, langfuse_configured, orchestrator_model)
from fenetre.db import _SQL_EMIT_VAR, _SQL_LOG_VAR, insert_df, tbl
from fenetre.plan.optimizer import PARIS, plan as optimizer_plan, window_stats

EmitFn = Callable[[str, Dict[str, Any]], None]
NOTICE_H = 48  # the runbook's R5: a moved start needs 48 h notice; the habit slot is placed with it too
STEP_OF_TOOL = {"forecast": "forecaster", "read_jobs": "risk", "read_runbook": "risk", "plan": "planner"}
LABEL_OF_TOOL = {"forecast": "Forecast tool: Timestral residual load (q10/q50/q90)",
                 "read_jobs": "Reading the job book and the requested job",
                 "read_runbook": "Reading the runbook rules",
                 "plan": "Optimizer: top 3 plans by worst-case (q10) margin"}
SUPPLY_NOTE = (f"ASSUMPTION: supply {SUPPLY_ASSUMED_MW:,.0f} MW = {SUPPLY_PEAK_REF_MW:,.0f} MW 12-month residual peak + "
               f"{SUPPLY_BUFFER_MW:,.0f} MW buffer; constant, so it cancels when windows are ranked")


class PipelineStopped(RuntimeError):
    """The agent run ended without a proposal (critic rejected every choice, or a guard fired). Message says why."""


# ---------------------------------------------------------------- the requested job
def habit_slot(origin_utc: datetime) -> datetime:
    """12:00 Paris on the first day that leaves NOTICE_H hours of notice after the origin."""
    t = (origin_utc + timedelta(hours=NOTICE_H)).astimezone(PARIS)
    noon = t.replace(hour=12, minute=0, second=0, microsecond=0)
    return noon if noon >= t else noon + timedelta(days=1)


def requested_job(*, job_id: str, asset: str, mw: float, duration_h: int, origin_utc: datetime, horizon_h: int,
                  book: Optional[List[Dict[str, Any]]] = None) -> Dict[str, Any]:
    """The operator's request as a job. Zone, crew and type come from the job book's entry for that asset, if any."""
    ref = next((j for j in book or [] if j.get("job_id") == job_id or j.get("asset") == asset), {})
    habit = habit_slot(origin_utc)
    return {"job_id": f"REQ-{job_id}", "region": REGION_DEFAULT.lower(), "asset": asset,
            "asset_type": ref.get("asset_type") or "local_unit", "corridor": ref.get("corridor") or "",
            "crew": ref.get("crew") or "", "mw": float(mw), "duration_h": float(duration_h),
            "scheduled_start": habit.isoformat(), "earliest_start": origin_utc.astimezone(PARIS).isoformat(),
            "latest_end": (origin_utc + timedelta(hours=horizon_h)).astimezone(PARIS).isoformat(),
            "notes": "requested from the web UI; habit = usual midday slot"}


def _book() -> List[Dict[str, Any]]:
    try:
        return tools.file_jobs({"region": REGION_DEFAULT}, tools.ToolContext(run_id="", outputs={}, settings=get_settings()))
    except OSError:
        return []


# ---------------------------------------------------------------- forecast backend backed by the UI's batch
def bundle_forecast_backend(bundle: Dict[str, Any]) -> tools.Backend:
    """The agent's `forecast` tool answered from the 4-series batch when it asks for that residual-load forecast;
    any other request runs Timestral again through the real backend."""
    from fenetre.forecast.timestral import summary_from_points, to_utc_naive

    fc = bundle["series"]["residual_load"]
    origin = pd.Timestamp(bundle["origin"])
    real = tools.real_backends()["forecast"]

    def forecast(req, ctx) -> Dict[str, Any]:
        if req.series != "residual_load" or to_utc_naive(req.origin) != origin or req.horizon_h > bundle["horizon_h"]:
            return real(req, ctx)
        pts = fc["points"][: req.horizon_h]
        res = ForecastResult(forecast_id=fc["forecast_id"], run_id=ctx.run_id, region=REGION_DEFAULT, series=req.series,
                             origin=req.origin, horizon_h=req.horizon_h, quantiles=[0.1, 0.5, 0.9],
                             rows_written=bundle["horizon_h"], model=TIMESTRAL_MODEL_ID, model_size=TIMESTRAL_MODEL_SIZE,
                             latency_ms=int(round(bundle["latency_ms"])), stub=False, context_h=bundle["context_h"])
        return {**res.validate().to_dict(), "summary": summary_from_points(pts)}

    return forecast


# ---------------------------------------------------------------- progress events for the page
class EmittingToolBox(tools.ToolBox):
    def __init__(self, *a, emit: Optional[EmitFn] = None, **kw):
        super().__init__(*a, **kw)
        self._emit = emit or (lambda *_: None)

    def call(self, name, args):
        step = STEP_OF_TOOL.get(name, "orchestrator")
        self._emit("agent", {"step": step, "status": "running", "label": LABEL_OF_TOOL.get(name, name)})
        out = super().call(name, args)
        label = f"{LABEL_OF_TOOL.get(name, name)}: " + ("ERROR " + str(out["error"])[:120] if "error" in out else "done")
        self._emit("agent", {"step": step, "status": "done", "label": label})
        return out


def _reviewing(emit: EmitFn, seen: List[Choice]):
    def review(choice, outputs, runbook_text, *, loop, run_id):
        seen.append(choice)
        emit("agent", {"step": "critic", "status": "running",
                       "label": f"Critic: grounding + runbook check of {choice.plan_id} (loop {loop + 1})"})
        v = critic.review(choice, outputs, runbook_text, loop=loop, run_id=run_id)
        emit("agent", {"step": "critic", "status": "done",
                       "label": f"Critic loop {loop + 1}: {'PASS' if v.passed else 'REJECTED'}"})
        return v
    return review


# ---------------------------------------------------------------- shaping the result for app.js
def _plan_view(plan: Dict[str, Any], job_id: str, points: List[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    a = next((x for x in plan.get("assignments") or [] if x["job_id"] == job_id), None)
    if a is None:
        return None
    return {"plan_id": plan["plan_id"], **window_stats(points, a["start"], a["end"]), "moved_h": a["moved_h"],
            "min_margin_q10_mw": plan["min_margin_q10_mw"], "min_margin_q50_mw": plan["min_margin_q50_mw"],
            "mwh_in_tightest_decile": plan["mwh_in_tightest_decile"]}


def optimizer_view(plan_out: Dict[str, Any], job: Dict[str, Any], points: List[Dict[str, Any]], horizon_h: int,
                   chosen_id: Optional[str] = None) -> Dict[str, Any]:
    """The `optimizer` block app.js reads, for the requested job. Every margin is the optimizer's own output."""
    views = [v for v in (_plan_view(p, job["job_id"], points) for p in plan_out.get("plans") or []) if v]
    habit = _plan_view(plan_out["habit"], job["job_id"], points) if plan_out.get("habit") else None
    chosen = next((v for v in views if v["plan_id"] == chosen_id), views[0] if views else None)
    gain = round(chosen["min_margin_q10_mw"] - habit["min_margin_q10_mw"], 1) if chosen and habit else 0.0
    return {"job_id": job["job_id"], "asset": job["asset"], "mw": job["mw"], "duration_h": int(job["duration_h"]),
            "horizon_h": horizon_h, "supply_assumed_mw": SUPPLY_ASSUMED_MW, "supply_assumption_note": SUPPLY_NOTE,
            "plans": views, "habitual_midday_baseline": habit, "headroom_gain_vs_midday_mw": gain,
            "infeasible_jobs": plan_out.get("infeasible_jobs") or [], "stub": bool(plan_out.get("stub"))}


def _critic_history(verdicts: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    out = []
    for v in verdicts:
        items = [f"{m['where']} (cited {m['value']})" for m in v.get("mismatches", [])]
        items += [f"{f['rule_id']}: {f['text']}" for f in v.get("runbook_flags", [])]
        summary = ("Every cited number matches a tool output and no runbook rule is broken." if v["pass"]
                   else f"Rejected {v['plan_id']}: " + "; ".join(items[:3]) + (" (injected test)" if v.get("injected_test") else ""))
        out.append({"loop": v["loop"] + 1, "plan_id": v["plan_id"], "passed": v["pass"], "mismatches": items,
                    "runbook_flags": v.get("runbook_flags", []), "summary": summary,
                    "injected_test": bool(v.get("injected_test"))})
    return out


def _bundle(origin: str, horizon_h: int, run_id: str) -> Dict[str, Any]:
    from fenetre.forecast.timestral import run_all_4_series_for_ui

    return run_all_4_series_for_ui(region=REGION_DEFAULT, origin=origin, horizon_h=horizon_h, run_id=run_id)


def _weather() -> Dict[str, Any]:
    from fenetre.data.weather_live import get_occitanie_weather_signals

    return get_occitanie_weather_signals()


# ---------------------------------------------------------------- bootstrap (page open: no LLM)
def bootstrap_view(*, asset: str, job_id: str, mw: float, duration_h: int, horizon_h: int) -> Dict[str, Any]:
    """Forecast + the same optimizer the agent uses, for the requested job, without any LLM call (page open)."""
    run_id = new_run_id()
    bundle = _bundle("", horizon_h, run_id)
    origin_utc = pd.Timestamp(bundle["origin"]).tz_localize("UTC").to_pydatetime()
    job = requested_job(job_id=job_id, asset=asset, mw=mw, duration_h=duration_h, origin_utc=origin_utc,
                        horizon_h=horizon_h, book=_book())
    fc = bundle["series"]["residual_load"]
    plan_out = optimizer_plan(PlanRequest(run_id=run_id, forecast_id=fc["forecast_id"], job_ids=[job["job_id"]],
                                          supply_assumed_mw=SUPPLY_ASSUMED_MW), jobs=[job], forecast_points=fc["points"],
                              persist_margin=False)
    opt = optimizer_view(plan_out, job, fc["points"], horizon_h)
    return {"run_id": run_id, "origin": bundle["origin"], "horizon_h": horizon_h,
            "forecast_latency_ms": bundle["latency_ms"], "forecast_ids": bundle["forecast_ids"],
            "series": bundle["series"], "weather": _weather(), "optimizer": opt,
            "recommended_plan": opt["plans"][0] if opt["plans"] else None,
            "alternative_plan": opt["plans"][1] if len(opt["plans"]) > 1 else None, "bootstrap_only": True}


# ---------------------------------------------------------------- the run
def run_planning_pipeline(*, asset: str, mw: float, duration_h: int, horizon_h: int = 168, job_id: str = "J01",
                          origin: str = "", inject_mismatch: bool = False, emit: Optional[EmitFn] = None) -> Dict[str, Any]:
    """One agent run for the web UI. Returns the page's result dict; raises PipelineStopped without a proposal."""
    emit = emit or (lambda *_: None)
    t0 = time.perf_counter()
    s = dataclasses.replace(get_settings(), use_stubs=False)  # the page always shows real tools
    run_id = new_run_id()
    tok_sql = _SQL_LOG_VAR.set([])
    tok_emit = _SQL_EMIT_VAR.set(lambda m: emit("sql", m))
    tags = ["fenetre-occitanie", "web-ui"] + (["injected-mismatch-test"] if inject_mismatch else [])
    meta = {"asset": asset, "mw": mw, "duration_h": duration_h, "inject_mismatch": inject_mismatch,
            "supply_assumed_mw_is": "operator assumption"}
    if inject_mismatch:
        meta["label"] = "injected test"
    attrs = nullcontext()
    if langfuse_configured():
        from langfuse import propagate_attributes

        attrs = propagate_attributes(user_id="occitanie-coordinator", tags=tags)
    try:
        with attrs, llm.run_trace("fenetre-run", run_id=run_id, experiment="run", input=meta, metadata=meta) as t:
            emit("agent", {"step": "orchestrator", "status": "running", "label": "Orchestrator (Mistral agent) starting"})
            emit("agent", {"step": "forecaster", "status": "running", "label": "Timestral: 4 series from ClickHouse"})
            bundle = _bundle(origin, horizon_h, run_id)
            emit("agent", {"step": "forecaster", "status": "done",
                           "label": f"Timestral 4x{horizon_h} h in {bundle['latency_ms']} ms"})
            origin_utc = pd.Timestamp(bundle["origin"]).tz_localize("UTC").to_pydatetime()
            job = requested_job(job_id=job_id, asset=asset, mw=mw, duration_h=duration_h, origin_utc=origin_utc,
                                horizon_h=horizon_h, book=_book())
            tb = EmittingToolBox(run_id, settings=s, requested_jobs=[job], emit=emit,
                                 backends={"forecast": bundle_forecast_backend(bundle),
                                           "plan": tools.real_backends()["plan"]})
            trigger = {"region": REGION_DEFAULT, "origin": origin_utc.isoformat(), "horizon_h": horizon_h,
                       "supply_assumed_mw": SUPPLY_ASSUMED_MW, "job_id": job["job_id"]}
            choices: List[Choice] = []
            res = orchestrator.run(trigger, run_id=run_id, toolbox=tb, tool_defs=tools.TOOL_DEFS,
                                   review=_reviewing(emit, choices), inject=inject_mismatch, settings=s)
            grounded = [v for v in res.verdicts if not v["mismatches"]]
            grounding_rate = round(len(grounded) / len(res.verdicts), 3) if res.verdicts else 0.0
            llm.score("grounding_pass_rate", grounding_rate, comment=f"{len(grounded)}/{len(res.verdicts)} critic loops grounded")
            llm.score("run_status", res.status, data_type="CATEGORICAL")
            cost = llm.run_cost()
            trace_id, trace_url = t.trace_id or "", t.trace_url or ""
        emit("agent", {"step": "orchestrator", "status": "done", "label": f"Run {res.status}: {res.reason}"})
        sql_queries = list(_SQL_LOG_VAR.get() or [])
    finally:
        _SQL_LOG_VAR.reset(tok_sql)
        _SQL_EMIT_VAR.reset(tok_emit)

    elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 1)
    proposal = res.proposals[0] if res.proposals else None
    _log_agent_output(run_id=run_id, trace_id=trace_id, job=job, horizon_h=horizon_h, res=res, cost=cost,
                      elapsed_ms=elapsed_ms, proposal_id=proposal["proposal_id"] if proposal else "")
    if proposal is None:
        raise PipelineStopped(f"No proposal ({res.status}): {res.reason}. Trace: {trace_url or 'Langfuse disabled'}")

    fc = bundle["series"]["residual_load"]
    plan_out = tb.outputs.get("plan") or {"plans": []}
    opt = optimizer_view(plan_out, job, fc["points"], horizon_h, chosen_id=proposal["plan_id"])
    chosen = next(v for v in opt["plans"] if v["plan_id"] == proposal["plan_id"])
    choice = choices[-1].to_dict() if choices else {}
    history = _critic_history(res.verdicts)
    return {
        "run_id": run_id, "proposal_id": proposal["proposal_id"], "status": res.status, "reason": res.reason,
        "region": REGION_DEFAULT, "origin": bundle["origin"], "horizon_h": horizon_h,
        "forecast_ids": bundle["forecast_ids"], "forecast_latency_ms": bundle["latency_ms"], "series": bundle["series"],
        "weather": _weather(), "optimizer": opt, "recommended_plan": chosen,
        "alternative_plan": next((v for v in opt["plans"] if v["plan_id"] != chosen["plan_id"]), None),
        "choice": choice, "proposal": proposal, "critic": history[-1] if history else None, "critic_history": history,
        "agents_invoked": ["orchestrator", "forecaster", "planner", "critic"], "steps": res.steps, "loops": res.loops,
        "injected_test": res.injected_test, "stub": res.stub,
        "llm_calls": cost["calls"], "sql_queries": sql_queries, "total_tokens": cost["total_tokens"],
        "cost_usd": cost["cost_usd"], "cost_source": cost["cost_source"], "elapsed_ms": elapsed_ms,
        "grounding_pass_rate": grounding_rate, "trace_id": trace_id, "trace_url": trace_url,
        "runbook_preview": (tb.outputs.get("read_runbook") or {}).get("text", ""),
    }


def _log_agent_output(*, run_id: str, trace_id: str, job: Dict[str, Any], horizon_h: int, res: Any,
                      cost: Dict[str, Any], elapsed_ms: float, proposal_id: str) -> None:
    """One row in ClickHouse `agent_outputs` per run (the run's outcome, for SQL next to the proposals)."""
    insert_df(tbl("agent_outputs"), pd.DataFrame([{
        "run_id": run_id, "created_at": datetime.now(timezone.utc).replace(tzinfo=None), "trace_id": trace_id,
        "trigger_summary": f"{job['asset']} · {job['mw']} MW · {int(job['duration_h'])}h · {horizon_h}h horizon",
        "orchestrator_model": orchestrator_model(), "critic_model": critic_model(),
        "agents_invoked": ["orchestrator", "forecaster", "planner", "critic"],
        "critic_pass": 1 if res.status == orchestrator.PROPOSED else 0, "critic_loops": int(len(res.verdicts)),
        "proposal_id": proposal_id, "total_tokens": int(cost["total_tokens"]), "cost_usd": float(cost["cost_usd"]),
        "latency_ms": float(elapsed_ms),
        "output_json": json.dumps({"status": res.status, "reason": res.reason, "verdicts": res.verdicts},
                                  ensure_ascii=False, default=str)[:4000],
    }]))
