"""The agent's tools: what the orchestrator may call, and the one place tool calls are executed.

    tb = ToolBox(run_id)                 # backends chosen from config (USE_STUBS, JOBS_DIR)
    out = tb.call("forecast", {...})     # validated request -> backend -> validated result; never raises
    tb.outputs["forecast"]               # latest successful output per tool: what the critic checks numbers against
    tb.history                           # every call: name, args, output, error, stub
    tb.save_proposal(proposal)           # code-only (not an agent tool): appends the proposal row

The ToolBox owns the contracts (schemas.py): it validates every request before a backend sees it and every result
before the agent does, so a backend (stub or real) cannot hand the agent an invalid object. Errors come back as
`{"error": ...}` the agent can read, and are visible in the trace and the history: never a silent wrong output.

Backends: `forecast(ForecastRequest, ctx)`, `plan(PlanRequest, ctx)`, `read_jobs(args, ctx) -> [job]`,
`read_runbook(args, ctx) -> text`. Stubs live in stubs.py and are labelled `"stub": true`.
"""
from __future__ import annotations

import csv
import json
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from fenetre import llm
from fenetre.agents import runbook, stubs
from fenetre.agents.schemas import ForecastRequest, ForecastResult, PlanRequest, PlanResult, Proposal
from fenetre.config import get_settings

Backend = Callable[[Any, "ToolContext"], Any]

TOOL_DEFS: List[Dict[str, Any]] = [
    {"type": "function", "function": {
        "name": "forecast",
        "description": "Timestral quantile forecast (q10/q50/q90) for one region and series from the origin, hourly. "
                       "Returns a forecast_id and a summary of citable values.",
        "parameters": {"type": "object", "additionalProperties": False, "required": ["region", "origin"],
                       "properties": {
                           "region": {"type": "string"},
                           "series": {"type": "string", "enum": ["residual_load", "consumption", "wind", "solar"]},
                           "origin": {"type": "string", "description": "ISO-8601 with offset"},
                           "horizon_h": {"type": "integer", "minimum": 1, "maximum": 168},
                           "covariates": {"type": "string", "enum": ["calendar", "weather"]}}}}},
    {"type": "function", "function": {
        "name": "read_jobs",
        "description": "The short maintenance jobs (<= 24 h) that could be scheduled in the region.",
        "parameters": {"type": "object", "additionalProperties": False, "required": ["region"],
                       "properties": {"region": {"type": "string"}}}}},
    {"type": "function", "function": {
        "name": "plan",
        "description": "The deterministic optimizer: places the jobs to maximise the worst-case (q10) margin. "
                       "Returns up to 3 feasible plans (P1..P3) with margin statistics, and infeasible job ids.",
        "parameters": {"type": "object", "additionalProperties": False,
                       "required": ["forecast_id", "job_ids", "supply_assumed_mw"],
                       "properties": {
                           "forecast_id": {"type": "string"},
                           "job_ids": {"type": "array", "items": {"type": "string"}},
                           "supply_assumed_mw": {"type": "number"},
                           "flex_h": {"type": "integer", "minimum": 0},
                           "max_concurrent": {"type": "integer", "minimum": 1},
                           "min_notice_h": {"type": "integer", "minimum": 0}}}}},
    {"type": "function", "function": {
        "name": "read_runbook",
        "description": "The operator's runbook rules (R1, R2, ...) that every plan must respect.",
        "parameters": {"type": "object", "additionalProperties": False, "properties": {}}}},
]

@dataclass
class ToolContext:
    run_id: str
    outputs: Dict[str, Any]
    settings: Any


# ---------------------------------------------------------------- file backends (job book and runbook files; stub if missing)
def _job_book_path(s) -> Path:
    return Path(s.jobs_dir) / "job_book.csv"


def _runbook_path(s) -> Path:
    return Path(s.jobs_dir) / "runbook.md"


def file_jobs(args: Dict[str, Any], ctx: ToolContext) -> List[Dict[str, Any]]:
    """The job book, limited to the requested region and, once a forecast exists, to jobs whose scheduled start falls
    in [origin, origin + horizon_h)."""
    with _job_book_path(ctx.settings).open(encoding="utf-8-sig", newline="") as f:
        rows = list(csv.DictReader(f))
    region = str(args.get("region") or "").lower()
    fc = ctx.outputs.get("forecast") or {}
    t0 = datetime.fromisoformat(fc["origin"]) if fc.get("origin") else None
    t1 = t0 + timedelta(hours=int(fc.get("horizon_h") or 168)) if t0 else None
    out = []
    for r in rows:
        if region and r.get("region") and r["region"].lower() != region:
            continue
        start = r.get("scheduled_start")
        if t0 and start and not (t0 <= datetime.fromisoformat(start) < t1):
            continue
        out.append({**r, "mw": float(r["mw"]), "duration_h": float(r["duration_h"])})
    return out


def file_runbook(args: Dict[str, Any], ctx: ToolContext) -> str:
    return _runbook_path(ctx.settings).read_text(encoding="utf-8")


# ---------------------------------------------------------------- real backends
def real_backends() -> Dict[str, Backend]:
    """The real functions. Imported lazily: if one cannot be imported, the tool returns a visible error."""
    def forecast(req, ctx):
        from fenetre.forecast.timestral import forecast as f
        return _as_dict(f(req))

    def plan(req, ctx):
        from fenetre.plan.optimizer import plan as p
        return _as_dict(p(req, jobs=(ctx.outputs.get("read_jobs") or {}).get("jobs")))  # this run's jobs, as the agent saw them

    return {"forecast": forecast, "plan": plan}


