# Fenêtre on Occitanie. Run from the repo root with the venv active.
PY ?= python3
UVICORN ?= uvicorn
# web UI bind address: 0.0.0.0 to reach it from outside a container (docker host, port forwarding)
HOST ?= 127.0.0.1
PORT ?= 8001
ROOT := $(CURDIR)
# Agent runs (make run / run-catch): a held-out origin with jobs in its week, and the supply ASSUMPTION (7,705 + 800 MW)
ORIGIN ?= 2026-11-23T00:00:00+01:00
SUPPLY_MW ?= 8505
# 0 = real tools (Timestral, optimizer, ClickHouse proposals); 1 = labelled stubs, no ClickHouse or model needed
USE_STUBS ?= 0

.PHONY: load jobs run run-catch approve-list backtest serve test check-llm-rule

load:
	PYTHONPATH=$(ROOT) $(PY) -m fenetre.data.load_eco2mix

jobs:
	PYTHONPATH=$(ROOT) $(PY) -m fenetre.data.load_jobs

run:            ## one traced orchestrator-agent run over the job book's week at ORIGIN
	USE_STUBS=$(USE_STUBS) PYTHONPATH=$(ROOT) $(PY) -m fenetre.agents.run --region Occitanie --origin $(ORIGIN) --supply-mw $(SUPPLY_MW)

run-catch:      ## same, with one cited number altered on loop 1 ("injected test"): the critic rejects, the agent re-plans
	USE_STUBS=$(USE_STUBS) PYTHONPATH=$(ROOT) $(PY) -m fenetre.agents.run --region Occitanie --origin $(ORIGIN) --supply-mw $(SUPPLY_MW) --inject-mismatch

approve-list:
	PYTHONPATH=$(ROOT) $(PY) -m fenetre.approval.approve --list

backtest:
	PYTHONPATH=$(ROOT) $(PY) -m fenetre.backtest.backtest_runner

serve:
	USE_STUBS=0 PYTHONPATH=$(ROOT) $(UVICORN) web.server:app --host $(HOST) --port $(PORT)

test:           ## no network: Mistral, ClickHouse and Timestral are faked
	PYTHONPATH=$(ROOT) $(PY) -m unittest discover -s tests

check-llm-rule:
	@! grep -rn --include="*.py" "Mistral(" $(ROOT)/fenetre $(ROOT)/web | grep -v "fenetre/llm.py" && echo "OK: all Mistral calls go through fenetre/llm.py"
