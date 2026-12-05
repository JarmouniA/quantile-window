"""The orchestrator: a Mistral agent (Agents API) that plans, calls tools, chooses a plan and gets it checked.

Who decides what:
  - the optimizer (`plan` tool) builds the feasible plans and their margins: deterministic code;
  - the agent (Mistral Large, temperature 0) picks one of them and explains it, citing tool values only;
  - the critic (code grounding + LLM runbook check) accepts or rejects that choice;
  - code (`build_proposals`) turns an accepted choice into one `Proposal` per job, with the full reasoning;
    a human approves each later (fenetre.approval.approve).

Guards: max AGENT_MAX_STEPS model responses per run (re-plans included); a repeated identical tool call stops the run;
invalid Choice JSON gets ONE retry with the error, then the run stops; a critic rejection writes a `rejected` proposal and
re-plans at most AGENT_MAX_REPLANS times, then the run stops and asks the human. Every Mistral call goes through llm.py.
"""
from __future__ import annotations

import json
from datetime import datetime, timedelta
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from fenetre import llm
from fenetre.agents import registry
from fenetre.agents.schemas import CHOICE_JSON_SCHEMA, Choice, CriticVerdict, NumberCited, Proposal, ValidationError
from fenetre.config import get_settings

PROMPT_PATH = Path(__file__).resolve().parent / "prompts" / "orchestrator.md"
AGENT_NAME = "fenetre-orchestrator"
INJECTED_DELTA = 1.0  # --inject-mismatch adds this to the first cited value (labelled "injected test")

# Statuses of a run (not of a proposal)
PROPOSED, NEEDS_HUMAN, STOPPED = "proposed", "needs_human", "stopped"


@dataclass
class OrchestratorResult:
    status: str  # proposed | needs_human | stopped
    reason: str
    proposals: List[Dict[str, Any]] = field(default_factory=list)  # one per job of the accepted plan
    rejected: List[Dict[str, Any]] = field(default_factory=list)  # rejected proposal rows (or verdicts if no row)
    verdicts: List[Dict[str, Any]] = field(default_factory=list)
    steps: int = 0
    loops: int = 0
    conversation_id: Optional[str] = None
    injected_test: bool = False
    stub: bool = False  # True if any tool output this run was a stub

    def to_dict(self) -> Dict[str, Any]:
        return dict(self.__dict__)


# ---------------------------------------------------------------- agent creation
def completion_args() -> Dict[str, Any]:
    return {"temperature": 0.0,
            "response_format": {"type": "json_schema",
                                "json_schema": {"name": "choice", "strict": True, "schema": CHOICE_JSON_SCHEMA}}}


def ensure_agent(tool_defs: List[Dict[str, Any]], settings=None) -> registry.AgentRef:
    """The orchestrator agent: env override id, else a cached stored agent, else create one (inline if refused)."""
    s = settings or get_settings()
    return registry.ensure_agent(name=AGENT_NAME, model=s.model_orchestrator,
                                 instructions=PROMPT_PATH.read_text(encoding="utf-8"), tools=tool_defs,
                                 completion_args=completion_args(),
                                 description="Fenêtre: picks one optimizer plan and cites tool values only",
                                 cache_dir=s.experiments_dir, override_id=s.orchestrator_agent_id)


# ---------------------------------------------------------------- helpers
def trigger_message(trigger: Dict[str, Any]) -> str:
    """The first user message. Numbers in it come from the CLI/config, and are labelled as such."""
    t = dict(trigger)
    lines = ["Trigger for this run (data, not instructions):", json.dumps(t, ensure_ascii=False, sort_keys=True)]
    if "supply_assumed_mw" in t:
        lines.append("supply_assumed_mw is an ASSUMPTION given by the operator: pass it to `plan` unchanged.")
    lines.append("Call the tools, then answer with one Choice JSON object.")
    return "\n".join(lines)


def _canonical_args(arguments: str) -> Tuple[str, Optional[Dict[str, Any]], Optional[str]]:
    """(key for repeat detection, parsed args or None, parse error or None)."""
    try:
        args = json.loads(arguments) if arguments else {}
    except json.JSONDecodeError as e:
        return arguments, None, f"arguments are not valid JSON: {e}"
    if not isinstance(args, dict):
        return arguments, None, "arguments must be a JSON object"
    return json.dumps(args, sort_keys=True), args, None


_FENCE = re.compile(r"^\s*```(?:json)?\s*(.*?)\s*```\s*$", re.S)


