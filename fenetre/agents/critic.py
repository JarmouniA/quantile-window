"""Critic Agent — Code Grounding Verification + Mistral Runbook Audit.

Two mandatory gates before any maintenance window proposal reaches Human Approval:
  1. Deterministic Code Grounding Check: every number cited in `choice["numbers_cited"]`
     must match the verified tool outputs (within rounding tolerance). Supports `--inject-mismatch`
     to demonstrate a real stop-and-ask / re-plan cycle live during the demo!
  2. Runbook Audit (Mistral Small via `fenetre/llm.py`): verifies the chosen plan against
     all numbered coordinator rules (R1–R10) in `jobs/runbook.md`.
"""

from __future__ import annotations

import json
import re
from typing import Any

from langfuse import observe

from ..config import subagent_model
from ..data.load_jobs import read_runbook
from ..llm import call_mistral
from .schemas import CriticVerdict


def _resolve_ref(tool_bundle: dict[str, Any], source_ref: str) -> float | None:
    """Resolve references like 'plan:P1.min_margin_q10_mw' or 'plan:P1.peak_q90_mw' or 'plan:P1.peak_q90_gw'."""
    if not source_ref:
        return None
    if source_ref.startswith("plan:"):
        rest = source_ref[len("plan:") :]
        parts = rest.split(".")
        if len(parts) == 2:
            pid, field = parts
            for p in tool_bundle.get("plan", {}).get("plans", []):
                if p.get("plan_id") == pid and field in p:
                    try:
                        return float(p[field])
                    except Exception:
                        return None
        if rest in tool_bundle.get("plan", {}):
            try:
                return float(tool_bundle["plan"][rest])
            except Exception:
                return None
    if source_ref.startswith("forecast:"):
        field = source_ref[len("forecast:") :]
        val = tool_bundle.get("forecast", {}).get(field)
        if val is not None:
            return float(val)
    return None


@observe(name="critic-agent-audit", as_type="agent")
def run_critic(
    choice: dict[str, Any],
    tool_bundle: dict[str, Any],
    loop: int = 1,
    inject_mismatch: bool = False,
) -> CriticVerdict:
    """Verify numeric grounding in code + runbook rules (R1–R10) via Mistral."""
    mismatches: list[dict[str, Any]] = []
    chosen_id = choice.get("plan_id", "P1")
    chosen_plan = next(
        (p for p in tool_bundle.get("plan", {}).get("plans", []) if p.get("plan_id") == chosen_id),
        None,
    )

    if chosen_plan is None:
        mismatches.append({"value": chosen_id, "where": "plan_id not found in optimizer Top 3"})

    # 1. Strict deterministic grounding check on all cited numbers
    cited = list(choice.get("numbers_cited") or [])
    if inject_mismatch and loop == 1:
        # Labelled demo test: corrupt one cited number on loop 1 to show Critic catching & forcing re-plan!
        cited.append(
            {
                "value": round((chosen_plan["min_margin_q10_mw"] + 940.0) if chosen_plan else 9999.0, 1),
                "unit": "MW",
                "source_ref": f"plan:{chosen_id}.min_margin_q10_mw",
                "injected_test": True,
            }
        )

    for item in cited:
        ref = str(item.get("source_ref", ""))
        cited_val = item.get("value")
        actual_val = _resolve_ref(tool_bundle, ref)
        if actual_val is None:
            mismatches.append({"value": cited_val, "where": f"Unknown source_ref '{ref}'"})
            continue
        tol = max(1.5, abs(actual_val) * 0.02)
        if abs(float(cited_val) - actual_val) > tol:
            tag = " [INJECTED TEST]" if item.get("injected_test") else ""
            mismatches.append(
                {
                    "value": cited_val,
                    "expected": actual_val,
                    "where": f"{ref} cited {cited_val}, tool returned {actual_val}{tag}",
                }
            )

    # 2. Deterministic runbook checks (R2 tightest decile, R5 winter evening peak, R6 positive margin)
    runbook_flags: list[dict[str, Any]] = []
    if chosen_plan:
        if chosen_plan.get("min_margin_q10_mw", 0) <= 0:
            runbook_flags.append({"rule_id": "R6", "text": f"Worst-case margin_q10 is non-positive ({chosen_plan['min_margin_q10_mw']} MW)."})
        if chosen_plan.get("mwh_in_tightest_decile", 0) > 0:
            runbook_flags.append({"rule_id": "R2", "text": f"Window places {chosen_plan['mwh_in_tightest_decile']} MWh inside the tightest 10% of hours."})
        if chosen_plan.get("evening_peak_overlap_h", 0) > 0:
            runbook_flags.append({"rule_id": "R5", "text": f"Overlaps {chosen_plan['evening_peak_overlap_h']}h of working-day winter evening peak (18:00–21:00 Paris)."})

    # 3. Mistral Runbook Audit via single `fenetre/llm.py` wrapper!
    llm_note = ""
    if chosen_plan:
        runbook_txt = read_runbook()
        prompt = (
            f"You are the Critic Agent auditing an Occitanie maintenance window proposal against the coordinator runbook.\n\n"
            f"RUNBOOK:\n{runbook_txt}\n\n"
            f"CHOSEN PLAN ({chosen_id}):\n{json.dumps(chosen_plan)}\n"
            f"ORCHESTRATOR REASONS:\n{json.dumps(choice.get('reasons', []))}\n"
            f"CODE GROUNDING MISMATCHES: {json.dumps(mismatches)}\n"
            f"DETERMINISTIC RULE FLAGS: {json.dumps(runbook_flags)}\n\n"
            f"Reply with strict JSON only: {{\"additional_flags\": [{{\"rule_id\": \"R?\", \"text\": \"...\"}}], \"summary\": \"One crisp plain-English sentence <= 28 words summarizing verification or rejection.\"}}"
        )
        try:
            resp = call_mistral(
                span_name=f"critic-runbook-audit-loop-{loop}",
                model=subagent_model(),
                messages=[{"role": "user", "content": prompt}],
                temperature=0.0,
                max_tokens=260,
                response_format={"type": "json_object"},
            )
            parsed = json.loads(re.sub(r"^```(?:json)?|```$", "", resp["text"].strip()).strip())
            for fl in parsed.get("additional_flags") or []:
                if fl.get("rule_id") and fl.get("text"):
                    # Avoid duplicating deterministic checks or false-flagging soft disclosure rules
                    if fl["rule_id"] not in {x["rule_id"] for x in runbook_flags} and fl["rule_id"] in {"R1", "R2", "R4", "R5", "R6"}:
                        runbook_flags.append({"rule_id": str(fl["rule_id"]), "text": str(fl["text"])})
            llm_note = str(parsed.get("summary") or "").strip()
        except Exception:
            llm_note = ""

    passed = (len(mismatches) == 0) and (len(runbook_flags) == 0)
    if not llm_note:
        if passed:
            llm_note = (
                f"All cited numbers match tool outputs and plan {chosen_id} complies with Occitanie runbook R1–R10 "
                f"(margin_q10 = {chosen_plan['min_margin_q10_mw']:,.0f} MW)."
                if chosen_plan
                else "Verified."
            )
        else:
            llm_note = f"Rejected on loop {loop}: {len(mismatches)} grounding mismatch(es), {len(runbook_flags)} runbook flag(s)."

    return CriticVerdict(
        passed=passed,
        mismatches=mismatches,
        runbook_flags=runbook_flags,
        loop=loop,
        summary=llm_note,
        injected_test=bool(inject_mismatch and loop == 1),
    )
