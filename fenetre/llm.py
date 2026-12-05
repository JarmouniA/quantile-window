"""The ONLY Mistral entry point. Nobody else imports the Mistral SDK.

Every call attempt, including failures and retries, becomes:
  1. a Langfuse *generation* under the current run trace: model, parameters, full input and output,
     usage tokens, latency, stop reason, error;
  2. one JSONL line in `experiments/<date>-<experiment>.jsonl` (fields: docs/EXPERIMENTS.md).

Retries happen here only: on HTTP 429, 5xx and timeouts, with exponential backoff and jitter,
capped by config. Auth (401/403) and bad requests (4xx) are never retried. The SDK's own retries stay off.

Also the one place that talks to Langfuse: `run_trace()` opens the run's trace, `span()` opens a child
span (tool calls, critic, proposal), `score()` writes a score on the current trace. If Langfuse keys are
missing, tracing is DISABLED loudly (stderr + `"langfuse": false` in every JSONL line), never silently.

    with llm.run_trace("fenetre-run", run_id="run-…", experiment="run") as t:
        r = llm.chat([{"role": "user", "content": "hi"}], name="smoke")
        print(r.text, r.usage, t.trace_url)
"""
from __future__ import annotations

import contextvars
import itertools
import json
import random
import sys
import time
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, Iterator, List, Optional

from fenetre.config import get_settings

RETRYABLE_STATUS = {429, 500, 502, 503, 504}

# Injection points for tests (never set in production code).
_client: Any = None
_langfuse: Any = None
_sleep: Callable[[float], None] = time.sleep
_warned_no_langfuse = False


# ---------------------------------------------------------------- errors / results
class LLMError(RuntimeError):
    """A Mistral call failed for good (after any allowed retries)."""

    def __init__(self, message: str, *, status_code: Optional[int], retryable: bool, attempts: int,
                 error_type: str):
        super().__init__(message)
        self.status_code = status_code
        self.retryable = retryable
        self.attempts = attempts
        self.error_type = error_type


@dataclass
class LLMResult:
    raw: Any  # the SDK response object
    output: Any  # JSON-able dump of the response
    text: Optional[str]  # assistant text, if any
    tool_calls: List[Dict[str, Any]]  # [{"id","name","arguments"}], arguments as a JSON string
    usage: Optional[Dict[str, int]]
    stop_reason: Optional[str]
    latency_ms: int
    model: str
    attempts: int
    conversation_id: Optional[str] = None


# ---------------------------------------------------------------- run context
@dataclass
class _RunCtx:
    run_id: str
    experiment: str
    trace_id: Optional[str] = None
    trace_url: Optional[str] = None
    calls: Any = field(default_factory=lambda: itertools.count(1))
    metadata: Dict[str, Any] = field(default_factory=dict)
    llm_calls: List[Dict[str, Any]] = field(default_factory=list)  # one entry per attempt: tokens, cost estimate, error


_run: contextvars.ContextVar[Optional[_RunCtx]] = contextvars.ContextVar("fenetre_run", default=None)


def current_run() -> Optional[_RunCtx]:
    return _run.get()


# ---------------------------------------------------------------- cost (an ESTIMATE, always labelled with its source)
COST_SOURCE = ("estimate from Mistral API list prices per 1M tokens as of 2026-12-05 "
               "(mistral.ai/pricing); not billed amounts")
PRICES_PER_1M_USD = [  # (model id prefix, input, output); first match wins, unknown models fall back to the large price
    ("mistral-large", 2.00, 6.00),
    ("mistral-medium", 0.40, 2.00),
    ("mistral-small", 0.10, 0.30),
    ("ministral", 0.10, 0.10),
]


def estimate_cost_usd(model: str, usage: Optional[Dict[str, int]]) -> Optional[Dict[str, float]]:
    """{"input", "output", "total"} in USD from the API's usage, or None without usage. See COST_SOURCE."""
    if not usage:
        return None
    m = (model or "").lower()
    rate_in, rate_out = next(((i, o) for prefix, i, o in PRICES_PER_1M_USD if prefix in m), PRICES_PER_1M_USD[0][1:])
    ic = usage.get("prompt_tokens", 0) / 1e6 * rate_in
    oc = usage.get("completion_tokens", 0) / 1e6 * rate_out
    return {"input": round(ic, 6), "output": round(oc, 6), "total": round(ic + oc, 6)}