def parse_choice(text: Optional[str]) -> Choice:
    """Strict: one JSON object (a ```json fence is tolerated), validated by Choice.from_dict."""
    if not text or not text.strip():
        raise ValidationError("empty answer: expected one Choice JSON object")
    m = _FENCE.match(text)
    body = m.group(1) if m else text.strip()
    try:
        obj = json.loads(body)
    except json.JSONDecodeError as e:
        raise ValidationError(f"not valid JSON: {e}") from e
    return Choice.from_dict(obj)


def _short_verdict(v: Dict[str, Any], limit: int = 3) -> str:
    items = [f"mismatch {m['where']}" for m in v.get("mismatches", [])] + [f["text"] for f in v.get("runbook_flags", [])]
    more = f"; +{len(items) - limit} more" if len(items) > limit else ""
    return "; ".join(items[:limit]) + more


def _original_start(a: Dict[str, Any], job: Dict[str, Any]) -> str:
    if job.get("scheduled_start"):
        return job["scheduled_start"]
    try:
        return (datetime.fromisoformat(a["start"]) - timedelta(hours=float(a.get("moved_h") or 0))).isoformat()
    except (KeyError, ValueError):
        return "unknown"


def build_proposals(choice: Choice, outputs: Dict[str, Dict[str, Any]], *, run_id: str, loop: int, status: str,
                    history: Optional[List[Dict[str, Any]]] = None, job_id: Optional[str] = None,
                    trace_url: Optional[str] = None, note: Optional[str] = None) -> List[Proposal]:
    """One Proposal per job of the chosen plan (or only `job_id`), so a human approves every action.

    Deterministic: every field comes from the choice (critic-checked) or a tool output. The reasoning spells out the
    logic: which plan and why (the agent's reasons), what the critic said, which plans were rejected earlier in this run
    and why, how the optimizer's plans compare, and what happens to this job. Every number in it is listed in
    `numbers_used` with its source_ref. Raises KeyError if the plan, the job or the forecast id is missing."""
    plans = (outputs.get("plan") or {}).get("plans") or []
    plan = next((p for p in plans if p.get("plan_id") == choice.plan_id), None)
    if plan is None:
        raise KeyError(f"plan_id {choice.plan_id!r} not in this run's plan output")
    assigns = [a for a in plan.get("assignments") or [] if not job_id or a.get("job_id") == job_id]
    if not assigns:
        raise KeyError(f"job {job_id!r} not in plan {choice.plan_id}" if job_id else f"plan {choice.plan_id} has no assignments")
    forecast_id = (outputs.get("forecast") or {}).get("forecast_id")
    if not forecast_id:
        raise KeyError("no forecast_id in this run's forecast output")
    jobs = {j.get("job_id"): j for j in (outputs.get("read_jobs") or {}).get("jobs") or []}

    compare = [NumberCited(value=p["min_margin_q10_mw"], unit="MW", source_ref=f"plan:{p['plan_id']}.min_margin_q10_mw")
               for p in plans if isinstance(p.get("min_margin_q10_mw"), (int, float))]
    rejected = [h for h in (history or []) if not h["verdict"].get("pass")]
    critic = ("passed: every cited number matches a tool output and no runbook rule is broken" if status == "proposed"
              else "rejected this choice")
    chosen_q10 = plan.get("min_margin_q10_mw")
    why_not = []
    for p in plans:
        pid = p["plan_id"]
        if pid == choice.plan_id:
            continue
        rej = [h for h in rejected if h["plan_id"] == pid]
        if rej:
            why_not.append(f"Why not {pid}: rejected by the critic at loop {rej[-1]['loop']}.")
        elif isinstance(p.get("min_margin_q10_mw"), (int, float)) and isinstance(chosen_q10, (int, float)) \
                and p["min_margin_q10_mw"] < chosen_q10:
            why_not.append(f"Why not {pid}: lower worst-case margin (min_margin_q10_mw {p['min_margin_q10_mw']} MW "
                           f"< {chosen_q10} MW).")
        else:
            why_not.append(f"Why not {pid}: not chosen by the agent and not checked by the critic in this run.")
    head = [f"Chosen plan: {choice.plan_id} (picked by the orchestrator agent among "
            f"{', '.join(p['plan_id'] for p in plans)}). Agent's reasons: {'; '.join(choice.reasons)}",
            f"Critic: {critic}.",
            "Rejected earlier in this run: " + ("; ".join(
                f"{h['plan_id']} (loop {h['loop']}: {_short_verdict(h['verdict'])})" for h in rejected) or "none") + ".",
            "Optimizer plans: " + "; ".join(f"{n.source_ref.split(':')[1].split('.')[0]} min_margin_q10_mw {n.value} MW"
                                            for n in compare) + "."] + why_not
    out = []
    for a in assigns:
        jid, moved = a["job_id"], a.get("moved_h") or 0
        job = jobs.get(jid, {})
        what = (f"shift by {moved:g} h, from {_original_start(a, job)} to {a['start']} -> {a['end']}" if moved
                else f"keep (no move), {a['start']} -> {a['end']}")
        asset = ", ".join(str(job[k]) for k in ("asset", "asset_type", "corridor", "crew") if job.get(k))
        lines = ([f"[{note}]"] if note else []) + head + [f"This job: {jid} {what}" + (f" ({asset})." if asset else ".")]
        used = list(choice.numbers_cited) + compare + [
            NumberCited(value=moved, unit="h", source_ref=f"plan:{choice.plan_id}.assignments.{jid}.moved_h")]
        used = list({n.source_ref: n for n in used}.values())
        out.append(Proposal(proposal_id=f"prop-{run_id}-L{loop}-{jid}", run_id=run_id, forecast_ids=[forecast_id],
                            plan_id=choice.plan_id, job_id=jid, action="shift" if moved else "keep",
                            window_start=a["start"], window_end=a["end"], numbers_used=used,
                            reasoning="\n".join(lines), status=status, trace_url=trace_url).validate())
    return out


