# Fenêtre on Occitanie — Smart Maintenance Window Scheduler

Predictive maintenance scheduling for **Occitanie (`FR-76`)**, built at the **Mistral × ClickHouse "Ahead of Time"** hackathon.

![Forecast and plan: the 7-day residual-load band, the proposed window, and the agent's critic-checked choice](docs/screenshots/plan-and-agent-decision.png)

## What It Does
1. **7-Day Probabilistic Forecasting (`Timestral-209M`):** Pulls live Occitanie hourly `éCO2mix` history from **ClickHouse Cloud** (`25,668` continuous UTC hours from `2024-01-01` through `2026-12-05`, combining ODRÉ consolidated + real-time feeds) and forecasts `q10 / q50 / q90` ranges across **Net Load (`consumption − wind − solar`)**, **Consumption**, **Wind**, and **Solar**.
2. **Deterministic Headroom Optimizer:** Places short maintenance jobs (`≤ 24h`) to maximize worst-case headroom:
   $$\text{margin}_{q10}(t) = \text{supply\_assumed} - \text{jobs\_mw}(t) - \text{residual}_{q90}(t)$$
   and compares the top 3 feasible windows directly against Occitanie's habitual midday solar slot.
3. **A Mistral agent plans, a critic checks:**
   - The **orchestrator is a Mistral agent** (Agents API, temperature 0, strict JSON) with our tools as functions: `forecast`, `read_jobs`, `plan`, `read_runbook`. It calls them, then picks one of the optimizer's top 3 plans and cites every number with its `source_ref` (e.g. `plan:P1.min_margin_q10_mw`). It never builds a window itself.
   - The **critic** checks in code that every cited number matches this run's tool outputs, then applies the runbook ([`jobs/runbook.md`](jobs/runbook.md), rules R1–R8) to facts computed in code. A rejection is logged and the agent re-plans, at most twice; then the run stops and asks a human. `--inject-mismatch` (or the UI's **Test Critic Catch**) alters one cited number on loop 1, labelled "injected test".
   - **Every Mistral call goes through [`fenetre/llm.py`](fenetre/llm.py)**: one Langfuse generation per attempt (tokens, latency, stop reason, errors, estimated cost labelled with its price source) and one JSONL line in `experiments/`.
4. **Named Human Gate + Sandbox Dry-Run Actions:** No real grid asset is ever operated. Approving a proposal logs an append-only row in ClickHouse Cloud (`fenetre_occitanie.proposals`), emits a downloadable `[SANDBOX]` `.ics` calendar file and mock work order JSON (`dry_run=1` in `actions`), and attaches an `expert_approval` score directly to the Langfuse trace.
5. **Strictly Post–Oct 15 Held-Out Backtest:** Evaluates strictly unseen Occitanie origins after Timestral's release date across 6 policies (`Timestral q90`, `Timestral q50`, `Calendar 8w`, `Calendar 52w`, `Seasonal-Naive`, `Oracle`) using **Pinball loss**, **q10–q90 Coverage %**, **MAE (MW)**, **Decision Regret (MW)**, and **Top-3 Worst Misses** (no MAPE, because Occitanie residual load crosses zero down to `−592.5 MW`).

## Screenshots
**Held-out proof.** Timestral against the 8-week calendar rule on origins after 15 Oct 2026: pinball loss, q10–q90
calibration, regret against perfect hindsight, and the worst misses.

![Held-out backtest](docs/screenshots/held-out-backtest.png)

**Under the hood.** The ClickHouse SQL of the run, the Timestral call, the critic's grounding loop (here an injected
mismatch, rejected with the exact numbers, then re-planned) and the per-call token cost traced in Langfuse.

![Under the hood](docs/screenshots/under-the-hood.png)

**The human gate.** Every critic-approved proposal waits for a named person. Approving writes an append-only row,
emits a `[SANDBOX]` calendar file and mock work order (dry run), and scores the decision in Langfuse.

![Human approval gate](docs/screenshots/human-approval-gate.png)

## Quick Start

