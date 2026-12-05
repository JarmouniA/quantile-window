"""Find-or-create the Mistral agent (Agents API) for one exact configuration; returns how to start a conversation.

- An env override id (e.g. MISTRAL_ORCHESTRATOR_AGENT_ID) wins.
- Otherwise a stored agent is created once per configuration and cached in `<experiments_dir>/agents.json` under a
  hash of (name, model, instructions, tools, completion_args): a changed prompt or tool list gets a new agent.
- If the org may not create stored agents (HTTP 403 on create, e.g. "Use Managed Agents instead"), the agent runs
  INLINE: the same model, instructions, tools and completion args are sent with `conversations.start`. The refused
  create stays visible in the trace and JSONL, and the fallback is cached so later runs don't retry it.

All Mistral calls go through llm.py.
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional

from fenetre import llm

FORBIDDEN = 403


@dataclass(frozen=True)
class AgentRef:
    agent_id: Optional[str] = None
    inline: Optional[Dict[str, Any]] = None  # model, instructions, tools, completion_args

    def start_kwargs(self) -> Dict[str, Any]:
        """Keyword arguments for llm.conversation_start."""
        return {"agent_id": self.agent_id} if self.agent_id else dict(self.inline or {})


def agent_key(name: str, model: str, instructions: str, tools: List[Dict[str, Any]],
              completion_args: Dict[str, Any]) -> str:
    blob = json.dumps([name, model, instructions, tools, completion_args], sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(blob.encode()).hexdigest()[:16]


def ensure_agent(*, name: str, model: str, instructions: str, tools: List[Dict[str, Any]],
                 completion_args: Dict[str, Any], description: str, cache_dir: str,
                 override_id: Optional[str] = None) -> AgentRef:
    if override_id:
        return AgentRef(agent_id=override_id)
    inline = AgentRef(inline={"model": model, "instructions": instructions, "tools": tools,
                              "completion_args": completion_args})
    key = agent_key(name, model, instructions, tools, completion_args)
    cache = Path(cache_dir) / "agents.json"
    data = json.loads(cache.read_text(encoding="utf-8")) if cache.is_file() else {}
    if key in data:
        return inline if data[key].get("inline") else AgentRef(agent_id=data[key]["agent_id"])
    try:
        agent = llm.create_agent(name=name, model=model, instructions=instructions, tools=tools,
                                 completion_args=completion_args, description=description)
        data[key] = {"agent_id": agent.id, "model": model, "name": name}
        ref = AgentRef(agent_id=agent.id)
    except llm.LLMError as e:
        if e.status_code != FORBIDDEN:
            raise
        data[key] = {"inline": True, "model": model, "name": name, "reason": str(e)[:300]}
        ref = inline
    cache.parent.mkdir(parents=True, exist_ok=True)
    cache.write_text(json.dumps(data, indent=2), encoding="utf-8")
    return ref