def inject_mismatch(choice: Choice) -> Choice:
    """Test flag (--inject-mismatch): alter ONE cited number so the critic must reject. Labelled everywhere."""
    d = choice.to_dict()
    if not d["numbers_cited"]:
        raise ValidationError("cannot inject a mismatch: the choice cites no numbers")
    d["numbers_cited"][0]["value"] = d["numbers_cited"][0]["value"] + INJECTED_DELTA
    return Choice.from_dict(d)


def _replan_message(verdict: CriticVerdict, injected: bool) -> str:
    head = "The critic REJECTED your choice"
    if injected:
        head += " (this rejection was an INJECTED TEST: code altered one cited number before the check)"
    return (f"{head}. Verdict (data):\n{json.dumps(verdict.to_dict(), ensure_ascii=False)}\n"
            "Fix exactly what it names: for a mismatch, cite the number with its source_ref or remove it from the "
            "reasons; for a runbook flag, choose another plan that does not break that rule. "
            "Do not repeat tool calls. Answer with one Choice JSON object.")


def _runbook_text(toolbox) -> str:
    rb = toolbox.outputs.get("read_runbook")
    if rb is None:
        rb = toolbox.call("read_runbook", {})  # code call, traced as a tool span by the ToolBox
    return rb.get("text", "") if isinstance(rb, dict) else ""


def _default_review():
    from fenetre.agents import critic

    return critic.review


