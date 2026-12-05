"""5-Agent Orchestrator for Fenêtre on Occitanie.

Pipeline ("One decision, five perspectives"):
  1. Orchestrator (Mistral Large 4 via `fenetre/llm.py`) — Plans the run & chooses among optimizer Top 3
  2. Forecast Agent (Timestral-209M) — 7-day q10/q50/q90 forecast across Net Load, Consumption, Wind & Solar
  3. Risk & Weather Signals — Live 6-point Occitanie Open-Meteo signals + margin_q10 headroom evaluation
  4. Planner (Deterministic Max-Min Margin Optimizer) — Ranks Top 3 feasible windows vs habitual midday slot
  5. Verification (Code Grounding + Mistral Runbook Critic) — Up to 2 retry loops; pauses at Named Human Gate!
"""

from __future__ import annotations

from datetime import datetime, timezone
import json
import re
import time
from typing import Any, Callable
import uuid

from langfuse import get_client, observe, propagate_attributes
import pandas as pd

from ..config import REGION_DEFAULT, SUPPLY_ASSUMED_MW, langfuse_configured, orchestrator_model, subagent_model
from ..data.load_jobs import read_jobs, read_runbook
from ..data.weather_live import get_occitanie_weather_signals
from ..db import _SQL_EMIT_VAR, _SQL_LOG_VAR, insert_df, tbl
from ..forecast.timestral import run_all_4_series_for_ui
from ..llm import _RUN_COST_VAR, call_mistral
from ..plan.optimizer import optimize_maintenance_windows
from .critic import run_critic

EmitFn = Callable[[str, dict[str, Any]], None]


def _default_choice(plan_res: dict[str, Any]) -> dict[str, Any]:
    top = plan_res["plans"][0]
    gain = plan_res.get("headroom_gain_vs_midday_mw", 0.0)
    return {
        "plan_id": top["plan_id"],
        "headline": f"Lowest net-load risk window with {top['min_margin_q10_mw']:,.0f} MW worst-case headroom",
        "reasons": [
            f"Worst-case residual peak stays at {top['peak_q90_gw']} GW (q90) vs {top['peak_q50_gw']} GW median (q50).",
            f"Preserves {top['min_margin_q10_mw']:,.0f} MW worst-case margin (q10) — {gain:+,.0f} MW better than Occitanie's habitual midday slot.",
            f"Zero MWh placed in the tightest decile and zero overlap with winter evening peak hours (18:00–21:00 Paris).",
        ],
        "numbers_cited": [
            {"value": top["peak_q50_gw"], "unit": "GW", "source_ref": f"plan:{top['plan_id']}.peak_q50_gw"},
            {"value": top["peak_q90_gw"], "unit": "GW", "source_ref": f"plan:{top['plan_id']}.peak_q90_gw"},
            {"value": top["min_margin_q10_mw"], "unit": "MW", "source_ref": f"plan:{top['plan_id']}.min_margin_q10_mw"},
        ],
    }