**Everything is in [`run.sh`](run.sh)** (`./run.sh help`):
```bash
./run.sh setup      # once: .venv with CPU torch + timestral, model weights
./run.sh check      # .env, Mistral key, ClickHouse, Langfuse, weights
./run.sh run        # one traced agent run;  ./run.sh serve  for the web UI
./run.sh approve <proposal_id> "Your Name"
```
The sections below are the same steps by hand.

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
make jobs            # Load the synthetic Occitanie job book (jobs/job_book.csv) into ClickHouse
make run             # One traced agent run over the jobs of the week at ORIGIN (default 2026-11-23T00:00:00+01:00)
make run-catch       # Same with an injected mismatch on loop 1: the critic rejects, the agent re-plans
make approve-list    # List append-only ClickHouse proposals
make backtest        # Run strictly post-Oct-15 held-out backtest & 6-policy decision replay
make test            # Unit and integration tests; Mistral, ClickHouse and Timestral are faked (no network)
make check-llm-rule  # Enforce single Mistral SDK entry point (fenetre/llm.py only)
```
`make run USE_STUBS=1` runs the agent on labelled stub tools (no ClickHouse or model needed, a Mistral key still is).
The web UI always runs on real tools.

### 3. Setup
```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt   # includes timestral from GitHub; CPU torch is enough
cp .env.example .env              # fill in Mistral, ClickHouse and Langfuse keys; .env is never committed
```

## Data
Raw data is not committed. The pipeline reads it from ClickHouse: `make load` downloads the RTE éCO2mix regional
exports from ODRÉ and loads them, recording each file's sha256 in the `snapshots` table. The standalone
`forecast.py` reads a CSV from `data/` instead; fetch the Occitanie consolidated export with:
```bash
mkdir -p data
curl -L -o data/eco2mix-regional-cons-def.csv "https://odre.opendatasoft.com/api/explore/v2.1/catalog/datasets/eco2mix-regional-cons-def/exports/csv?refine=libelle_region%3A%22Occitanie%22&select=libelle_region,nature,date_heure,consommation,thermique,nucleaire,eolien,solaire,hydraulique,pompage,bioenergies,ech_physiques&order_by=date_heure&delimiter=%2C&timezone=UTC"
```
Source: RTE éCO2mix via ODRÉ (Open Data Réseaux Énergies), Licence Ouverte / Etalab 2.0.

## How it fits together
| Part | Where |
|---|---|
| Data load, `residual_hourly`, schema | `fenetre/data/`, `fenetre/sql/schema.sql` |
| Timestral forecast, baselines, backtest | `fenetre/forecast/`, `fenetre/backtest/` |
| Optimizer: top 3 plans + the habit | `fenetre/plan/optimizer.py` |
| Orchestrator agent, tools, critic, contracts, LLM wrapper | `fenetre/agents/`, `fenetre/llm.py`, `fenetre/config.py` |
| Job book and runbook | `jobs/` |
| Approval, dry-run actions | `fenetre/approval/` |
| Web UI | `web/` |

## Rules we follow
1. **A human says yes first.** Every action is a proposal until a named person approves it. Who and when are stored. Execution is a dry run.
2. **The LLM never invents a number.** Code checks every number in a proposal against the run's tool outputs. A mismatch is a logged rejection.
3. **The backtest is on unseen data.** Held-out origins from 15 Oct 2026, Timestral's release date; protocol in [`BACKTEST.md`](BACKTEST.md).
4. **Everything is traced.** Every Mistral call, failed calls and retries included, is a Langfuse generation made through `fenetre/llm.py`. Every agent run is one trace.
5. **No faked results.** Stubs and synthetic data are labelled in the data and on screen. Supply is an assumption, labelled as such.

## Credits
- **Mistral AI:** Timestral-209M and Mistral Large. **ClickHouse:** the database. **Langfuse:** tracing and evaluation.
- **RTE éCO2mix** regional data via ODRÉ (Open Data Réseaux Énergies), Licence Ouverte / Etalab. **Open-Meteo** live weather (CC BY 4.0), display only.
- Built at the Mistral × ClickHouse Ahead of Time hackathon, 5 Dec 2026.