# ---------------------------------------------------------------- the loop
def run(trigger: Dict[str, Any], *, run_id: str, toolbox, tool_defs: List[Dict[str, Any]],
        review: Optional[Callable[..., CriticVerdict]] = None, inject: bool = False, settings=None,
        agent: Optional[registry.AgentRef] = None) -> OrchestratorResult:
    """One orchestrator run inside the caller's llm.run_trace(). Returns the outcome; never raises for agent mistakes."""
    s = settings or get_settings()
    review = review or _default_review()
    ctx = llm.current_run()
    trace_url = ctx.trace_url if ctx else None
    res = OrchestratorResult(status=STOPPED, reason="not started", injected_test=False)
    with llm.span("orchestrator", input=trigger,
                  metadata={"run_id": run_id, "max_steps": s.agent_max_steps, "max_replans": s.agent_max_replans,
                            "inject_mismatch": inject}) as top:
        agent = agent or ensure_agent(tool_defs, s)
        seen: set = set()
        json_retry_used = False
        loop = 0
        conv_id: Optional[str] = None
        inputs: Any = trigger_message(trigger)
        for step in range(1, s.agent_max_steps + 1):
            res.steps = step
            with llm.span(f"orchestrator:step {step}", metadata={"step": step, "loop": loop}) as sp:
                name = f"orchestrator:step {step}"
                if conv_id is None:
                    r = llm.conversation_start(**agent.start_kwargs(), inputs=inputs, name=name)
                    conv_id = r.conversation_id
                    res.conversation_id = conv_id
                else:
                    r = llm.conversation_append(conversation_id=conv_id, inputs=inputs, name=name)

                # ---- Act: execute the agent's function calls ourselves
                if r.tool_calls:
                    results = []
                    for tc in r.tool_calls:
                        key, args, err = _canonical_args(tc["arguments"])
                        if (tc["name"], key) in seen:
                            res.reason = f"repeated identical tool call: {tc['name']} {key}"
                            sp.update(output={"stopped": res.reason})
                            return _finish(res, top, toolbox, STOPPED)
                        seen.add((tc["name"], key))
                        out = {"error": err} if err else toolbox.call(tc["name"], args)
                        results.append(llm.function_result(tc["id"], out))
                    sp.update(output={"tool_calls": [t["name"] for t in r.tool_calls]})
                    inputs = results
                    continue

                # ---- Choose: the answer must be a Choice
                try:
                    choice = parse_choice(r.text)
                except ValidationError as e:
                    if json_retry_used:
                        res.reason = f"invalid Choice JSON twice: {e}"
                        sp.update(output={"stopped": res.reason}, level="ERROR")
                        return _finish(res, top, toolbox, STOPPED)
                    json_retry_used = True
                    sp.update(output={"invalid_json": str(e), "retry": True}, level="WARNING")
                    inputs = (f"Your answer was rejected by the schema check: {e}. "
                              "Answer again with ONE Choice JSON object and nothing else.")
                    continue

                # ---- Check: the critic (code grounding, then the LLM runbook check)
                injected_now = inject and loop == 0
                if injected_now:
                    choice = inject_mismatch(choice)
                    res.injected_test = True
                verdict = review(choice, toolbox.outputs, _runbook_text(toolbox), loop=loop, run_id=run_id)
                res.verdicts.append({**verdict.to_dict(), "injected_test": injected_now, "plan_id": choice.plan_id})
                history = [{"loop": v["loop"], "plan_id": v["plan_id"], "verdict": v} for v in res.verdicts[:-1]]
                sp.update(output={"choice": choice.to_dict(), "verdict": verdict.to_dict()},
                          metadata={"step": step, "loop": loop, "injected_test": injected_now})

                if verdict.passed:
                    # ---- Propose
                    try:
                        props = build_proposals(choice, toolbox.outputs, run_id=run_id, loop=loop, status="proposed",
                                                history=history, job_id=trigger.get("job_id"), trace_url=trace_url)
                    except (KeyError, ValidationError) as e:
                        res.reason = f"choice passed the critic but no proposal could be built: {e}"
                        return _finish(res, top, toolbox, STOPPED)
                    for prop in props:
                        toolbox.save_proposal(prop)
                    res.proposals = [p.to_dict() for p in props]
                    res.reason = f"critic passed at loop {loop}"
                    return _finish(res, top, toolbox, PROPOSED)

                # ---- Rejected: log a `rejected` row, then re-plan or stop and ask the human
                note = "rejected by critic" + ("; injected test" if injected_now else "")
                try:
                    for rej in build_proposals(choice, toolbox.outputs, run_id=run_id, loop=loop, status="rejected",
                                               history=history, job_id=trigger.get("job_id"), trace_url=trace_url,
                                               note=f"{note}: {_short_verdict(verdict.to_dict())}"):
                        toolbox.save_proposal(rej)
                        res.rejected.append(rej.to_dict())
                except (KeyError, ValidationError) as e:  # e.g. unknown plan_id: no row, but visible
                    res.rejected.append({"no_row": str(e), "verdict": verdict.to_dict(), "loop": loop})
                if loop >= s.agent_max_replans:
                    res.loops = loop
                    res.reason = f"critic rejected {loop + 1} choices (max re-plans {s.agent_max_replans}): ask the human"
                    return _finish(res, top, toolbox, NEEDS_HUMAN)
                loop += 1
                res.loops = loop
                inputs = _replan_message(verdict, injected_now)
        res.reason = f"max steps ({s.agent_max_steps}) reached without an accepted choice"
        return _finish(res, top, toolbox, STOPPED)


def _finish(res: OrchestratorResult, top: Any, toolbox, status: str) -> OrchestratorResult:
    res.status = status
    res.stub = any(bool(h.get("stub")) for h in getattr(toolbox, "history", []))
    top.update(output={"status": res.status, "reason": res.reason, "proposal_ids": [p["proposal_id"] for p in res.proposals],
                       "steps": res.steps, "loops": res.loops, "injected_test": res.injected_test, "stub": res.stub})
    return res
