"""JSON contracts between components. Standard library only.

Every handoff is a dict that round-trips through one of these dataclasses:
    obj = Choice.from_dict(d)   # checks keys and types, then calls validate()
    d = obj.to_dict()           # plain JSON-able dict, JSON key names (e.g. "pass")

`from_dict` rejects unknown keys and missing required keys. `validate()` raises
`ValidationError` with the field path on the first problem. Numbers are never prose:
every number a component hands on lives in a typed field.
"""
from __future__ import annotations

import dataclasses
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, ClassVar, Dict, List, Optional

QUANTILES = [0.1, 0.5, 0.9]
SERIES = ("residual_load", "consumption", "wind", "solar")
COVARIATES = ("calendar", "weather")
ACTIONS = ("shift", "keep")
STATUSES = ("proposed", "rejected", "approved", "executed")
DECISIONS = ("approve", "reject")


class ValidationError(ValueError):
    """A contract was violated. The message starts with the field path."""


# ---------------------------------------------------------------- helpers
def _fail(path: str, msg: str) -> None:
    raise ValidationError(f"{path}: {msg}")


def _is_num(v: Any) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def _check_str(path: str, v: Any, nonempty: bool = True) -> None:
    if not isinstance(v, str):
        _fail(path, f"expected string, got {type(v).__name__}")
    if nonempty and not v.strip():
        _fail(path, "must not be empty")


def _check_num(path: str, v: Any) -> None:
    if not _is_num(v):
        _fail(path, f"expected number, got {type(v).__name__}")
    if v != v or v in (float("inf"), float("-inf")):
        _fail(path, "must be finite")


def _check_int(path: str, v: Any, lo: Optional[int] = None, hi: Optional[int] = None) -> None:
    if not isinstance(v, int) or isinstance(v, bool):
        _fail(path, f"expected integer, got {type(v).__name__}")
    if lo is not None and v < lo:
        _fail(path, f"must be >= {lo}, got {v}")
    if hi is not None and v > hi:
        _fail(path, f"must be <= {hi}, got {v}")


def _check_enum(path: str, v: Any, allowed: tuple) -> None:
    if v not in allowed:
        _fail(path, f"must be one of {list(allowed)}, got {v!r}")


def _check_iso(path: str, v: Any) -> datetime:
    """ISO-8601 timestamp that carries a UTC offset (naive times are ambiguous)."""
    _check_str(path, v)
    s = v[:-1] + "+00:00" if v.endswith("Z") else v
    try:
        dt = datetime.fromisoformat(s)
    except ValueError:
        _fail(path, f"not ISO-8601: {v!r}")
    if dt.tzinfo is None or dt.utcoffset() is None:
        _fail(path, f"needs a UTC offset: {v!r}")
    return dt


def _check_list(path: str, v: Any, item_check=None) -> None:
    if not isinstance(v, list):
        _fail(path, f"expected list, got {type(v).__name__}")
    if item_check:
        for i, item in enumerate(v):
            item_check(f"{path}[{i}]", item)


# ---------------------------------------------------------------- base
class Contract:
    """Shared (de)serialisation. Subclasses are dataclasses."""

    # field name -> JSON key, for names Python can't use (e.g. "pass")
    _aliases: ClassVar[Dict[str, str]] = {}
    # field name -> Contract class, for nested objects or lists of them
    _nested: ClassVar[Dict[str, type]] = {}

    def validate(self) -> "Contract":  # pragma: no cover - overridden
        return self

    @classmethod
    def from_dict(cls, d: Any, path: str = ""):
        name = path or cls.__name__
        if not isinstance(d, dict):
            _fail(name, f"expected object, got {type(d).__name__}")
        fields = {f.name: f for f in dataclasses.fields(cls)}
        key_of = {fn: cls._aliases.get(fn, fn) for fn in fields}
        known = set(key_of.values())
        extra = sorted(set(d) - known)
        if extra:
            _fail(name, f"unknown keys {extra}")
        kwargs = {}
        for fn, f in fields.items():
            key = key_of[fn]
            has_default = f.default is not dataclasses.MISSING or f.default_factory is not dataclasses.MISSING
            if key not in d:
                if not has_default:
                    _fail(f"{name}.{key}", "missing")
                continue
            val = d[key]
            sub = cls._nested.get(fn)
            if sub is not None:
                if isinstance(val, list):
                    val = [sub.from_dict(x, f"{name}.{key}[{i}]") for i, x in enumerate(val)]
                elif isinstance(val, dict):
                    val = sub.from_dict(val, f"{name}.{key}")
            kwargs[fn] = val
        obj = cls(**kwargs)
        obj.validate()
        return obj

    def to_dict(self) -> Dict[str, Any]:
        out = {}
        for f in dataclasses.fields(self):
            v = getattr(self, f.name)
            if isinstance(v, Contract):
                v = v.to_dict()
            elif isinstance(v, list):
                v = [x.to_dict() if isinstance(x, Contract) else x for x in v]
            out[self._aliases.get(f.name, f.name)] = v
        return out


