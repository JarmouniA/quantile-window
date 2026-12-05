#!/usr/bin/env bash
# Fenêtre on Occitanie: every step to run it from this container, in one place.
#
#   ./run.sh setup                 create .venv (CPU torch, timestral, deps) and check the model weights
#   ./run.sh check                 preflight: .env, Mistral key, ClickHouse, Langfuse, weights (no LLM call)
#   ./run.sh test                  unit + integration tests (no network) and the single-Mistral-entry rule
#   ./run.sh run   [ORIGIN=...]    one traced agent run over the job book's week (default 2026-11-23)
#   ./run.sh run-catch             same, with an injected mismatch: the critic rejects, the agent re-plans
#   ./run.sh serve [PORT=8001]     web UI on 0.0.0.0 (VS Code "Ports" tab, or http://<container-ip>:PORT)
#   ./run.sh proposals             list proposals (latest state of each)
#   ./run.sh approve <id> "<your name>" [reason]    the human gate: approve one proposal (dry-run actions)
#   ./run.sh reject  <id> "<your name>" "<reason>"
#   ./run.sh backtest              held-out backtest from 15 Oct 2026 (Timestral vs baselines)
#
# Secrets: ClickHouse + Langfuse + model in .env (git-ignored). The Mistral key is read from $MISTRAL_KEY_FILE
# (default ~/mistral-api-key) into this process only; it is never printed or written to the repo.
# Not here on purpose: `make load` (data is loaded) and `make jobs` (it TRUNCATEs the shared jobs table).
set -euo pipefail

cd "$(dirname "$0")"
VENV="${VENV:-.venv}"
MISTRAL_KEY_FILE="${MISTRAL_KEY_FILE:-$HOME/mistral-api-key}"
WEIGHTS="$HOME/.cache/huggingface/hub/models--mistralai--Timestral-209M"

say() { printf '\033[1m%s\033[0m\n' "$*"; }
die() { printf 'error: %s\n' "$*" >&2; exit 1; }

weights_cached() { compgen -G "$WEIGHTS/snapshots/*/model.safetensors" >/dev/null; }

env_up() {
  [ -x "$VENV/bin/python" ] || die "no virtualenv: run ./run.sh setup"
  # shellcheck disable=SC1091
  source "$VENV/bin/activate"
  [ -f .env ] || die "no .env: cp .env.example .env and fill in ClickHouse, Langfuse (and the model)"
  if [ -z "${MISTRAL_API_KEY:-}" ]; then
    [ -r "$MISTRAL_KEY_FILE" ] || die "no Mistral key: set MISTRAL_API_KEY or put it in $MISTRAL_KEY_FILE"
    MISTRAL_API_KEY="$(tr -d '[:space:]' < "$MISTRAL_KEY_FILE")"
    export MISTRAL_API_KEY
  fi
  if weights_cached; then export HF_HUB_OFFLINE=1; fi  # no Hub call at model load
}

cmd_setup() {
  if [ ! -x "$VENV/bin/python" ]; then
    say "creating $VENV"
    python3 -m venv "$VENV"
  fi
  "$VENV/bin/pip" install -q --upgrade pip
  say "installing CPU torch (the default PyPI torch pulls GBs of CUDA)"
  "$VENV/bin/pip" install -q torch --index-url https://download.pytorch.org/whl/cpu
  say "installing requirements (incl. timestral from GitHub)"
  "$VENV/bin/pip" install -q -r requirements.txt
  if ! weights_cached; then
    say "downloading Timestral-209M weights (~800 MB, once)"
    HF_HUB_DISABLE_XET=1 "$VENV/bin/python" -c "from huggingface_hub import snapshot_download as d; d('mistralai/Timestral-209M')"
  fi
  [ -f .env ] || say "next: cp .env.example .env and fill it in"
  say "setup done"
}

cmd_check() {
  env_up
  python - <<'EOF'
import os, sys, urllib.request
sys.path.insert(0, ".")
ok = True
def line(name, good, detail=""):
    global ok
    ok &= good
    print(f"  {'OK  ' if good else 'FAIL'} {name:<12} {detail}")

from fenetre.config import get_settings, clickhouse_settings, DATABASE
s = get_settings()
line("model", True, f"orchestrator {s.model_orchestrator}, critic {s.model_critic}")
try:
    req = urllib.request.Request("https://api.mistral.ai/v1/models",
                                 headers={"Authorization": f"Bearer {os.environ['MISTRAL_API_KEY']}"})
    urllib.request.urlopen(req, timeout=10)
    line("mistral", True, "key accepted")
except Exception as e:
    line("mistral", False, f"{type(e).__name__}: {e}")
try:
    from fenetre import db
    c = db.get_client()
    end = c.command(f"SELECT max(ts_utc) FROM {DATABASE}.residual_hourly")
    jobs = c.command(f"SELECT count() FROM {DATABASE}.jobs")
    c.close()
    cs = clickhouse_settings()
    line("clickhouse", True, f"{cs['host']}:{cs['port']} tls={cs['secure']}, data to {end} UTC, {jobs} jobs")
except Exception as e:
    line("clickhouse", False, f"{type(e).__name__}: {str(e)[:160]} (outbound 8443 blocked? use CLICKHOUSE_PORT=443)")
if s.langfuse_enabled:
    try:
        urllib.request.urlopen(f"{s.langfuse_host}/api/public/health", timeout=10)
        line("langfuse", True, s.langfuse_host)
    except Exception as e:
        line("langfuse", False, f"{type(e).__name__}: {e}")
else:
    line("langfuse", False, "LANGFUSE_PUBLIC_KEY/SECRET_KEY not in .env: runs will not be traced")
try:
    import timestral  # noqa: F401
    line("timestral", True, "package installed")
except ImportError:
    line("timestral", False, "not installed: ./run.sh setup")
sys.exit(0 if ok else 1)
EOF
  if weights_cached; then echo "  OK   weights      Timestral-209M cached"; else echo "  FAIL weights      not cached: ./run.sh setup"; exit 1; fi
}

cmd_test() {
  env_up
  make -s test
  make -s check-llm-rule
}

case "${1:-help}" in
  setup)      cmd_setup ;;
  check)      cmd_check ;;
  test)       cmd_test ;;
  run)        shift; env_up; make -s run USE_STUBS=0 "$@" ;;
  run-catch)  shift; env_up; make -s run-catch USE_STUBS=0 "$@" ;;
  serve)      shift; env_up; say "web UI on port ${PORT:-8001}: VS Code Ports tab, or http://$(hostname -I | awk '{print $1}'):${PORT:-8001}"
              make -s serve HOST=0.0.0.0 "$@" ;;
  proposals)  env_up; python -m fenetre.approval.approve --list ;;
  approve|reject)
              decision="$1"; id="${2:-}"; name="${3:-}"; reason="${4:-}"
              [ -n "$id" ] && [ -n "$name" ] || die "usage: ./run.sh $decision <proposal_id> \"<your name>\" [reason]"
              [ "$decision" = approve ] || [ -n "$reason" ] || die "a rejection needs a reason"
              env_up
              python -m fenetre.approval.approve --proposal-id "$id" --approver "$name" --decision "$decision" \
                --reason "${reason:-approved by $name}" ;;
  backtest)   env_up; make -s backtest ;;
  help|-h|--help) sed -n '2,19p' "$0" | sed 's/^# \{0,1\}//' ;;
  *)          die "unknown command '$1' (./run.sh help)" ;;
esac
