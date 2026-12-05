"""THE ONLY Mistral SDK entry point in Fenêtre.

Every Mistral LLM call goes through `call_mistral(...)`:
  - Opens a Langfuse generation under the active trace (model, params, input, output, usage, USD cost, latency, error)
  - Safely parses Mistral Large 4 ThinkChunk/TextChunk lists into clean strings
  - Retries ONLY transient 429 / 5xx / timeout errors with exponential backoff + jitter
  - Appends one JSONL audit line per call into `experiments/llm_calls.jsonl`

Verify rule compliance:
    grep -rn "Mistral(" fenetre | grep -v llm.py   # must be empty!
"""

from __future__ import annotations

import contextvars
from datetime import datetime, timezone
import json
import random
import time
from typing import Any

from langfuse import get_client, observe
from mistralai.client import Mistral

from .config import EXPERIMENTS_DIR, langfuse_configured, llm_provider, mistral_api_key

_RUN_COST_VAR: contextvars.ContextVar[dict[str, Any] | None] = contextvars.ContextVar("_fenetre_cost", default=None)

# Estimated USD per 1M tokens (input, output) — Mistral official API pricing
PRICING_PER_1M_USD: list[tuple[str, float, float]] = [
    ("mistral-large", 2.00, 6.00),
    ("mistral-medium", 0.40, 2.00),
    ("mistral-small", 0.10, 0.30),
    ("ministral", 0.10, 0.10),
]


def estimate_cost_usd(model: str, in_tok: int, out_tok: int) -> tuple[float, float, float]:
    m = (model or "").lower()
    ir, orate = 2.00, 6.00
    for prefix, i_r, o_r in PRICING_PER_1M_USD:
        if prefix in m:
            ir, orate = i_r, o_r
            break
    ic = round((in_tok / 1_000_000.0) * ir, 6)
    oc = round((out_tok / 1_000_000.0) * orate, 6)
    return ic, oc, round(ic + oc, 6)


def extract_text_content(raw_content: Any) -> str:
    """Safely extract clean text from Mistral Large 4 / SDK v3 str or list[ThinkChunk|TextChunk]."""
    if raw_content is None:
        return ""
    if isinstance(raw_content, str):
        return raw_content
    if isinstance(raw_content, list):
        texts: list[str] = []
        for chunk in raw_content:
            if isinstance(chunk, str):
                texts.append(chunk)
                continue
            ctype = (getattr(chunk, "type", None) or (chunk.get("type") if isinstance(chunk, dict) else "") or "").lower()
            if ctype in {"thinking", "think", "reasoning"}:
                continue
            txt = getattr(chunk, "text", None) if not isinstance(chunk, dict) else chunk.get("text")
            if isinstance(txt, str) and txt.strip():
                texts.append(txt)
        return "\n".join(texts).strip()
    return str(raw_content)


def _append_experiment_jsonl(record: dict[str, Any]) -> None:
    try:
        EXPERIMENTS_DIR.mkdir(parents=True, exist_ok=True)
        path = EXPERIMENTS_DIR / "llm_calls.jsonl"
        with path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(record, default=str) + "\n")
    except Exception:
        pass


def _is_retryable(exc: Exception) -> bool:
    s = str(exc).lower()
    return any(tok in s for tok in ("429", "500", "502", "503", "504", "timeout", "timed out", "temporarily"))


@observe(name="mistral-llm-generation", as_type="generation")
def call_mistral(
    *,
    span_name: str,
    model: str,
    messages: list[dict[str, Any]],
    temperature: float = 0.0,
    max_tokens: int = 1600,
    response_format: dict[str, Any] | None = None,
    max_retries: int = 2,
) -> dict[str, Any]:
    """Single audited Mistral generation wrapper with Langfuse cost/tokens + experiments JSONL."""
    if llm_provider() != "mistral" or not mistral_api_key():
        raise RuntimeError("MISTRAL_API_KEY is required and LLM_PROVIDER must be 'mistral'.")

    client = Mistral(api_key=mistral_api_key())
    last_err: Exception | None = None

    for attempt in range(1, max_retries + 2):
        t0 = time.perf_counter()
        try:
            kwargs: dict[str, Any] = {
                "model": model,
                "messages": messages,
                "temperature": temperature,
                "max_tokens": max_tokens,
            }
            if response_format:
                kwargs["response_format"] = response_format

            resp = client.chat.complete(**kwargs)
            dur_ms = round((time.perf_counter() - t0) * 1000.0, 1)
            msg = resp.choices[0].message
            text = extract_text_content(msg.content)
            stop_reason = str(getattr(resp.choices[0], "finish_reason", "stop"))
            in_tok = int(getattr(resp.usage, "prompt_tokens", 0) or 0) if getattr(resp, "usage", None) else 0
            out_tok = int(getattr(resp.usage, "completion_tokens", 0) or 0) if getattr(resp, "usage", None) else 0
            used_model = resp.model or model
            ic, oc, tot_c = estimate_cost_usd(used_model, in_tok, out_tok)

            bucket = _RUN_COST_VAR.get()
            if bucket is not None:
                bucket["input_tokens"] = bucket.get("input_tokens", 0) + in_tok
                bucket["output_tokens"] = bucket.get("output_tokens", 0) + out_tok
                bucket["total_tokens"] = bucket.get("total_tokens", 0) + in_tok + out_tok
                bucket["cost_usd"] = round(bucket.get("cost_usd", 0.0) + tot_c, 6)
                bucket.setdefault("calls", []).append(
                    {
                        "span": span_name,
                        "model": used_model,
                        "tokens": in_tok + out_tok,
                        "cost_usd": tot_c,
                        "latency_ms": dur_ms,
                    }
                )

            if langfuse_configured():
                try:
                    get_client().update_current_generation(
                        name=span_name,
                        model=used_model,
                        model_parameters={"temperature": temperature, "max_tokens": max_tokens},
                        input=messages,
                        output=text,
                        usage_details={"input": in_tok, "output": out_tok},
                        cost_details={"input": ic, "output": oc, "total": tot_c},
                        metadata={"stop_reason": stop_reason, "attempt": attempt, "cost_source": "mistral-api-list-estimate"},
                    )
                except Exception:
                    pass

            _append_experiment_jsonl(
                {
                    "ts": datetime.now(timezone.utc).isoformat(),
                    "span": span_name,
                    "model": used_model,
                    "attempt": attempt,
                    "temperature": temperature,
                    "input_tokens": in_tok,
                    "output_tokens": out_tok,
                    "cost_usd": tot_c,
                    "latency_ms": dur_ms,
                    "stop_reason": stop_reason,
                    "error": None,
                    "output_preview": text[:400],
                }
            )
            return {
                "text": text,
                "model": used_model,
                "input_tokens": in_tok,
                "output_tokens": out_tok,
                "cost_usd": tot_c,
                "latency_ms": dur_ms,
                "stop_reason": stop_reason,
            }
        except Exception as exc:
            dur_ms = round((time.perf_counter() - t0) * 1000.0, 1)
            last_err = exc
            _append_experiment_jsonl(
                {
                    "ts": datetime.now(timezone.utc).isoformat(),
                    "span": span_name,
                    "model": model,
                    "attempt": attempt,
                    "latency_ms": dur_ms,
                    "error": str(exc),
                }
            )
            if attempt <= max_retries and _is_retryable(exc):
                time.sleep(0.8 * attempt + random.uniform(0.1, 0.4))
                continue
            raise last_err

    raise last_err or RuntimeError("Unexpected Mistral call failure")