def _validate_nested(path: str, items: list, cls: type) -> None:
    _check_list(path, items)
    for i, it in enumerate(items):
        if not isinstance(it, cls):
            _fail(f"{path}[{i}]", f"expected {cls.__name__}")
        it.validate()


# ---------------------------------------------------------------- forecast
@dataclass
class ForecastRequest(Contract):
    region: str
    series: str
    origin: str  # ISO-8601 with offset
    horizon_h: int  # 1..168
    covariates: str = "calendar"
    context_h: Optional[int] = None  # hours of history before the origin; None = the forecaster's default

    def validate(self):
        _check_str("ForecastRequest.region", self.region)
        _check_enum("ForecastRequest.series", self.series, SERIES)
        _check_iso("ForecastRequest.origin", self.origin)
        _check_int("ForecastRequest.horizon_h", self.horizon_h, 1, 168)
        _check_enum("ForecastRequest.covariates", self.covariates, COVARIATES)
        if self.context_h is not None:
            _check_int("ForecastRequest.context_h", self.context_h, 1, 32768)  # Timestral's maximum context
        return self


@dataclass
class ForecastResult(Contract):
    forecast_id: str
    run_id: str
    region: str
    series: str
    origin: str
    horizon_h: int
    quantiles: List[float]
    rows_written: int
    model: str
    model_size: str
    latency_ms: int
    stub: bool
    context_h: Optional[int] = None  # history hours actually used

    def validate(self):
        p = "ForecastResult"
        if self.context_h is not None:
            _check_int(f"{p}.context_h", self.context_h, 1, 32768)
        for k in ("forecast_id", "run_id", "region", "model"):
            _check_str(f"{p}.{k}", getattr(self, k))
        _check_str(f"{p}.model_size", self.model_size, nonempty=False)
        _check_enum(f"{p}.series", self.series, SERIES)
        _check_iso(f"{p}.origin", self.origin)
        _check_int(f"{p}.horizon_h", self.horizon_h, 1, 168)
        _check_list(f"{p}.quantiles", self.quantiles, _check_num)
        if sorted(self.quantiles) != QUANTILES:
            _fail(f"{p}.quantiles", f"must be {QUANTILES}, got {self.quantiles}")
        _check_int(f"{p}.rows_written", self.rows_written, 0)
        _check_int(f"{p}.latency_ms", self.latency_ms, 0)
        if not isinstance(self.stub, bool):
            _fail(f"{p}.stub", "expected bool")
        return self


# ---------------------------------------------------------------- plan
@dataclass
class PlanRequest(Contract):
    run_id: str
    forecast_id: str
    job_ids: List[str]
    supply_assumed_mw: float
    flex_h: int = 72
    max_concurrent: int = 3
    min_notice_h: int = 48

    def validate(self):
        p = "PlanRequest"
        _check_str(f"{p}.run_id", self.run_id)
        _check_str(f"{p}.forecast_id", self.forecast_id)
        _check_list(f"{p}.job_ids", self.job_ids, _check_str)
        _check_num(f"{p}.supply_assumed_mw", self.supply_assumed_mw)
        if self.supply_assumed_mw <= 0:
            _fail(f"{p}.supply_assumed_mw", "must be > 0")
        _check_int(f"{p}.flex_h", self.flex_h, 0)
        _check_int(f"{p}.max_concurrent", self.max_concurrent, 1)
        _check_int(f"{p}.min_notice_h", self.min_notice_h, 0)
        return self


