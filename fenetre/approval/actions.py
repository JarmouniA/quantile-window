"""Dry-Run Sandbox Actions on Human Approval: [SANDBOX] .ics Calendar File + Mock Work Order JSON."""

from __future__ import annotations

from datetime import datetime, timezone
import json
import uuid
from typing import Any

import pandas as pd

from ..config import SANDBOX_OUT_DIR
from ..db import insert_df, tbl


def _fmt_ics_utc(dt: datetime) -> str:
    return dt.strftime("%Y%m%dT%H%M%SZ")


def emit_dry_run_actions(proposal: dict[str, Any], approver: str, reason: str) -> dict[str, Any]:
    """Write [SANDBOX] .ics calendar invite + mock work order JSON and log to ClickHouse `actions` (`dry_run=1`)."""
    SANDBOX_OUT_DIR.mkdir(parents=True, exist_ok=True)
    pid = str(proposal["proposal_id"])
    asset = str(proposal["asset"])
    mw = float(proposal["mw"])
    dur = int(proposal["duration_h"])
    start_dt = pd.Timestamp(proposal["window_start"]).to_pydatetime().replace(tzinfo=None)
    end_dt = pd.Timestamp(proposal["window_end"]).to_pydatetime().replace(tzinfo=None)
    now_utc = datetime.now(timezone.utc).replace(tzinfo=None)

    # 1. [SANDBOX] .ics calendar file
    ics_content = "\r\n".join(
        [
            "BEGIN:VCALENDAR",
            "VERSION:2.0",
            "PRODID:-//Fenetre Occitanie//Mistral x ClickHouse//EN",
            "BEGIN:VEVENT",
            f"UID:{pid}@fenetre-occitanie.sandbox",
            f"DTSTAMP:{_fmt_ics_utc(now_utc)}",
            f"DTSTART:{_fmt_ics_utc(start_dt)}",
            f"DTEND:{_fmt_ics_utc(end_dt)}",
            f"SUMMARY:[SANDBOX] Maintenance Window — {asset} ({mw:.0f} MW, {dur}h)",
            f"DESCRIPTION:Approved by {approver} ({reason or 'Verified via Fenetre Critic'}). "
            f"Worst-case margin q10: {float(proposal['margin_q10_mw']):,.0f} MW. "
            f"Peak residual q50/q90: {float(proposal['peak_q50_mw']):,.0f}/{float(proposal['peak_q90_mw']):,.0f} MW. "
            f"DRY-RUN ONLY — no real grid asset operated.",
            "LOCATION:Occitanie (FR-76)",
            "END:VEVENT",
            "END:VCALENDAR",
            "",
        ]
    )
    ics_name = f"{pid}_sandbox_window.ics"
    ics_path = SANDBOX_OUT_DIR / ics_name
    ics_path.write_text(ics_content, encoding="utf-8")

    # 2. [SANDBOX] Mock Work Order JSON
    wo_payload = {
        "sandbox": True,
        "dry_run": 1,
        "work_order_ref": f"WO-SANDBOX-{pid.split('-')[-1]}",
        "proposal_id": pid,
        "run_id": proposal.get("run_id", ""),
        "region": proposal.get("region", "Occitanie"),
        "asset": asset,
        "capacity_removed_mw": mw,
        "duration_h": dur,
        "approved_window_start_utc": start_dt.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "approved_window_end_utc": end_dt.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "margin_q10_mw": float(proposal["margin_q10_mw"]),
        "peak_q50_mw": float(proposal["peak_q50_mw"]),
        "peak_q90_mw": float(proposal["peak_q90_mw"]),
        "approved_by": approver,
        "approval_reason": reason,
        "approved_at_utc": now_utc.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "notice": "SANDBOX DRY-RUN ONLY — No live RTE/Occitanie SCADA command executed.",
    }
    wo_name = f"{pid}_mock_work_order.json"
    wo_path = SANDBOX_OUT_DIR / wo_name
    wo_path.write_text(json.dumps(wo_payload, indent=2), encoding="utf-8")

    rows = [
        {
            "action_id": f"ACT-ICS-{uuid.uuid4().hex[:6].upper()}",
            "proposal_id": pid,
            "kind": "sandbox_ics",
            "payload": ics_content[:3000],
            "file_path": ics_name,
            "dry_run": 1,
            "created_at": now_utc,
        },
        {
            "action_id": f"ACT-WO-{uuid.uuid4().hex[:6].upper()}",
            "proposal_id": pid,
            "kind": "mock_work_order",
            "payload": json.dumps(wo_payload),
            "file_path": wo_name,
            "dry_run": 1,
            "created_at": now_utc,
        },
    ]
    insert_df(tbl("actions"), pd.DataFrame(rows))
    return {
        "ics_filename": ics_name,
        "work_order_filename": wo_name,
        "work_order": wo_payload,
        "dry_run": True,
    }