def _as_dict(x: Any) -> Dict[str, Any]:
    return x.to_dict() if hasattr(x, "to_dict") else x


def default_backends(settings) -> Dict[str, Backend]:
    b: Dict[str, Backend] = {"forecast": stubs.forecast, "plan": stubs.plan} if settings.use_stubs else real_backends()
    b["read_jobs"] = file_jobs if _job_book_path(settings).is_file() else stubs.jobs
    b["read_runbook"] = file_runbook if _runbook_path(settings).is_file() else stubs.runbook
    return b


def _is_stub(backend: Backend) -> bool:
    return getattr(backend, "__module__", "") == stubs.__name__


# ---------------------------------------------------------------- the ToolBox
class ToolBox:
    def __init__(self, run_id: str, *, settings=None, backends: Optional[Dict[str, Backend]] = None,
                 requested_jobs: Optional[List[Dict[str, Any]]] = None):
        """`requested_jobs`: jobs an operator asks to place in this run (the web UI's "plan this asset"), listed by
        read_jobs next to the job book's, with source "operator request"."""
        self.run_id = run_id
        self.settings = settings or get_settings()
        self.backends = {**default_backends(self.settings), **(backends or {})}
        self.requested_jobs = [dict(j, source="operator request") for j in requested_jobs or []]
        self.outputs: Dict[str, Any] = {}
        self.history: List[Dict[str, Any]] = []

    def call(self, name: str, args: Optional[Dict[str, Any]]) -> Dict[str, Any]:
        args = dict(args or {})
        backend = self.backends.get(name)
        stub = backend is not None and _is_stub(backend)
        with llm.span(f"tool:{name}", as_type="tool", input=args, metadata={"run_id": self.run_id, "stub": stub}) as sp:
            err: Optional[str] = None
            try:
                if backend is None:
                    raise ValueError(f"unknown tool {name!r}; tools: {sorted(self.backends)}")
                out = self._run(name, args, backend, stub)
            except Exception as e:  # bad arguments, contract breach or a backend crash: all visible, none raised
                err = f"tool {name} failed: {type(e).__name__}: {e}"
                out = {"error": err}
            stub = stub or out.get("stub") is True  # a backend may report stub data itself
            if err is None:
                self.outputs[name] = out
                sp.update(output=out)
            else:
                sp.update(output=out, level="ERROR", status_message=err)
            self.history.append({"name": name, "args": args, "output": out, "error": err, "stub": stub})
            return out

    def _run(self, name: str, args: Dict[str, Any], backend: Backend, stub: bool) -> Dict[str, Any]:
        ctx = ToolContext(run_id=self.run_id, outputs=self.outputs, settings=self.settings)
        if name == "forecast":
            req = ForecastRequest.from_dict({"series": "residual_load", "horizon_h": 168, **args})
            out = dict(backend(req, ctx))
            summary = out.pop("summary", None)
            ForecastResult.from_dict(out)  # the contract, without the extra summary
            return {**out, "summary": summary or {}}
        if name == "plan":
            req = PlanRequest.from_dict({**args, "run_id": self.run_id})
            return PlanResult.from_dict(backend(req, ctx)).to_dict()
        if name == "read_jobs":
            jobs = list(backend(args, ctx))
            clash = {j.get("job_id") for j in jobs} & {j["job_id"] for j in self.requested_jobs}
            if clash:
                raise ValueError(f"requested job id(s) {sorted(clash)} already in the job book")
            return {"jobs": jobs + self.requested_jobs, "stub": stub,
                    "source": "STUB" if stub else str(_job_book_path(self.settings))}
        if name == "read_runbook":
            text = backend(args, ctx)
            return {"text": text, "rule_ids": runbook.rule_ids(text),
                    "stub": stub, "source": "STUB" if stub else str(_runbook_path(self.settings))}
        return dict(backend(args, ctx))

    def save_proposal(self, proposal: Proposal) -> Dict[str, Any]:
        """Append the proposal row (append-only; a status change is a new row).

        USE_STUBS=1: the labelled JSONL stub store. USE_STUBS=0: ClickHouse `proposals` (approval/proposals.py),
        where approve.py and the web UI read it. A failed write raises."""
        stub_store = self.settings.use_stubs
        row = {**proposal.validate().to_dict(), "saved_at": datetime.now(timezone.utc).isoformat(), "stub_store": stub_store}
        path = Path(self.settings.proposals_stub_path)
        store = str(path) if stub_store else "clickhouse:proposals"
        with llm.span("proposal", input={"proposal_id": proposal.proposal_id, "status": proposal.status},
                      metadata={"run_id": self.run_id, "store": store, "stub_store": stub_store}) as sp:
            if stub_store:
                path.parent.mkdir(parents=True, exist_ok=True)
                with path.open("a", encoding="utf-8") as f:
                    f.write(json.dumps(row, ensure_ascii=False) + "\n")
            else:
                from fenetre.approval.proposals import record_proposal

                row.update(record_proposal(proposal, self.outputs))
            sp.update(output=row)
        return {"proposal_id": proposal.proposal_id, "status": proposal.status, "stub_store": stub_store}
