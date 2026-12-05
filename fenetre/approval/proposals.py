"""Write an agent Proposal into ClickHouse `proposals`, with the columns approve.py and the web UI read.

The agents' ToolBox calls record_proposal() for every proposal row (status `proposed` or `rejected`) when it runs on
real tools (USE_STUBS=0). The table is append-only: approve.py adds the human's decision as a new row with the same
proposal_id. Figures that are not in the Proposal contract (asset, MW, margins, peaks) are copied from this run's tool
outputs, never recomputed or invented: the plan's margins, and the job window's q50/q90 peaks from the stored forecast.
"""
from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any, Dict

import pandas as pd

from .. import llm
from ..agents.schemas import Proposal
from ..config import REGION_DEFAULT
from ..db import insert_df, tbl

NEVER = datetime(1970, 1, 1)  # approved_at of a row nobody approved yet (the column is not Nullable)


def _utc_naive(v: Any) -> datetime:
    dt = datetime.fromisoformat(str(v).replace("Z", "+00:00"))
    return dt.astimezone(timezone.utc).replace(tzinfo=None) if dt.tzinfo else dt


def proposal_row(proposal: Proposal, outputs: Dict[str, Any]) -> Dict[str, Any]:
    """The `proposals` row for one Proposal. Raises KeyError if the plan or job is not in this run's outputs."""
    from ..forecast.timestral import canonical_region, forecast_points
    from ..plan.optimizer import window_stats

    plans = {p["plan_id"]: p for p in (outputs.get("plan") or {}).get("plans") or []}
    plan = plans[proposal.plan_id]
    jobs = {j["job_id"]: j for j in (outputs.get("read_jobs") or {}).get("jobs") or []}
    job = jobs[proposal.job_id]
    peaks = window_stats(forecast_points(proposal.forecast_ids[0]), proposal.window_start, proposal.window_end)
    first = proposal.reasoning.splitlines()[0] if proposal.reasoning else ""
    ctx = llm.current_run()
    return {
        "proposal_id": proposal.proposal_id,
        "run_id": proposal.run_id,
        "forecast_ids": list(proposal.forecast_ids),
        "plan_id": proposal.plan_id,
        "job_id": proposal.job_id,
        "region": canonical_region(str(job.get("region") or REGION_DEFAULT)),
        "asset": str(job.get("asset", "")),
        "mw": float(job["mw"]),
        "duration_h": int(round(float(job["duration_h"]))),
        "action": proposal.action,
        "original_start": _utc_naive(job.get("scheduled_start") or proposal.window_start),
        "window_start": _utc_naive(proposal.window_start),
        "window_end": _utc_naive(proposal.window_end),
        "margin_q10_mw": float(plan["min_margin_q10_mw"]),
        "margin_q50_mw": float(plan["min_margin_q50_mw"]),
        "peak_q50_mw": peaks["peak_q50_mw"],
        "peak_q90_mw": peaks["peak_q90_mw"],
        "numbers_used_json": json.dumps([n.to_dict() for n in proposal.numbers_used], ensure_ascii=False),
        "reasoning": proposal.reasoning,
        "critic_pass": 1 if proposal.status == "proposed" else 0,
        "critic_summary": (first.strip("[]") if first.startswith("[") else "critic passed")[:400],
        "status": proposal.status,
        "approver": proposal.approver or "",
        "approval_reason": "",
        "approved_at": _utc_naive(proposal.approved_at) if proposal.approved_at else NEVER,
        "trace_id": (ctx.trace_id if ctx else None) or "",
        "trace_url": proposal.trace_url or (ctx.trace_url if ctx else None) or "",
        "cost_usd": float(llm.run_cost(ctx)["cost_usd"]) if ctx else 0.0,
        "created_at": datetime.now(timezone.utc).replace(tzinfo=None),
    }


def record_proposal(proposal: Proposal, outputs: Dict[str, Any]) -> Dict[str, Any]:
    """Insert one row. Errors propagate: a proposal that was not stored must not look stored."""
    insert_df(tbl("proposals"), pd.DataFrame([proposal_row(proposal.validate(), outputs)]))
    return {"stored_in": tbl("proposals")}
