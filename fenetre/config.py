"""All configuration, read from environment variables in this one module.

A `.env` file at the repo root is loaded if present; real environment variables win.
Secrets are never printed: `repr(settings)` and `settings.public()` mask them.
"""
from __future__ import annotations

import os
from dataclasses import dataclass, fields
from pathlib import Path
from typing import Dict, Optional

REPO_ROOT = Path(__file__).resolve().parent.parent
SECRET_FIELDS = {"mistral_api_key", "clickhouse_password", "langfuse_secret_key"}


def _load_dotenv(path: Path) -> None:
    """Minimal KEY=VALUE parser; does not override variables already set."""
    if not path.is_file():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, val = line.partition("=")
        key = key.strip().removeprefix("export ").strip()
        val = val.strip().strip('"').strip("'")
        os.environ.setdefault(key, val)


def _int(name: str, default: int) -> int:
    raw = os.environ.get(name)
    return default if raw in (None, "") else int(raw)


def _float(name: str, default: float) -> float:
    raw = os.environ.get(name)
    return default if raw in (None, "") else float(raw)


def _str(name: str, default: Optional[str] = None) -> Optional[str]:
    raw = os.environ.get(name)
    return default if raw in (None, "") else raw


@dataclass(frozen=True)
class Settings:
    # Mistral
    mistral_api_key: Optional[str]
    model_orchestrator: str
    model_critic: str
    model_explainer: str
    orchestrator_agent_id: Optional[str]
    critic_agent_id: Optional[str]
    # LLM call policy (llm.py)
    llm_timeout_s: float
    llm_max_retries: int
    llm_backoff_base_s: float
    llm_backoff_max_s: float
    experiments_dir: str
    # Agent guards (orchestrator.py)
    agent_max_steps: int
    agent_max_replans: int
    # ClickHouse
    clickhouse_host: Optional[str]
    clickhouse_port: int
    clickhouse_user: str
    clickhouse_password: Optional[str]
    clickhouse_database: str
    # Langfuse
    langfuse_public_key: Optional[str]
    langfuse_secret_key: Optional[str]
    langfuse_host: str
    # Execution
    dry_run: bool
    use_stubs: bool  # tools.py: True = labelled stubs ("stub": true); False = the real functions
    proposals_stub_path: str  # where save_proposal appends while ClickHouse `proposals` isn't wired
    jobs_dir: str  # job_book.csv and runbook.md; read_jobs/read_runbook use stubs if a file is missing

    def public(self) -> Dict[str, object]:
        """Settings safe to log: secrets replaced by set/unset."""
        out = {}
        for f in fields(self):
            v = getattr(self, f.name)
            out[f.name] = ("<set>" if v else "<unset>") if f.name in SECRET_FIELDS else v
        return out

    def __repr__(self) -> str:
        return f"Settings({self.public()})"

    @property
    def langfuse_enabled(self) -> bool:
        return bool(self.langfuse_public_key and self.langfuse_secret_key)


_cached: Optional[Settings] = None


def get_settings(reload: bool = False) -> Settings:
    global _cached
    if _cached is not None and not reload:
        return _cached
    _load_dotenv(REPO_ROOT / ".env")
    large = _str("MISTRAL_MODEL_ORCHESTRATOR", _str("MISTRAL_MODEL", "mistral-large-latest"))
    _cached = Settings(
        mistral_api_key=_str("MISTRAL_API_KEY"),
        model_orchestrator=large,
        model_critic=_str("MISTRAL_MODEL_CRITIC", large),
        model_explainer=_str("MISTRAL_MODEL_EXPLAINER", _str("MISTRAL_SUBAGENT_MODEL", large)),
        orchestrator_agent_id=_str("MISTRAL_ORCHESTRATOR_AGENT_ID"),
        critic_agent_id=_str("MISTRAL_CRITIC_AGENT_ID"),
        llm_timeout_s=_float("LLM_TIMEOUT_S", 60.0),
        llm_max_retries=_int("LLM_MAX_RETRIES", 3),
        llm_backoff_base_s=_float("LLM_BACKOFF_BASE_S", 1.0),
        llm_backoff_max_s=_float("LLM_BACKOFF_MAX_S", 20.0),
        experiments_dir=_str("EXPERIMENTS_DIR", str(REPO_ROOT / "experiments")),
        agent_max_steps=_int("AGENT_MAX_STEPS", 8),
        agent_max_replans=_int("AGENT_MAX_REPLANS", 2),
        clickhouse_host=_str("CLICKHOUSE_HOST"),
        clickhouse_port=_int("CLICKHOUSE_PORT", 8443),
        clickhouse_user=_str("CLICKHOUSE_USER", "default"),
        clickhouse_password=_str("CLICKHOUSE_PASSWORD"),
        clickhouse_database=_str("CLICKHOUSE_DATABASE", "default"),
        langfuse_public_key=_str("LANGFUSE_PUBLIC_KEY"),
        langfuse_secret_key=_str("LANGFUSE_SECRET_KEY"),
        langfuse_host=_str("LANGFUSE_HOST", "https://cloud.langfuse.com"),
        dry_run=_str("DRY_RUN", "1") not in ("0", "false", "False"),
        use_stubs=_str("USE_STUBS", "1") not in ("0", "false", "False"),
        proposals_stub_path=_str("PROPOSALS_STUB_PATH", str(REPO_ROOT / "experiments" / "proposals_stub.jsonl")),
        jobs_dir=_str("JOBS_DIR", str(REPO_ROOT / "jobs")),
    )
    return _cached


