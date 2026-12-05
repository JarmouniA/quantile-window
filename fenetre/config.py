"""Centralized configuration for Fenêtre on Occitanie (single source of env vars, zero secret logging)."""

from __future__ import annotations

import os
from pathlib import Path

from dotenv import load_dotenv

PROJECT_ROOT = Path(__file__).resolve().parent.parent
WORKSPACE_ROOT = PROJECT_ROOT.parent

# Load workspace root .env (or local .env if present)
for candidate in (PROJECT_ROOT / ".env", WORKSPACE_ROOT / ".env"):
    if candidate.exists():
        load_dotenv(candidate, override=True)
        break

if not os.getenv("LANGFUSE_BASE_URL") and os.getenv("LANGFUSE_HOST"):
    os.environ["LANGFUSE_BASE_URL"] = os.environ["LANGFUSE_HOST"]

DATABASE = os.getenv("FENETRE_DB", "fenetre_occitanie")
REGION_DEFAULT = "Occitanie"
REGION_CODE = "FR-76"

# Supply assumption:
# 7,705 MW (highest hourly residual load Sep 2025 – Aug 2026) + 800 MW dispatchable/import buffer
SUPPLY_ASSUMED_MW = 8505.0
SUPPLY_PEAK_REF_MW = 7705.0
SUPPLY_BUFFER_MW = 800.0

TIMESTRAL_MODEL_ID = "mistralai/Timestral-209M"
TIMESTRAL_MODEL_SIZE = "209M"
DEFAULT_CONTEXT_H = 2160  # 90 days (fast CPU inference ~1.2s; expandable up to 17,520h)

# 6 representative weather points across Occitanie (wind 100m, temp, cloud cover, radiation)
OCCITANIE_WEATHER_POINTS = [
    ("Toulouse", 43.6047, 1.4442),
    ("Montpellier", 43.6108, 3.8767),
    ("Perpignan", 42.6887, 2.8948),
    ("Carcassonne", 43.2130, 2.3491),
    ("Rodez", 44.3506, 2.5750),
    ("Tarbes", 43.2329, 0.0781),
]

DATA_RAW_DIR = PROJECT_ROOT / "data" / "raw"
EXPERIMENTS_DIR = PROJECT_ROOT / "experiments"
JOBS_DIR = PROJECT_ROOT / "jobs"
SANDBOX_OUT_DIR = PROJECT_ROOT / "sandbox_actions"


def clickhouse_settings() -> dict:
    port = int(os.getenv("CLICKHOUSE_PORT", "8443"))
    return {
        "host": os.getenv("CLICKHOUSE_HOST", "localhost"),
        "port": port,
        "username": os.getenv("CLICKHOUSE_USER", "default"),
        "password": os.getenv("CLICKHOUSE_PASSWORD", ""),
        "secure": port == 8443,
    }


def llm_provider() -> str:
    return os.getenv("LLM_PROVIDER", "mistral").strip().lower()


def mistral_api_key() -> str:
    return os.getenv("MISTRAL_API_KEY", "").strip()


def orchestrator_model() -> str:
    if llm_provider() == "mistral":
        return os.getenv("MISTRAL_MODEL", "mistral-large-latest").strip()
    return os.getenv("OLLAMA_MODEL", "ministral-3:3b").strip()


def subagent_model() -> str:
    if llm_provider() == "mistral":
        return os.getenv("MISTRAL_SUBAGENT_MODEL", "mistral-small-latest").strip()
    return os.getenv("OLLAMA_MODEL", "ministral-3:3b").strip()


def langfuse_configured() -> bool:
    return bool(os.getenv("LANGFUSE_PUBLIC_KEY") and os.getenv("LANGFUSE_SECRET_KEY"))