def _ask_orchestrator_choice(
    plan_res: dict[str, Any],
    weather: dict[str, Any],
    prior_critic: dict[str, Any] | None = None,
    loop: int = 1,
) -> dict[str, Any]:
    """Mistral Large 4 selects among Top 3 feasible plans with strict JSON citations."""
    top3 = plan_res["plans"]
    habit = plan_res.get("habitual_midday_baseline")
    retry_note = ""
    if prior_critic:
        retry_note = (
            f"\nPREVIOUS CRITIC REJECTION (LOOP {loop - 1}):\n{json.dumps(prior_critic)}\n"
            f"Fix every cited number so it matches the exact optimizer JSON below.\n"
        )

    prompt = (
        f"You are the Mistral Large 4 Orchestrator for Fenêtre (Occitanie grid maintenance scheduler).\n"
        f"Context: In Occitanie, planners book short maintenance at midday by habit because of solar. "
        f"You test that habit against Timestral-209M's q10–q90 residual load forecast.\n\n"
        f"JOB: {plan_res['asset']} ({plan_res['mw']} MW offline for {plan_res['duration_h']} hours)\n"
        f"WEATHER SIGNALS (6 Occitanie points): temp={weather['temp_c']}°C, wind_100m={weather['wind_100m_ms']} m/s, cloud={weather['cloud_cover_pct']}%\n"
        f"OPTIMIZER TOP 3 FEASIBLE PLANS:\n{json.dumps(top3, indent=2)}\n"
        f"HABITUAL MIDDAY BASELINE:\n{json.dumps(habit)}\n"
        f"HEADROOM GAIN VS MIDDAY (P1): {plan_res.get('headroom_gain_vs_midday_mw', 0)} MW\n"
        f"{retry_note}\n"
        f"Choose the best plan_id (normally P1 unless a runbook issue exists). "
        f"EVERY number in your reasons MUST be listed in `numbers_cited` with exact `source_ref` like "
        f"`plan:P1.min_margin_q10_mw`, `plan:P1.peak_q50_gw`, `plan:P1.peak_q90_gw`, `plan:P1.min_margin_q50_mw`.\n"
        f"Return STRICT JSON ONLY:\n"
        f"{{\n"
        f"  \"plan_id\": \"P1\",\n"
        f"  \"headline\": \"One crisp sentence (<=16 words) explaining why this slot wins\",\n"
        f"  \"reasons\": [\"Bullet 1 citing exact q50/q90 GW\", \"Bullet 2 comparing vs habitual midday\", \"Bullet 3 citing weather/runbook safety\"],\n"
        f"  \"numbers_cited\": [{{\"value\": 2.1, \"unit\": \"GW\", \"source_ref\": \"plan:P1.peak_q50_gw\"}}]\n"
        f"}}"
    )
    try:
        resp = call_mistral(
            span_name=f"orchestrator-select-plan-loop-{loop}",
            model=orchestrator_model(),
            messages=[{"role": "user", "content": prompt}],
            temperature=0.0,
            max_tokens=1100,
            response_format={"type": "json_object"},
        )
        raw = re.sub(r"^```(?:json)?|```$", "", resp["text"].strip()).strip()
        parsed = json.loads(raw)
        if parsed.get("plan_id") in {p["plan_id"] for p in top3} and parsed.get("reasons"):
            return parsed
    except Exception:
        pass
    return _default_choice(plan_res)