# ---------------------------------------------------------------- Occitanie pipeline settings
# The data, forecast, optimizer, approval, backtest and web modules read these module-level names. They live here so
# there is still ONE config module; values come from the same .env (loaded now, without overriding the environment).
_load_dotenv(REPO_ROOT / ".env")
if not os.getenv("LANGFUSE_BASE_URL") and os.getenv("LANGFUSE_HOST"):
    os.environ["LANGFUSE_BASE_URL"] = os.environ["LANGFUSE_HOST"]  # langfuse.get_client() reads LANGFUSE_BASE_URL

PROJECT_ROOT = REPO_ROOT
DATABASE = _str("FENETRE_DB", "fenetre_occitanie")  # ClickHouse database holding every Fenêtre table
REGION_DEFAULT = "Occitanie"
REGION_CODE = "FR-76"

# ASSUMPTION: 7,705 MW = highest hourly residual load Sep 2025 - Aug 2026, plus a fixed buffer.
# Constant, so it cancels when windows are ranked; labelled as an assumption wherever it is shown.
SUPPLY_PEAK_REF_MW = 7705.0
SUPPLY_BUFFER_MW = 800.0
SUPPLY_ASSUMED_MW = SUPPLY_PEAK_REF_MW + SUPPLY_BUFFER_MW

TIMESTRAL_MODEL_ID = "mistralai/Timestral-209M"
TIMESTRAL_MODEL_SIZE = "209M"
DEFAULT_CONTEXT_H = 2160  # 90 days: ~1.2 s CPU inference measured by DS; ForecastRequest.context_h overrides it

OCCITANIE_WEATHER_POINTS = [  # (name, lat, lon): live display only, never a model input
    ("Toulouse", 43.6047, 1.4442),
    ("Montpellier", 43.6108, 3.8767),
    ("Perpignan", 42.6887, 2.8948),
    ("Carcassonne", 43.2130, 2.3491),
    ("Rodez", 44.3506, 2.5750),
    ("Tarbes", 43.2329, 0.0781),
]

DATA_RAW_DIR = REPO_ROOT / "data" / "raw"
EXPERIMENTS_DIR = REPO_ROOT / "experiments"
JOBS_DIR = REPO_ROOT / "jobs"
SANDBOX_OUT_DIR = REPO_ROOT / "sandbox_actions"


def clickhouse_settings() -> Dict[str, object]:
    s = get_settings()
    secure = _str("CLICKHOUSE_SECURE")  # explicit true/false wins; else TLS on the HTTPS ports (8443 Cloud, 443)
    return {"host": s.clickhouse_host or "localhost", "port": s.clickhouse_port, "username": s.clickhouse_user,
            "password": s.clickhouse_password or "",
            "secure": secure.lower() not in ("0", "false", "no") if secure else s.clickhouse_port in (443, 8443)}


def orchestrator_model() -> str:
    return get_settings().model_orchestrator


def subagent_model() -> str:
    """The smaller model (explanations, UI chat)."""
    return get_settings().model_explainer


def critic_model() -> str:
    return get_settings().model_critic


def langfuse_configured() -> bool:
    return get_settings().langfuse_enabled
