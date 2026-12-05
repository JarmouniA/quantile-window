"""CLI Entry Point for one traced Fenêtre on Occitanie run.

Example:
    python -m fenetre.agents.run \
      --asset "Toulouse CCGT Unit 1" --mw 100 --duration 4 --horizon 168
"""

from __future__ import annotations

import argparse
import json

from .orchestrator import run_planning_pipeline


def main() -> None:
    parser = argparse.ArgumentParser(description="Run Fenêtre Occitanie 5-agent maintenance planner")
    parser.add_argument("--asset", default="Toulouse CCGT Unit 1")
    parser.add_argument("--mw", type=float, default=100.0)
    parser.add_argument("--duration", type=int, default=4)
    parser.add_argument("--horizon", type=int, default=168)
    parser.add_argument("--job-id", default="J01")
    parser.add_argument("--origin", default="")
    parser.add_argument("--inject-mismatch", action="store_true", help="Inject labelled grounding test mismatch on loop 1")
    args = parser.parse_args()

    res = run_planning_pipeline(
        asset=args.asset,
        mw=args.mw,
        duration_h=args.duration,
        horizon_h=args.horizon,
        job_id=args.job_id,
        origin=args.origin,
        inject_mismatch=args.inject_mismatch,
    )
    print(
        json.dumps(
            {
                "run_id": res["run_id"],
                "proposal_id": res["proposal_id"],
                "recommended_window": f"{res['recommended_plan']['window_start']} -> {res['recommended_plan']['window_end']}",
                "peak_q50_gw": res["recommended_plan"]["peak_q50_gw"],
                "peak_q90_gw": res["recommended_plan"]["peak_q90_gw"],
                "min_margin_q10_mw": res["recommended_plan"]["min_margin_q10_mw"],
                "headroom_gain_vs_midday_mw": res["optimizer"]["headroom_gain_vs_midday_mw"],
                "critic_loops": len(res["critic_history"]),
                "critic_passed": res["critic"]["passed"],
                "cost_usd": res["cost_usd"],
                "total_tokens": res["total_tokens"],
                "trace_url": res["trace_url"],
            },
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