@observe(name="fenetre-occitanie-run", as_type="agent")
def _execute_pipeline(
    *,
    asset: str,
    mw: float,
    duration_h: int,
    horizon_h: int,
    job_id: str,
    origin: str,
    inject_mismatch: bool,
    emit: EmitFn | None,
) -> dict[str, Any]:
    t0 = time.perf_counter()
    run_id = f"FEN-{datetime.now(timezone.utc).strftime('%H%M%S')}-{uuid.uuid4().hex[:4].upper()}"
    agents_invoked: list[str] = []

    def _ev(kind: str, data: dict[str, Any]) -> None:
        if emit:
            emit(kind, data)

    # 1. Orchestrator plans
    agents_invoked.append("orchestrator")
    _ev("agent", {"step": "orchestrator", "status": "running", "label": "Orchestrator (Mistral Large 4) planning Occitanie run..."})

    # 2. Forecast Agent — Timestral-209M across Net Load, Consumption, Wind & Solar
    agents_invoked.append("forecaster")
    _ev("agent", {"step": "forecaster", "status": "running", "label": "Forecast Agent running Timestral-209M (7-day q10–q90)..."})
    fc_bundle = run_all_4_series_for_ui(region=REGION_DEFAULT, origin=origin, horizon_h=horizon_h, run_id=run_id)
    _ev("agent", {"step": "forecaster", "status": "done", "label": f"Timestral-209M 4×{horizon_h}h in {fc_bundle['latency_ms']} ms"})

    # 3. Risk & Weather Signals
    agents_invoked.append("risk")
    _ev("agent", {"step": "risk", "status": "running", "label": "Risk Agent reading 6-point Occitanie weather & margin..."})
    weather = get_occitanie_weather_signals()
    jobs = read_jobs(REGION_DEFAULT)
    _ev("agent", {"step": "risk", "status": "done", "label": f"Temp {weather['temp_c']}°C · Wind {weather['wind_100m_ms']} m/s · Cloud {int(weather['cloud_cover_pct'])}%"})

    # 4. Planner — Deterministic Max-Min Margin Optimizer (Top 3 plans)
    agents_invoked.append("planner")
    _ev("agent", {"step": "planner", "status": "running", "label": "Planner optimizing worst-case margin_q10 across 168h..."})
    res_series = fc_bundle["series"]["residual_load"]
    plan_res = optimize_maintenance_windows(
        forecast_points=res_series["points"],
        asset=asset,
        mw=mw,
        duration_h=duration_h,
        horizon_h=horizon_h,
        supply_assumed_mw=SUPPLY_ASSUMED_MW,
        job_id=job_id,
        run_id=run_id,
        forecast_id=res_series["forecast_id"],
        persist_margin=True,
    )
    _ev("agent", {"step": "planner", "status": "done", "label": f"Ranked Top 3 windows (+{plan_res['headroom_gain_vs_midday_mw']:,.0f} MW vs midday)"})

    # 5. Orchestrator selects among Top 3 + Critic checks grounding & runbook (up to 2 loops!)
    agents_invoked.append("critic")
    tool_bundle = {
        "forecast": {
            "forecast_id": res_series["forecast_id"],
            "origin": fc_bundle["origin"],
            "horizon_h": fc_bundle["horizon_h"],
            "latency_ms": fc_bundle["latency_ms"],
        },
        "plan": plan_res,
        "weather": weather,
        "jobs_count": len(jobs),
    }

    critic_history: list[dict[str, Any]] = []
    choice = _default_choice(plan_res)
    verdict = None

    for loop in (1, 2):
        _ev("agent", {"step": "orchestrator", "status": "running", "label": f"Orchestrator selecting window & citing numbers (loop {loop})..."})
        choice = _ask_orchestrator_choice(plan_res, weather, prior_critic=critic_history[-1] if critic_history else None, loop=loop)
        _ev("agent", {"step": "critic", "status": "running", "label": f"Critic verifying numeric grounding & runbook R1–R10 (loop {loop})..."})
        verdict = run_critic(choice, tool_bundle, loop=loop, inject_mismatch=inject_mismatch)
        critic_history.append(
            {
                "loop": loop,
                "passed": verdict.passed,
                "mismatches": verdict.mismatches,
                "runbook_flags": verdict.runbook_flags,
                "summary": verdict.summary,
                "injected_test": verdict.injected_test,
            }
        )
        if verdict.passed:
            break

    assert verdict is not None
    _ev(
        "agent",
        {
            "step": "critic",
            "status": "done",
            "label": f"Critic {'PASSED' if verdict.passed else 'STOPPED & ASKED HUMAN'} (loop {verdict.loop})",
        },
    )
    _ev("agent", {"step": "orchestrator", "status": "done", "label": "Ready for named human validation"})

    chosen_plan = next(
        (p for p in plan_res["plans"] if p["plan_id"] == choice.get("plan_id")),
        plan_res["plans"][0],
    )
    alternative_plan = next(
        (p for p in plan_res["plans"] if p["plan_id"] != chosen_plan["plan_id"]),
        None,
    )

    trace_id = ""
    trace_url = ""
    cost_bucket = _RUN_COST_VAR.get() or {}
    total_tokens = int(cost_bucket.get("total_tokens", 0))
    cost_usd = float(cost_bucket.get("cost_usd", 0.0))
    llm_calls = list(cost_bucket.get("calls") or [])
    elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 1)

    grounding_score = 1.0 if (verdict.passed and len(verdict.mismatches) == 0) else 0.0
    if langfuse_configured():
        try:
            lf = get_client()
            trace_id = lf.get_current_trace_id() or ""
            trace_url = lf.get_trace_url() or ""
            lf.score_current_trace(
                name="grounding_pass_rate",
                value=grounding_score,
                comment=f"loop={verdict.loop}, injected_test={inject_mismatch}, mismatches={len(verdict.mismatches)}",
            )
            lf.score_current_trace(
                name="run_cost_usd",
                value=round(cost_usd, 6),
                comment=f"model={orchestrator_model()} + {subagent_model()} (estimate)",
            )
        except Exception:
            pass

    # Persist proposal into ClickHouse Cloud (`fenetre_occitanie.proposals`)
    proposal_id = f"PROP-{datetime.now(timezone.utc).strftime('%H%M%S')}-{uuid.uuid4().hex[:4].upper()}"
    now_utc = datetime.now(timezone.utc).replace(tzinfo=None)
    habit_start = (
        pd.Timestamp(plan_res["habitual_midday_baseline"]["window_start"]).to_pydatetime()
        if plan_res.get("habitual_midday_baseline")
        else pd.Timestamp(chosen_plan["window_start"]).to_pydatetime()
    )

    prop_row = {
        "proposal_id": proposal_id,
        "run_id": run_id,
        "forecast_ids": list(fc_bundle["forecast_ids"].values()),
        "plan_id": chosen_plan["plan_id"],
        "job_id": job_id,
        "region": REGION_DEFAULT,
        "asset": asset,
        "mw": float(mw),
        "duration_h": int(duration_h),
        "action": "shift" if chosen_plan["window_start"] != (plan_res.get("habitual_midday_baseline") or {}).get("window_start") else "keep",
        "original_start": habit_start,
        "window_start": pd.Timestamp(chosen_plan["window_start"]).to_pydatetime(),
        "window_end": pd.Timestamp(chosen_plan["window_end"]).to_pydatetime(),
        "margin_q10_mw": float(chosen_plan["min_margin_q10_mw"]),
        "margin_q50_mw": float(chosen_plan["min_margin_q50_mw"]),
        "peak_q50_mw": float(chosen_plan["peak_q50_mw"]),
        "peak_q90_mw": float(chosen_plan["peak_q90_mw"]),
        "numbers_used_json": json.dumps(choice.get("numbers_cited", [])),
        "reasoning": f"{choice.get('headline', '')} — " + " | ".join(choice.get("reasons", [])),
        "critic_pass": 1 if verdict.passed else 0,
        "critic_summary": verdict.summary[:400],
        "status": "proposed" if verdict.passed else "needs_review",
        "approver": "",
        "approval_reason": "",
        "approved_at": datetime(1970, 1, 1),
        "trace_id": trace_id,
        "trace_url": trace_url,
        "cost_usd": cost_usd,
        "created_at": now_utc,
    }
    insert_df(tbl("proposals"), pd.DataFrame([prop_row]))

    # Rule #2: Log full agent output to ClickHouse `agent_outputs`
    insert_df(
        tbl("agent_outputs"),
        pd.DataFrame(
            [
                {
                    "run_id": run_id,
                    "created_at": now_utc,
                    "trace_id": trace_id,
                    "trigger_summary": f"{asset} · {mw} MW · {duration_h}h · {horizon_h}h horizon",
                    "orchestrator_model": orchestrator_model(),
                    "critic_model": subagent_model(),
                    "agents_invoked": agents_invoked,
                    "critic_pass": 1 if verdict.passed else 0,
                    "critic_loops": int(verdict.loop),
                    "proposal_id": proposal_id,
                    "total_tokens": total_tokens,
                    "cost_usd": cost_usd,
                    "latency_ms": float(elapsed_ms),
                    "output_json": json.dumps({"choice": choice, "critic_history": critic_history})[:4000],
                }
            ]
        ),
    )

    sql_queries = list(_SQL_LOG_VAR.get() or [])
    return {
        "run_id": run_id,
        "proposal_id": proposal_id,
        "region": REGION_DEFAULT,
        "origin": fc_bundle["origin"],
        "horizon_h": horizon_h,
        "forecast_ids": fc_bundle["forecast_ids"],
        "forecast_latency_ms": fc_bundle["latency_ms"],
        "series": fc_bundle["series"],
        "weather": weather,
        "optimizer": plan_res,
        "recommended_plan": chosen_plan,
        "alternative_plan": alternative_plan,
        "choice": choice,
        "critic": critic_history[-1],
        "critic_history": critic_history,
        "agents_invoked": agents_invoked,
        "llm_calls": llm_calls,
        "sql_queries": sql_queries,
        "total_tokens": total_tokens,
        "cost_usd": cost_usd,
        "elapsed_ms": elapsed_ms,
        "grounding_pass_rate": grounding_score,
        "trace_id": trace_id,
        "trace_url": trace_url,
        "runbook_preview": read_runbook(),
    }


