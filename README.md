# Fenêtre on Occitanie — Smart Maintenance Window Scheduler

Predictive maintenance scheduling for **Occitanie (`FR-76`)**, built at the **Mistral × ClickHouse "Ahead of Time"** hackathon.

## What It Does
1. **7-Day Probabilistic Forecasting (`Timestral-209M`):** Pulls live Occitanie hourly `éCO2mix` history from **ClickHouse Cloud** (`25,668` continuous UTC hours from `2024-01-01` through `2026-12-05`, combining ODRÉ consolidated + real-time feeds) and forecasts `q10 / q50 / q90` ranges across **Net Load (`consumption − wind − solar`)**, **Consumption**, **Wind**, and **Solar**.
2. **Deterministic Headroom Optimizer:** Places short maintenance jobs (`≤ 24h`) to maximize worst-case headroom:
   $$\text{margin}_{q10}(t) = \text{supply\_assumed} - \text{jobs\_mw}(t) - \text{residual}_{q90}(t)$$
   and compares the top 3 feasible windows directly against Occitanie's habitual midday solar slot.
3. **5-Perspective Mistral Large 4 + Critic Pipeline:**
   - **Every Mistral SDK call routes exclusively through [`fenetre/llm.py`](fenetre/llm.py)** into **Langfuse Cloud** (tokens, latency, USD cost) and `experiments/llm_calls.jsonl`.
   - **Code Grounding + Runbook Critic (`R1–R10`):** Deterministically checks every number cited by Mistral Large 4 against tool outputs and triggers a re-plan loop (up to 2 loops) if any mismatch is found — testable live via `--inject-mismatch` or the UI's **Test Critic Catch** toggle.
4. **Named Human Gate + Sandbox Dry-Run Actions:** No real grid asset is ever operated. Approving a proposal logs an append-only row in ClickHouse Cloud (`fenetre_occitanie.proposals`), emits a downloadable `[SANDBOX]` `.ics` calendar file and mock work order JSON (`dry_run=1` in `actions`), and attaches an `expert_approval` score directly to the Langfuse trace.
5. **Strictly Post–Oct 15 Held-Out Backtest:** Evaluates strictly unseen Occitanie origins after Timestral's release date across 6 policies (`Timestral q90`, `Timestral q50`, `Calendar 8w`, `Calendar 52w`, `Seasonal-Naive`, `Oracle`) using **Pinball loss**, **q10–q90 Coverage %**, **MAE (MW)**, **Decision Regret (MW)**, and **Top-3 Worst Misses** (no MAPE, because Occitanie residual load crosses zero down to `−592.5 MW`).

## Quick Start

### 1. Launch the Web UI (Port `8001` — no clash with ERCOT on `8000`)
```bash
# from the repo root, with the virtualenv active
uvicorn web.server:app --host 127.0.0.1 --port 8001
```
Open: **http://127.0.0.1:8001**

### 2. CLI Commands (via `Makefile`)
```bash
# from the repo root
make load            # Refresh real ODRÉ Occitanie consolidated + real-time data into ClickHouse Cloud
make jobs            # Load 20 Occitanie synthetic maintenance jobs
make run             # Run traced 5-agent Mistral Large 4 + Timestral + Critic pipeline
make run-catch       # Inject a mismatch on loop 1: the critic catches it and the agent re-plans
make approve-list    # List append-only ClickHouse proposals
make backtest        # Run strictly post-Oct-15 held-out backtest & 6-policy decision replay
make check-llm-rule  # Enforce single Mistral SDK entry point (fenetre/llm.py only)
```
