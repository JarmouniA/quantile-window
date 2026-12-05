"""FastAPI Server for Fenêtre on Occitanie (Port 8001 — zero conflict with ERCOT on 8000).

Run:
    uvicorn web.server:app --host 127.0.0.1 --port 8001
"""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
import json
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from fenetre.agents.orchestrator import run_planning_pipeline
from fenetre.approval.approve import approve_proposal, list_proposals
from fenetre.backtest.backtest_runner import run_heldout_backtest
from fenetre.config import (
    DATABASE,
    REGION_CODE,
    REGION_DEFAULT,
    SANDBOX_OUT_DIR,
    SUPPLY_ASSUMED_MW,
    TIMESTRAL_MODEL_ID,
    langfuse_configured,
    orchestrator_model,
    subagent_model,
)
from fenetre.data.load_jobs import read_jobs, read_runbook
from fenetre.data.weather_live import get_occitanie_weather_signals
from fenetre.db import command, query_df, tbl
from fenetre.forecast.timestral import get_forecaster, run_all_4_series_for_ui
from fenetre.llm import _RUN_COST_VAR, call_mistral
from fenetre.plan.optimizer import optimize_maintenance_windows
from langfuse import get_client, observe, propagate_attributes

STATIC_DIR = Path(__file__).parent / "static"


@asynccontextmanager
async def lifespan(_: FastAPI):
    asyncio.create_task(asyncio.to_thread(get_forecaster))
    yield


app = FastAPI(title="Fenêtre // Occitanie Smart Maintenance", lifespan=lifespan)
if STATIC_DIR.exists():
    app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


class AnalyzeRequest(BaseModel):
    asset: str = "Toulouse CCGT Unit 1"
    mw: float = Field(100.0, ge=10.0, le=1000.0)
    duration_h: int = Field(4, ge=1, le=24)
    horizon_h: int = Field(168, ge=24, le=168)
    job_id: str = "J01"
    origin: str = ""
    inject_mismatch: bool = False


class ApproveRequest(BaseModel):
    approver: str = Field(..., min_length=1, max_length=120)
    decision: str = Field(..., pattern="^(approve|reject)$")
    reason: str = ""


class BacktestReq(BaseModel):
    horizon_h: int = Field(168, ge=48, le=168)
    job_duration_h: int = Field(6, ge=2, le=24)
    job_mw: float = Field(150.0, ge=20.0, le=500.0)
    stride_days: int = Field(4, ge=1, le=10)


class ChatRequest(BaseModel):
    message: str = Field(..., min_length=1, max_length=2000)
    asset: str = "Toulouse CCGT Unit 1"
    mw: float = 100.0
    duration_h: int = 4
    horizon_h: int = 168
    context_summary: dict[str, Any] = Field(default_factory=dict)


@app.get("/")
async def index():
    return FileResponse(str(STATIC_DIR / "index.html"))


@app.get("/api/status")
async def api_status() -> dict[str, Any]:
    def _gather():
        counts = {}
        for name in ("raw_eco2mix", "residual_hourly_data", "jobs", "forecasts", "proposals", "actions", "agent_outputs"):
            try:
                counts[name] = int(command(f"SELECT count() FROM {tbl(name)}"))
            except Exception:
                counts[name] = 0
        latest_df, _ = query_df(
            f"SELECT min(ts_utc) AS t0, max(ts_utc) AS t1 FROM {tbl('residual_hourly')} WHERE region = %(r)s",
            {"r": REGION_DEFAULT},
            label="clickhouse:coverage",
        )
        t0 = str(latest_df["t0"].iloc[0])[:16] if not latest_df.empty else ""
        t1 = str(latest_df["t1"].iloc[0])[:16] if not latest_df.empty else ""
        return {
            "database": DATABASE,
            "region": REGION_DEFAULT,
            "region_code": REGION_CODE,
            "supply_assumed_mw": SUPPLY_ASSUMED_MW,
            "orchestrator_model": orchestrator_model(),
            "critic_model": subagent_model(),
            "timestral_model": TIMESTRAL_MODEL_ID,
            "langfuse_ok": langfuse_configured(),
            "coverage": {"start_utc": t0, "end_utc": t1},
            "counts": counts,
            "weather": get_occitanie_weather_signals(),
            "jobs": read_jobs(REGION_DEFAULT),
            "runbook": read_runbook(),
        }

    return await asyncio.to_thread(_gather)


@app.get("/api/bootstrap")
async def api_bootstrap(
    asset: str = "Toulouse CCGT Unit 1",
    job_id: str = "J01",
    mw: float = 100.0,
    duration_h: int = 4,
    horizon_h: int = 168,
) -> dict[str, Any]:
    """Fast initial load: real Occitanie 7-day Timestral-209M forecast + deterministic optimizer (no LLM cost on page open)."""
    def _run():
        fc = run_all_4_series_for_ui(region=REGION_DEFAULT, horizon_h=horizon_h)
        opt = optimize_maintenance_windows(
            forecast_points=fc["series"]["residual_load"]["points"],
            asset=asset,
            mw=mw,
            duration_h=duration_h,
            horizon_h=horizon_h,
            supply_assumed_mw=SUPPLY_ASSUMED_MW,
            job_id=job_id,
            run_id=fc["run_id"],
            forecast_id=fc["series"]["residual_load"]["forecast_id"],
            persist_margin=False,
        )
        return {
            "run_id": fc["run_id"],
            "origin": fc["origin"],
            "horizon_h": horizon_h,
            "forecast_latency_ms": fc["latency_ms"],
            "forecast_ids": fc["forecast_ids"],
            "series": fc["series"],
            "weather": get_occitanie_weather_signals(),
            "optimizer": opt,
            "recommended_plan": opt["plans"][0] if opt["plans"] else None,
            "alternative_plan": opt["plans"][1] if len(opt["plans"]) > 1 else None,
            "bootstrap_only": True,
        }

    return await asyncio.to_thread(_run)