@dataclass
class Assignment(Contract):
    job_id: str
    start: str
    end: str
    mw: float
    moved_h: float

    def validate(self):
        p = "Assignment"
        _check_str(f"{p}.job_id", self.job_id)
        s = _check_iso(f"{p}.start", self.start)
        e = _check_iso(f"{p}.end", self.end)
        if e <= s:
            _fail(f"{p}.end", "must be after start")
        if (e - s).total_seconds() > 24 * 3600:
            _fail(f"{p}.end", "jobs are at most 24 h")
        _check_num(f"{p}.mw", self.mw)
        if self.mw < 0:
            _fail(f"{p}.mw", "must be >= 0")
        _check_num(f"{p}.moved_h", self.moved_h)
        return self


@dataclass
class Plan(Contract):
    plan_id: str
    assignments: List[Assignment]
    min_margin_q10_mw: float
    min_margin_q50_mw: float
    mwh_in_tightest_decile: float
    _nested: ClassVar[Dict[str, type]] = {"assignments": Assignment}

    def validate(self):
        p = "Plan"
        _check_str(f"{p}.plan_id", self.plan_id)
        _validate_nested(f"{p}.assignments", self.assignments, Assignment)
        for k in ("min_margin_q10_mw", "min_margin_q50_mw", "mwh_in_tightest_decile"):
            _check_num(f"{p}.{k}", getattr(self, k))
        return self


@dataclass
class PlanResult(Contract):
    plans: List[Plan]
    infeasible_jobs: List[str]
    stub: bool
    # The planners' habit, for comparison only: every job at its scheduled_start, scored the same way.
    # Citable (e.g. "plan:habit.min_margin_q10_mw") but never choosable: it is not one of `plans`.
    habit: Optional[Plan] = None
    _nested: ClassVar[Dict[str, type]] = {"plans": Plan, "habit": Plan}

    def validate(self):
        p = "PlanResult"
        _validate_nested(f"{p}.plans", self.plans, Plan)
        if self.habit is not None:
            _validate_nested(f"{p}.habit", [self.habit], Plan)
        if len(self.plans) > 3:
            _fail(f"{p}.plans", f"at most 3 plans, got {len(self.plans)}")
        ids = [x.plan_id for x in self.plans]
        if len(set(ids)) != len(ids):
            _fail(f"{p}.plans", f"duplicate plan_id in {ids}")
        _check_list(f"{p}.infeasible_jobs", self.infeasible_jobs, _check_str)
        if not isinstance(self.stub, bool):
            _fail(f"{p}.stub", "expected bool")
        return self


# ---------------------------------------------------------------- choice / critic
@dataclass
class NumberCited(Contract):
    value: float
    unit: str
    source_ref: str  # "<tool>:<path>", e.g. "plan:P2.min_margin_q10_mw"

    def validate(self):
        p = "NumberCited"
        _check_num(f"{p}.value", self.value)
        _check_str(f"{p}.unit", self.unit, nonempty=False)
        _check_str(f"{p}.source_ref", self.source_ref)
        tool, sep, rest = self.source_ref.partition(":")
        if not sep or not tool or not rest:
            _fail(f"{p}.source_ref", f"must look like '<tool>:<path>', got {self.source_ref!r}")
        return self


@dataclass
class Choice(Contract):
    plan_id: str
    reasons: List[str]
    numbers_cited: List[NumberCited]
    _nested: ClassVar[Dict[str, type]] = {"numbers_cited": NumberCited}

    def validate(self):
        _check_str("Choice.plan_id", self.plan_id)
        _check_list("Choice.reasons", self.reasons, _check_str)
        if not self.reasons:
            _fail("Choice.reasons", "at least one reason")
        _validate_nested("Choice.numbers_cited", self.numbers_cited, NumberCited)
        return self


@dataclass
class Mismatch(Contract):
    value: Any  # the number as found (may be unparseable text)
    where: str

    def validate(self):
        _check_str("Mismatch.where", self.where)
        return self


@dataclass
class RunbookFlag(Contract):
    rule_id: str
    text: str

    def validate(self):
        _check_str("RunbookFlag.rule_id", self.rule_id)
        _check_str("RunbookFlag.text", self.text)
        return self


