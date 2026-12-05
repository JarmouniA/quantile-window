# Fenêtre on Occitanie
PY ?= python3
UVICORN ?= uvicorn
ROOT := $(CURDIR)

.PHONY: load jobs run run-catch approve-list backtest serve check-llm-rule

load:
	PYTHONPATH=$(ROOT) $(PY) -m fenetre.data.load_eco2mix

jobs:
	PYTHONPATH=$(ROOT) $(PY) -m fenetre.data.load_jobs

run:
	PYTHONPATH=$(ROOT) $(PY) -m fenetre.agents.run --asset "Toulouse CCGT Unit 1" --mw 100 --duration 4 --horizon 168

run-catch:
	PYTHONPATH=$(ROOT) $(PY) -m fenetre.agents.run --asset "Toulouse CCGT Unit 1" --mw 100 --duration 4 --horizon 168 --inject-mismatch

approve-list:
	PYTHONPATH=$(ROOT) $(PY) -m fenetre.approval.approve --list

backtest:
	PYTHONPATH=$(ROOT) $(PY) -m fenetre.backtest.backtest_runner

serve:
	PYTHONPATH=$(ROOT) $(UVICORN) web.server:app --host 127.0.0.1 --port 8001

check-llm-rule:
	@! grep -rn --include="*.py" "Mistral(" $(ROOT)/fenetre | grep -v "llm.py" && echo "OK: all Mistral calls go through fenetre/llm.py"
