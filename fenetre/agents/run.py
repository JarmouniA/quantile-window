"""One CLI run = one Langfuse trace + one orchestrator run + one `proposed` proposal per job of the accepted plan.

    python -m fenetre.agents.run --region bretagne --origin 2026-11-20T00:00+01:00 --supply-mw 3500

Nothing touches the real world here: the proposal waits for a named human's approval (fenetre.approval.approve).
Exit codes: 0 proposed, 2 needs a human (critic rejected too often), 1 stopped (a guard fired or an error).
"""
from __future__ import annotations

import argparse
import json
import secrets
import sys
from datetime import datetime, timezone
from typing import List, Optional

from fenetre import llm
from fenetre.agents import orchestrator
from fenetre.config import get_settings

EXIT = {orchestrator.PROPOSED: 0, orchestrator.STOPPED: 1, orchestrator.NEEDS_HUMAN: 2}


def new_run_id() -> str:
    return f"run-{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')}-{secrets.token_hex(2)}"


def parse_args(argv: Optional[List[str]] = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(prog="python -m fenetre.agents.run", description=__doc__.splitlines()[0])
    p.add_argument("--region", required=True)
    p.add_argument("--origin", required=True, help="forecast origin, ISO-8601 with offset")
    p.add_argument("--horizon-h", type=int, default=168)
    p.add_argument("--supply-mw", type=float, required=True,
                   help="assumed available supply in MW (an operator ASSUMPTION, labelled as such in the trace)")
    p.add_argument("--job-id", help="plan for this new job (default: all jobs in the window)")
    p.add_argument("--inject-mismatch", action="store_true",
                   help='TEST FLAG: alter one cited number on the first choice so the critic rejects it ("injected test")')
    p.add_argument("--run-id", help="default: a fresh run-<utc>-<hex>")
    return p.parse_args(argv)


def main(argv: Optional[List[str]] = None) -> int:
    a = parse_args(argv)
    s = get_settings()
    from fenetre.agents import tools

    run_id = a.run_id or new_run_id()
    trigger = {"region": a.region, "origin": a.origin, "horizon_h": a.horizon_h, "supply_assumed_mw": a.supply_mw}
    if a.job_id:
        trigger["job_id"] = a.job_id
    meta = {"use_stubs": s.use_stubs, "dry_run": s.dry_run, "inject_mismatch": a.inject_mismatch,
            "model": s.model_orchestrator, "supply_assumed_mw_is": "operator assumption"}
    if a.inject_mismatch:
        meta["label"] = "injected test"
    banner = []
    if s.use_stubs:
        banner.append("STUB DATA (USE_STUBS=1): tool outputs are labelled stubs, not real forecasts or plans")
    if a.inject_mismatch:
        banner.append("INJECTED TEST: one cited number is altered on purpose before the first critic check")
    for b in banner:
        print(f"*** {b} ***")

    with llm.run_trace("fenetre-run", run_id=run_id, experiment="run", input=trigger, metadata=meta) as t:
        tb = tools.ToolBox(run_id)
        try:
            res = orchestrator.run(trigger, run_id=run_id, toolbox=tb, tool_defs=tools.TOOL_DEFS,
                                   inject=a.inject_mismatch, settings=s)
        except llm.LLMError as e:  # fail visibly: the trace and JSONL already hold the failed call
            print(f"run {run_id}: STOPPED by an LLM error: {e}", file=sys.stderr)
            print(f"trace: {t.trace_url or 'none (Langfuse disabled)'}")
            return 1
        llm.score("run_status", res.status, data_type="CATEGORICAL")
        trace_url = t.trace_url

    print(f"run:    {run_id}")
    print(f"status: {res.status} ({res.reason})")
    print(f"steps:  {res.steps}, re-plans: {res.loops}, stub data: {res.stub}, injected test: {res.injected_test}")
    for v in res.verdicts:
        tag = " [injected test]" if v.get("injected_test") else ""
        print(f"critic loop {v['loop']}: {'PASS' if v['pass'] else 'REJECT'}{tag} "
              f"mismatches={len(v['mismatches'])} runbook_flags={len(v['runbook_flags'])}")
    if res.proposals:
        print(f"{len(res.proposals)} proposal(s), one per job of plan {res.proposals[0]['plan_id']} "
              "(each awaits a named human's approval; dry run):")
        print(res.proposals[0]["reasoning"].rsplit("\nThis job:", 1)[0])
        for p in res.proposals:
            print(f"  - {p['proposal_id']}: {p['reasoning'].rsplit('This job: ', 1)[-1]}")
        print(json.dumps({"proposal_ids": [p["proposal_id"] for p in res.proposals], "stub": res.stub}, ensure_ascii=False))
    elif res.status == orchestrator.NEEDS_HUMAN:
        print("NO PROPOSAL: the critic rejected every choice. A human must decide (see the trace).")
    print(f"trace:  {trace_url or 'none (Langfuse disabled: LANGFUSE_* keys unset)'}")
    return EXIT[res.status]


if __name__ == "__main__":
    sys.exit(main())