@app.post("/api/analyze/stream")
async def api_analyze_stream(req: AnalyzeRequest):
    """Run full 5-agent Mistral Large 4 + Timestral + Optimizer + Critic pipeline with live SSE steps."""
    loop = asyncio.get_running_loop()
    queue: asyncio.Queue[tuple[str, dict[str, Any]] | None] = asyncio.Queue()

    def emit(ev_type: str, payload: dict[str, Any]) -> None:
        loop.call_soon_threadsafe(queue.put_nowait, (ev_type, payload))

    def worker() -> None:
        try:
            res = run_planning_pipeline(
                asset=req.asset,
                mw=req.mw,
                duration_h=req.duration_h,
                horizon_h=req.horizon_h,
                job_id=req.job_id,
                origin=req.origin,
                inject_mismatch=req.inject_mismatch,
                emit=emit,
            )
            emit("result", res)
        except Exception as exc:
            emit("error", {"message": str(exc)})
        finally:
            loop.call_soon_threadsafe(queue.put_nowait, None)

    task = asyncio.create_task(asyncio.to_thread(worker))

    async def gen():
        try:
            while True:
                item = await queue.get()
                if item is None:
                    yield "event: end\ndata: {}\n\n"
                    break
                ev, pl = item
                yield f"event: {ev}\ndata: {json.dumps(pl, default=str)}\n\n"
        finally:
            await task

    return StreamingResponse(
        gen(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "Connection": "keep-alive", "X-Accel-Buffering": "no"},
    )


@app.get("/api/proposals")
async def api_list_proposals(limit: int = 40) -> dict[str, Any]:
    items = await asyncio.to_thread(list_proposals, limit)
    return {"proposals": items}


@app.post("/api/proposals/{proposal_id}/decide")
async def api_decide_proposal(proposal_id: str, req: ApproveRequest) -> dict[str, Any]:
    try:
        return await asyncio.to_thread(approve_proposal, proposal_id, req.approver, req.decision, req.reason)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.get("/api/sandbox/{filename}")
async def api_download_sandbox(filename: str):
    """Download generated [SANDBOX] .ics calendar file or mock work order JSON."""
    safe_name = Path(filename).name
    target = SANDBOX_OUT_DIR / safe_name
    if not target.exists():
        raise HTTPException(status_code=404, detail="Sandbox artifact not found")
    media = "text/calendar" if safe_name.endswith(".ics") else "application/json"
    return FileResponse(str(target), media_type=media, filename=safe_name)


@app.post("/api/backtest")
async def api_backtest(req: BacktestReq) -> dict[str, Any]:
    try:
        return await asyncio.to_thread(
            run_heldout_backtest,
            REGION_DEFAULT,
            req.horizon_h,
            req.job_duration_h,
            req.job_mw,
            req.stride_days,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@observe(name="fenetre-occitanie-chat", as_type="agent")
def _run_grounded_chat(req: ChatRequest) -> dict[str, Any]:
    runbook = read_runbook()[:1800]
    ctx_json = json.dumps(req.context_summary, default=str)[:4500]
    prompt = (
        f"You are the Mistral Large 4 Orchestrator for Fenêtre on Occitanie (FR-76), an AI predictive maintenance "
        f"window scheduler backed by ClickHouse Cloud (live ODRÉ éCO2mix data), Timestral-209M (q10/q50/q90), "
        f"and a deterministic max-min margin_q10 optimizer.\n\n"
        f"ACTIVE JOB: {req.asset} ({req.mw} MW offline for {req.duration_h}h across {req.horizon_h}h horizon)\n"
        f"LIVE GROUNDED CONTEXT (ONLY cite numbers present here!):\n{ctx_json}\n\n"
        f"COORDINATOR RUNBOOK (R1–R10):\n{runbook}\n\n"
        f"OPERATOR QUESTION: {req.message}\n\n"
        f"Answer clearly, concisely, and strictly grounded in the numbers above (use bold key metrics, bullet points, "
        f"and explain the solar/residual-load trade-off vs habitual midday when relevant). Never invent numbers. "
        f"Remind the operator that no real grid action runs without named human approval."
    )
    resp = call_mistral(
        span_name="orchestrator-qa-chat",
        model=orchestrator_model(),
        messages=[{"role": "user", "content": prompt}],
        temperature=0.1,
        max_tokens=900,
    )
    trace_url = ""
    if langfuse_configured():
        try:
            trace_url = get_client().get_trace_url() or ""
        except Exception:
            pass
    return {
        "reply": resp["text"],
        "model": resp["model"],
        "total_tokens": resp["total_tokens"],
        "cost_usd": resp["cost_usd"],
        "latency_ms": resp["latency_ms"],
        "trace_url": trace_url,
    }


@app.post("/api/chat")
async def api_chat(req: ChatRequest) -> dict[str, Any]:
    """Grounded Q&A with Mistral Large 4 routed strictly through fenetre/llm.py into Langfuse."""
    def _exec():
        tok = _RUN_COST_VAR.set({"input_tokens": 0, "output_tokens": 0, "total_tokens": 0, "cost_usd": 0.0, "calls": []})
        try:
            if langfuse_configured():
                with propagate_attributes(user_id="occitanie-coordinator", tags=["fenetre-occitanie", "chat-qa"]):
                    res = _run_grounded_chat(req)
                try:
                    get_client().flush()
                except Exception:
                    pass
                return res
            return _run_grounded_chat(req)
        finally:
            _RUN_COST_VAR.reset(tok)

    return await asyncio.to_thread(_exec)