@dataclass
class CriticVerdict(Contract):
    passed: bool  # JSON key "pass"
    mismatches: List[Mismatch]
    runbook_flags: List[RunbookFlag]
    loop: int
    _aliases: ClassVar[Dict[str, str]] = {"passed": "pass"}
    _nested: ClassVar[Dict[str, type]] = {"mismatches": Mismatch, "runbook_flags": RunbookFlag}

    def validate(self):
        p = "CriticVerdict"
        if not isinstance(self.passed, bool):
            _fail(f"{p}.pass", "expected bool")
        _validate_nested(f"{p}.mismatches", self.mismatches, Mismatch)
        _validate_nested(f"{p}.runbook_flags", self.runbook_flags, RunbookFlag)
        _check_int(f"{p}.loop", self.loop, 0)
        if self.passed and (self.mismatches or self.runbook_flags):
            _fail(f"{p}.pass", "cannot pass with mismatches or runbook flags")
        return self


# ---------------------------------------------------------------- proposal / approval
@dataclass
class Proposal(Contract):
    proposal_id: str
    run_id: str
    forecast_ids: List[str]
    plan_id: str
    job_id: str
    action: str
    window_start: str
    window_end: str
    numbers_used: List[NumberCited]
    reasoning: str
    status: str = "proposed"
    approver: Optional[str] = None
    approved_at: Optional[str] = None
    trace_url: Optional[str] = None
    _nested: ClassVar[Dict[str, type]] = {"numbers_used": NumberCited}

    def validate(self):
        p = "Proposal"
        for k in ("proposal_id", "run_id", "plan_id", "job_id", "reasoning"):
            _check_str(f"{p}.{k}", getattr(self, k))
        _check_list(f"{p}.forecast_ids", self.forecast_ids, _check_str)
        if not self.forecast_ids:
            _fail(f"{p}.forecast_ids", "at least one forecast_id")
        _check_enum(f"{p}.action", self.action, ACTIONS)
        s = _check_iso(f"{p}.window_start", self.window_start)
        e = _check_iso(f"{p}.window_end", self.window_end)
        if e <= s:
            _fail(f"{p}.window_end", "must be after window_start")
        _validate_nested(f"{p}.numbers_used", self.numbers_used, NumberCited)
        _check_enum(f"{p}.status", self.status, STATUSES)
        if self.status in ("approved", "executed"):
            # a human says yes first: approval needs who and when
            _check_str(f"{p}.approver", self.approver)
            _check_iso(f"{p}.approved_at", self.approved_at)
        else:
            if self.approver is not None:
                _check_str(f"{p}.approver", self.approver)
            if self.approved_at is not None:
                _check_iso(f"{p}.approved_at", self.approved_at)
        if self.trace_url is not None:
            _check_str(f"{p}.trace_url", self.trace_url)
        return self


@dataclass
class Approval(Contract):
    proposal_id: str
    approver: str
    decision: str
    reason: str
    at: str

    def validate(self):
        p = "Approval"
        _check_str(f"{p}.proposal_id", self.proposal_id)
        _check_str(f"{p}.approver", self.approver)
        _check_enum(f"{p}.decision", self.decision, DECISIONS)
        _check_str(f"{p}.reason", self.reason, nonempty=False)
        _check_iso(f"{p}.at", self.at)
        return self


# ---------------------------------------------------------------- LLM output schema
# Strict JSON schema the orchestrator asks Mistral for when it outputs a Choice.
# Code still runs Choice.from_dict() on the result: the schema is a hint, not a check.
CHOICE_JSON_SCHEMA: Dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": ["plan_id", "reasons", "numbers_cited"],
    "properties": {
        "plan_id": {"type": "string"},
        "reasons": {"type": "array", "items": {"type": "string"}},
        "numbers_cited": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["value", "unit", "source_ref"],
                "properties": {
                    "value": {"type": "number"},
                    "unit": {"type": "string"},
                    "source_ref": {"type": "string"},
                },
            },
        },
    },
}

__all__ = [
    "ValidationError", "Contract", "ForecastRequest", "ForecastResult", "PlanRequest", "Assignment",
    "Plan", "PlanResult", "NumberCited", "Choice", "Mismatch", "RunbookFlag", "CriticVerdict",
    "Proposal", "Approval", "CHOICE_JSON_SCHEMA", "QUANTILES", "SERIES",
]