def run_cost(ctx: Optional[_RunCtx] = None) -> Dict[str, Any]:
    """Tokens and estimated cost of every LLM call so far in the run (failed attempts included, at 0 tokens)."""
    ctx = ctx or _run.get()
    calls = list(ctx.llm_calls) if ctx else []
    return {"total_tokens": sum(c.get("total_tokens") or 0 for c in calls),
            "cost_usd": round(sum(c.get("cost_usd") or 0.0 for c in calls), 6),
            "cost_source": COST_SOURCE, "calls": calls}


# ---------------------------------------------------------------- lazy clients
def _get_client():
    global _client
    if _client is None:
        s = get_settings()
        if not s.mistral_api_key:
            raise LLMError("MISTRAL_API_KEY is not set", status_code=None, retryable=False, attempts=0,
                           error_type="ConfigError")
        from mistralai.client import Mistral  # the only SDK import in the repo

        _client = Mistral(api_key=s.mistral_api_key, timeout_ms=int(s.llm_timeout_s * 1000))
    return _client


def _get_langfuse():
    """The Langfuse client, or None (tracing disabled, announced once on stderr)."""
    global _langfuse, _warned_no_langfuse
    if _langfuse is not None:
        return _langfuse
    s = get_settings()
    if not s.langfuse_enabled:
        if not _warned_no_langfuse:
            print("[fenetre.llm] LANGFUSE DISABLED: LANGFUSE_PUBLIC_KEY/SECRET_KEY unset. "
                  "Calls are logged to experiments/ JSONL only, NOT traced.", file=sys.stderr)
            _warned_no_langfuse = True
        return None
    from langfuse import Langfuse

    _langfuse = Langfuse(public_key=s.langfuse_public_key, secret_key=s.langfuse_secret_key, host=s.langfuse_host)
    return _langfuse


class _NoopObs:
    id = None

    def update(self, **_: Any) -> "_NoopObs":
        return self


@contextmanager
def _observation(**kwargs: Any) -> Iterator[Any]:
    lf = _get_langfuse()
    if lf is None:
        yield _NoopObs()
        return
    with lf.start_as_current_observation(**kwargs) as obs:
        yield obs


# ---------------------------------------------------------------- tracing API (used by agents/run.py)
@contextmanager
def run_trace(name: str, *, run_id: str, experiment: str = "run", input: Any = None,
              metadata: Optional[Dict[str, Any]] = None) -> Iterator[_RunCtx]:
    """One Langfuse trace per run. Every llm call and span() inside nests under it."""
    meta = {"run_id": run_id, **(metadata or {})}
    ctx = _RunCtx(run_id=run_id, experiment=experiment, metadata=meta)
    token = _run.set(ctx)
    try:
        with _observation(name=name, as_type="agent", input=input, metadata=meta) as root:
            lf = _get_langfuse()
            if lf is not None:
                ctx.trace_id = lf.get_current_trace_id()
                ctx.trace_url = lf.get_trace_url(trace_id=ctx.trace_id)
            ctx.root = root  # type: ignore[attr-defined]
            yield ctx
    finally:
        _run.reset(token)
        flush()


@contextmanager
def span(name: str, *, as_type: str = "span", input: Any = None,
         metadata: Optional[Dict[str, Any]] = None) -> Iterator[Any]:
    """A child observation (tool call, critic, proposal, approval). Call .update(output=...) on it."""
    with _observation(name=name, as_type=as_type, input=input, metadata=metadata) as obs:
        yield obs


def score(name: str, value: Any, *, comment: Optional[str] = None, data_type: Optional[str] = None) -> None:
    lf = _get_langfuse()
    ctx = _run.get()
    if lf is None or ctx is None or ctx.trace_id is None:
        return
    lf.create_score(name=name, value=value, trace_id=ctx.trace_id, comment=comment, data_type=data_type)


def flush() -> None:
    lf = _langfuse
    if lf is not None:
        lf.flush()