def run_planning_pipeline(
    *,
    asset: str = "Toulouse CCGT Unit 1",
    mw: float = 100.0,
    duration_h: int = 4,
    horizon_h: int = 168,
    job_id: str = "J01",
    origin: str = "",
    inject_mismatch: bool = False,
    emit: EmitFn | None = None,
) -> dict[str, Any]:
    tok_cost = _RUN_COST_VAR.set({"input_tokens": 0, "output_tokens": 0, "total_tokens": 0, "cost_usd": 0.0, "calls": []})
    tok_sql = _SQL_LOG_VAR.set([])
    tok_emit = _SQL_EMIT_VAR.set((lambda m: emit("sql", m)) if emit else None)
    try:
        tags = ["fenetre-occitanie", "track3-plant-room", f"asset:{asset[:24]}"]
        if inject_mismatch:
            tags.append("injected-mismatch-test")
        if langfuse_configured():
            with propagate_attributes(user_id="occitanie-coordinator", tags=tags):
                res = _execute_pipeline(
                    asset=asset,
                    mw=mw,
                    duration_h=duration_h,
                    horizon_h=horizon_h,
                    job_id=job_id,
                    origin=origin,
                    inject_mismatch=inject_mismatch,
                    emit=emit,
                )
            try:
                get_client().flush()
            except Exception:
                pass
            return res
        return _execute_pipeline(
            asset=asset,
            mw=mw,
            duration_h=duration_h,
            horizon_h=horizon_h,
            job_id=job_id,
            origin=origin,
            inject_mismatch=inject_mismatch,
            emit=emit,
        )
    finally:
        _RUN_COST_VAR.reset(tok_cost)
        _SQL_LOG_VAR.reset(tok_sql)
        _SQL_EMIT_VAR.reset(tok_emit)
