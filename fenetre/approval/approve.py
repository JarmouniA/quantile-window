"""Named Human Approval Gate (Append-Only ClickHouse Proposals + Closed-Loop Langfuse Scoring)."""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
from typing import Any

from langfuse import get_client
import pandas as pd

from ..config import langfuse_configured
from ..db import insert_df, query_df, tbl
from .actions import emit_dry_run_actions


def list_proposals(limit: int = 40) -> list[dict[str, Any]]:
    """Return latest state of every proposal (deduplicating append-only rows by latest created_at)."""
    df, _ = query_df(
        f"""
        SELECT
            proposal_id,
            argMax(run_id, created_at) AS run_id,
            argMax(plan_id, created_at) AS plan_id,
            argMax(job_id, created_at) AS job_id,
            argMax(region, created_at) AS region,
            argMax(asset, created_at) AS asset,
            argMax(mw, created_at) AS mw,
            argMax(duration_h, created_at) AS duration_h,
            argMax(action, created_at) AS action,
            argMax(window_start, created_at) AS window_start,
            argMax(window_end, created_at) AS window_end,
            argMax(margin_q10_mw, created_at) AS margin_q10_mw,
            argMax(margin_q50_mw, created_at) AS margin_q50_mw,
            argMax(peak_q50_mw, created_at) AS peak_q50_mw,
            argMax(peak_q90_mw, created_at) AS peak_q90_mw,
            argMax(reasoning, created_at) AS reasoning,
            argMax(critic_pass, created_at) AS critic_pass,
            argMax(critic_summary, created_at) AS critic_summary,
            argMax(status, created_at) AS status,
            argMax(approver, created_at) AS approver,
            argMax(approval_reason, created_at) AS approval_reason,
            argMax(approved_at, created_at) AS approved_at,
            argMax(trace_id, created_at) AS trace_id,
            argMax(trace_url, created_at) AS trace_url,
            argMax(cost_usd, created_at) AS cost_usd,
            max(created_at) AS updated_at
        FROM {tbl('proposals')}
        GROUP BY proposal_id
        ORDER BY updated_at DESC
        LIMIT %(lim)s
        """,
        {"lim": int(limit)},
        label="clickhouse:list_proposals",
        note="Latest append-only proposal states",
    )
    items = []
    for _, r in df.iterrows():
        pid = str(r["proposal_id"])
        items.append(
            {
                "proposal_id": pid,
                "run_id": str(r["run_id"]),
                "plan_id": str(r["plan_id"]),
                "job_id": str(r["job_id"]),
                "region": str(r["region"]),
                "asset": str(r["asset"]),
                "mw": float(r["mw"]),
                "duration_h": int(r["duration_h"]),
                "action": str(r["action"]),
                "window_start": str(r["window_start"])[:16],
                "window_end": str(r["window_end"])[:16],
                "margin_q10_mw": round(float(r["margin_q10_mw"]), 1),
                "margin_q50_mw": round(float(r["margin_q50_mw"]), 1),
                "peak_q50_mw": round(float(r["peak_q50_mw"]), 1),
                "peak_q90_mw": round(float(r["peak_q90_mw"]), 1),
                "reasoning": str(r["reasoning"]),
                "critic_pass": bool(int(r["critic_pass"])),
                "critic_summary": str(r["critic_summary"]),
                "status": str(r["status"]),
                "approver": str(r["approver"]),
                "approval_reason": str(r["approval_reason"]),
                "approved_at": str(r["approved_at"])[:19] if str(r["approved_at"])[:4] != "1970" else "",
                "trace_id": str(r["trace_id"]),
                "trace_url": str(r["trace_url"]),
                "cost_usd": round(float(r["cost_usd"]), 6),
                "updated_at": str(r["updated_at"])[:19],
                "ics_file": f"{pid}_sandbox_window.ics" if str(r["status"]) == "executed" else "",
                "work_order_file": f"{pid}_mock_work_order.json" if str(r["status"]) == "executed" else "",
            }
        )
    return items


