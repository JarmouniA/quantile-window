"""Strict JSON dataclass contracts for Fenêtre on Occitanie.

Every handoff between agents and tools passes structured JSON with run_id and forecast_id.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any


@dataclass
class ForecastRequest:
    region: str = "Occitanie"
    series: str = "residual_load"  # residual_load | consumption | wind | solar
    origin: str = ""
    horizon_h: int = 168
    context_h: int = 2160
    covariates: str = "calendar"   # calendar | weather

    def validate(self) -> None:
        if self.series not in {"residual_load", "consumption", "wind", "solar"}:
            raise ValueError(f"Invalid series: {self.series}")
        if not (1 <= int(self.horizon_h) <= 168):
            raise ValueError("horizon_h must be between 1 and 168")
        if not (48 <= int(self.context_h) <= 32768):
            raise ValueError("context_h must be between 48 and 32768")

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class ForecastResult:
    forecast_id: str
    run_id: str
    region: str
    series: str
    origin: str
    horizon_h: int
    quantiles: list[float]
    rows_written: int
    model: str
    model_size: str
    context_h: int
    latency_ms: float
    min_q50_mw: float
    max_q50_mw: float
    max_q90_mw: float
    stub: bool = False

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class PlanRequest:
    run_id: str
    forecast_id: str
    asset: str = "Generation Unit"
    mw: float = 100.0
    duration_h: int = 4
    horizon_h: int = 168
    job_id: str = "CUSTOM"
    scheduled_start: str = ""
    supply_assumed_mw: float = 8505.0
    flex_h: int = 72
    max_concurrent: int = 3
    min_notice_h: int = 12

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class NumberCitation:
    value: float
    unit: str
    source_ref: str

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class Choice:
    plan_id: str
    headline: str
    reasons: list[str]
    numbers_cited: list[dict[str, Any]] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class CriticVerdict:
    passed: bool
    mismatches: list[dict[str, Any]] = field(default_factory=list)
    runbook_flags: list[dict[str, Any]] = field(default_factory=list)
    loop: int = 1
    summary: str = ""
    injected_test: bool = False

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)