# ---------------------------------------------------------------- classification / logging
def _classify(exc: BaseException) -> Dict[str, Any]:
    status = getattr(exc, "status_code", None)
    names = [c.__name__ for c in type(exc).__mro__]
    is_timeout = isinstance(exc, TimeoutError) or any("Timeout" in n for n in names)
    retryable = is_timeout or (isinstance(status, int) and (status in RETRYABLE_STATUS or 500 <= status < 600))
    return {"status_code": status, "timeout": is_timeout, "retryable": retryable, "type": type(exc).__name__}


def _backoff(attempt: int) -> float:
    s = get_settings()
    cap = min(s.llm_backoff_max_s, s.llm_backoff_base_s * (2 ** (attempt - 1)))
    return random.uniform(0, cap)  # full jitter


def _dump(obj: Any) -> Any:
    if obj is None or isinstance(obj, (str, int, float, bool)):
        return obj
    if hasattr(obj, "model_dump"):
        return obj.model_dump(mode="json", exclude_none=True)
    if isinstance(obj, dict):
        return {k: _dump(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [_dump(v) for v in obj]
    return repr(obj)


def _write_jsonl(record: Dict[str, Any]) -> None:
    s = get_settings()
    d = Path(s.experiments_dir)
    d.mkdir(parents=True, exist_ok=True)
    path = d / f"{datetime.now().strftime('%Y-%m-%d')}-{record['experiment']}.jsonl"
    with path.open("a", encoding="utf-8") as f:
        f.write(json.dumps(record, ensure_ascii=False, default=repr) + "\n")


def _usage_dict(usage: Any) -> Optional[Dict[str, int]]:
    if usage is None:
        return None
    u = _dump(usage)
    return {k: v for k, v in u.items() if isinstance(v, int)} if isinstance(u, dict) else None


def _chunk_text(content: Any) -> Optional[str]:
    """Answer text from a chunked message. Reasoning models (e.g. Mistral Large via mistral-large-latest) return
    [ThinkChunk, TextChunk, ...]: thinking is kept in the trace and JSONL output, never returned as the answer."""
    if not content:
        return None
    parts = []
    for ch in content:
        d = _dump(ch)
        if isinstance(d, dict) and d.get("type", "text") == "text" and isinstance(d.get("text"), str):
            parts.append(d["text"])
    return "".join(parts) or None


def _parse_response(kind: str, resp: Any) -> Dict[str, Any]:
    """Text, tool calls and stop reason from a chat or conversation response."""
    text, tool_calls, stop = None, [], None
    if kind == "chat":
        choice = resp.choices[0]
        stop = getattr(choice, "finish_reason", None)
        stop = getattr(stop, "value", stop)
        msg = choice.message
        content = getattr(msg, "content", None)
        text = content if isinstance(content, str) else _chunk_text(content)
        for tc in getattr(msg, "tool_calls", None) or []:
            args = tc.function.arguments
            tool_calls.append({"id": tc.id, "name": tc.function.name,
                               "arguments": args if isinstance(args, str) else json.dumps(args)})
    elif kind == "conversation":
        texts = []
        for entry in getattr(resp, "outputs", None) or []:
            etype = getattr(entry, "type", None)
            if etype == "function.call":
                args = entry.arguments
                tool_calls.append({"id": entry.tool_call_id, "name": entry.name,
                                   "arguments": args if isinstance(args, str) else json.dumps(args)})
            elif etype == "message.output":
                c = entry.content
                texts.append(c if isinstance(c, str) else "".join(getattr(ch, "text", "") or "" for ch in c))
        text = "\n".join(texts) if texts else None
        # The Conversations API returns no finish_reason; we derive it and say so.
        stop = "derived:function_call" if tool_calls else "derived:message_output"
    return {"text": text, "tool_calls": tool_calls, "stop_reason": stop}


# ---------------------------------------------------------------- the one call path
def _invoke(*, kind: str, name: str, model: str, params: Dict[str, Any], system: Optional[str],
            input: Any, call: Callable[[Any], Any], notes: Optional[str] = None) -> LLMResult:
    s = get_settings()
    ctx = _run.get()
    experiment = ctx.experiment if ctx else "adhoc"
    run_id = ctx.run_id if ctx else None
    max_attempts = 1 + max(0, s.llm_max_retries)
    lf_on = _get_langfuse() is not None
    last_exc: Optional[BaseException] = None
    for attempt in range(1, max_attempts + 1):
        call_no = next(ctx.calls) if ctx else None
        ts = datetime.now(timezone.utc).isoformat()
        meta = {"kind": kind, "attempt": attempt, "max_attempts": max_attempts, "run_id": run_id}
        with _observation(name=f"{name}" if attempt == 1 else f"{name} (retry {attempt - 1})",
                          as_type="generation", model=model, model_parameters=_lf_params(params),
                          input={"system": system, "input": input}, metadata=meta) as gen:
            t0 = time.perf_counter()
            resp, err = None, None
            try:
                resp = call(_get_client())
            except LLMError:
                raise
            except Exception as exc:  # classified below; never swallowed
                err = exc
            latency_ms = int((time.perf_counter() - t0) * 1000)
            rec = {"ts": ts, "experiment": experiment, "run": run_id, "call": call_no, "name": name,
                   "kind": kind, "attempt": attempt, "model": model, "params": params, "system": system,
                   "input": input, "latency_ms": latency_ms, "langfuse": lf_on,
                   "trace_id": ctx.trace_id if ctx else None}
            if err is None:
                parsed = _parse_response(kind, resp)
                usage = _usage_dict(getattr(resp, "usage", None))
                out = _dump(resp)
                resp_model = getattr(resp, "model", None) or _first_entry_model(resp) or model
                cost = estimate_cost_usd(resp_model, usage)
                gen.update(output=out, usage_details=_lf_usage(usage), model=resp_model, cost_details=cost,
                           metadata={**meta, "stop_reason": parsed["stop_reason"], "cost_source": COST_SOURCE})
                rec.update(output=out, stop_reason=parsed["stop_reason"], usage=usage, error=None,
                           cost_usd_estimate=cost["total"] if cost else None,
                           notes=notes if attempt == 1 else f"retry {attempt - 1}; {notes or ''}".strip("; "))
                rec["model"] = resp_model
                if ctx:
                    ctx.llm_calls.append({"span": name, "kind": kind, "attempt": attempt, "model": resp_model,
                                          "total_tokens": (usage or {}).get("total_tokens", 0),
                                          "cost_usd": cost["total"] if cost else 0.0, "latency_ms": latency_ms,
                                          "error": None})
                _write_jsonl(rec)
                return LLMResult(raw=resp, output=out, text=parsed["text"], tool_calls=parsed["tool_calls"],
                                 usage=usage, stop_reason=parsed["stop_reason"], latency_ms=latency_ms,
                                 model=resp_model, attempts=attempt,
                                 conversation_id=getattr(resp, "conversation_id", None))
            info = _classify(err)
            will_retry = info["retryable"] and attempt < max_attempts
            msg = str(err)[:2000]
            gen.update(level="ERROR", status_message=f"{info['type']}: {msg}",
                       metadata={**meta, "error": info, "will_retry": will_retry})
            rec.update(output=None, stop_reason=None, usage=None,
                       error={"type": info["type"], "status_code": info["status_code"], "message": msg},
                       notes=("retrying" if will_retry else "giving up") +
                             (" (timeout)" if info["timeout"] else "") +
                             ("" if info["retryable"] else " (not retryable)"))
            _write_jsonl(rec)
            if ctx:
                ctx.llm_calls.append({"span": name, "kind": kind, "attempt": attempt, "model": model, "total_tokens": 0,
                                      "cost_usd": 0.0, "latency_ms": latency_ms,
                                      "error": f"{info['type']}: {msg[:200]}"})
            last_exc = err
        if not will_retry:
            raise LLMError(f"{name}: {info['type']}: {msg}", status_code=info["status_code"],
                           retryable=info["retryable"], attempts=attempt, error_type=info["type"]) from err
        _sleep(_backoff(attempt))
    raise AssertionError("unreachable") from last_exc  # pragma: no cover


def _first_entry_model(resp: Any) -> Optional[str]:
    for e in getattr(resp, "outputs", None) or []:
        m = getattr(e, "model", None)
        if m:
            return m
    return None


def _lf_params(params: Dict[str, Any]) -> Dict[str, Any]:
    """Langfuse model_parameters must be scalars or lists of str."""
    out = {}
    for k, v in params.items():
        out[k] = v if isinstance(v, (str, int, float, bool)) or v is None else json.dumps(_dump(v))[:2000]
    return out


def _lf_usage(usage: Optional[Dict[str, int]]) -> Optional[Dict[str, int]]:
    if not usage:
        return None
    m = {"prompt_tokens": "input", "completion_tokens": "output", "total_tokens": "total"}
    return {m.get(k, k): v for k, v in usage.items()}


# ---------------------------------------------------------------- public call API
def chat(messages: List[Dict[str, Any]], *, name: str, model: Optional[str] = None, temperature: float = 0.0,
         response_format: Optional[Dict[str, Any]] = None, tools: Optional[List[Dict[str, Any]]] = None,
         max_tokens: Optional[int] = None, **extra: Any) -> LLMResult:
    """chat.complete. Temperature 0 by default (decisions are deterministic where the API allows)."""
    model = model or get_settings().model_orchestrator
    params = {"temperature": temperature, **({"max_tokens": max_tokens} if max_tokens else {}),
              **({"response_format": response_format} if response_format else {}),
              **({"tools": tools} if tools else {}), **extra}
    system = next((m.get("content") for m in messages if m.get("role") == "system"), None)
    return _invoke(kind="chat", name=name, model=model, params=params, system=system, input=messages,
                   call=lambda c: c.chat.complete(model=model, messages=messages, **params))


def create_agent(*, name: str, model: str, instructions: str, tools: List[Dict[str, Any]],
                 completion_args: Optional[Dict[str, Any]] = None, description: Optional[str] = None) -> Any:
    """beta.agents.create. Traced and logged like a call (no tokens are used). Returns the agent object."""
    params = {"tools": tools, "completion_args": completion_args or {}, "description": description}
    res = _invoke(kind="agent_create", name=f"create_agent:{name}", model=model, params=params,
                  system=instructions, input={"name": name},
                  call=lambda c: c.beta.agents.create(model=model, name=name, instructions=instructions,
                                                      tools=tools, completion_args=completion_args or {},
                                                      description=description))
    return res.raw


def conversation_start(*, inputs: Any, name: str, agent_id: Optional[str] = None, model: Optional[str] = None,
                       instructions: Optional[str] = None, tools: Optional[List[Dict[str, Any]]] = None,
                       model_hint: Optional[str] = None, completion_args: Optional[Dict[str, Any]] = None,
                       store: bool = True) -> LLMResult:
    """beta.conversations.start, with a stored agent (`agent_id`) or an inline agent (`model` + `instructions` +
    `tools`), for orgs that may not create stored agents. Function calls come back in .tool_calls."""
    if bool(agent_id) == bool(model):
        raise ValueError("conversation_start: give exactly one of agent_id (stored agent) or model (inline agent)")
    if agent_id:
        params: Dict[str, Any] = {"agent_id": agent_id}
        used_model = model_hint or get_settings().model_orchestrator
    else:
        params = {"model": model, "instructions": instructions, **({"tools": tools} if tools else {})}
        used_model = model
    params.update({"store": store, **({"completion_args": completion_args} if completion_args else {})})
    return _invoke(kind="conversation", name=name, model=used_model, params=params, system=instructions,
                   input=inputs, call=lambda c: c.beta.conversations.start(inputs=inputs, **params))


def conversation_append(*, conversation_id: str, inputs: Any, name: str, model_hint: Optional[str] = None,
                        completion_args: Optional[Dict[str, Any]] = None, store: bool = True) -> LLMResult:
    """beta.conversations.append: send function results or a follow-up message.

    Note: a retried append after a 5xx may duplicate entries server-side if the first attempt landed;
    the retry is visible in the trace and the JSONL.
    """
    model = model_hint or get_settings().model_orchestrator
    params = {"conversation_id": conversation_id, "store": store,
              **({"completion_args": completion_args} if completion_args else {})}
    return _invoke(kind="conversation", name=name, model=model, params=params, system=None, input=inputs,
                   call=lambda c: c.beta.conversations.append(inputs=inputs, **params))


def function_result(tool_call_id: str, result: Any) -> Dict[str, Any]:
    """A conversation input entry carrying one tool's JSON result back to the agent."""
    return {"type": "function.result", "tool_call_id": tool_call_id,
            "result": result if isinstance(result, str) else json.dumps(result, ensure_ascii=False, default=repr)}