def approve_proposal(
    proposal_id: str,
    approver: str,
    decision: str,
    reason: str = "",
) -> dict[str, Any]:
    """Named human approves or rejects a proposal; append-only ClickHouse row + dry-run actions + Langfuse score."""
    dec = decision.strip().lower()
    if dec not in {"approve", "reject"}:
        raise ValueError("decision must be 'approve' or 'reject'")
    approver_clean = approver.strip() or "Occitanie Coordinator"
    reason_clean = reason.strip()[:300]

    df, _ = query_df(
        f"""
        SELECT *
        FROM {tbl('proposals')}
        WHERE proposal_id = %(pid)s
        ORDER BY created_at DESC
        LIMIT 1
        """,
        {"pid": proposal_id},
        label="clickhouse:get_proposal",
    )
    if df.empty:
        raise KeyError(f"Proposal '{proposal_id}' not found.")

    orig = df.iloc[0].to_dict()
    now_utc = datetime.now(timezone.utc).replace(tzinfo=None)
    new_status = "executed" if dec == "approve" else "rejected"

    new_row = {
        "proposal_id": str(orig["proposal_id"]),
        "run_id": str(orig["run_id"]),
        "forecast_ids": list(orig["forecast_ids"]) if orig.get("forecast_ids") is not None else [],
        "plan_id": str(orig["plan_id"]),
        "job_id": str(orig["job_id"]),
        "region": str(orig["region"]),
        "asset": str(orig["asset"]),
        "mw": float(orig["mw"]),
        "duration_h": int(orig["duration_h"]),
        "action": str(orig["action"]),
        "original_start": pd.Timestamp(orig["original_start"]).to_pydatetime().replace(tzinfo=None),
        "window_start": pd.Timestamp(orig["window_start"]).to_pydatetime().replace(tzinfo=None),
        "window_end": pd.Timestamp(orig["window_end"]).to_pydatetime().replace(tzinfo=None),
        "margin_q10_mw": float(orig["margin_q10_mw"]),
        "margin_q50_mw": float(orig["margin_q50_mw"]),
        "peak_q50_mw": float(orig["peak_q50_mw"]),
        "peak_q90_mw": float(orig["peak_q90_mw"]),
        "numbers_used_json": str(orig["numbers_used_json"]),
        "reasoning": str(orig["reasoning"]),
        "critic_pass": int(orig["critic_pass"]),
        "critic_summary": str(orig["critic_summary"]),
        "status": new_status,
        "approver": approver_clean,
        "approval_reason": reason_clean,
        "approved_at": now_utc,
        "trace_id": str(orig["trace_id"]),
        "trace_url": str(orig["trace_url"]),
        "cost_usd": float(orig["cost_usd"]),
        "created_at": now_utc,
    }
    insert_df(tbl("proposals"), pd.DataFrame([new_row]))

    sandbox_res = None
    if dec == "approve":
        sandbox_res = emit_dry_run_actions(new_row, approver_clean, reason_clean)

    # Closed-loop Langfuse expert_approval score linked directly to the run's trace!
    lf_scored = False
    trace_id = str(orig["trace_id"])
    if langfuse_configured() and trace_id:
        try:
            lf = get_client()
            lf.create_score(
                trace_id=trace_id,
                name="expert_approval",
                value=1.0 if dec == "approve" else 0.0,
                comment=f"{new_status.upper()} by {approver_clean}: {reason_clean}".strip(),
            )
            lf.flush()
            lf_scored = True
        except Exception:
            lf_scored = False

    return {
        "proposal_id": proposal_id,
        "status": new_status,
        "approver": approver_clean,
        "reason": reason_clean,
        "approved_at": now_utc.isoformat() + "Z",
        "sandbox_actions": sandbox_res,
        "langfuse_scored": lf_scored,
        "trace_url": str(orig["trace_url"]),
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="CLI Human Approval for Fenêtre Occitanie")
    parser.add_argument("--list", action="store_true")
    parser.add_argument("--proposal-id", default="")
    parser.add_argument("--approver", default="Occitanie Coordinator")
    parser.add_argument("--decision", choices=["approve", "reject"], default="approve")
    parser.add_argument("--reason", default="Headroom verified")
    args = parser.parse_args()

    if args.list or not args.proposal_id:
        print(json.dumps(list_proposals(20), indent=2))
    else:
        print(json.dumps(approve_proposal(args.proposal_id, args.approver, args.decision, args.reason), indent=2))


if __name__ == "__main__":
    main()
