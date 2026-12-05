"""The runbook, decided in code: parse each rule's "Broken when" line and apply it to the critic's rule facts.

    rules = parse(text)                      # [Rule(rule_id, text, condition)]
    flags = evaluate(rule, facts)            # [RunbookFlag], text names the job (or "plan") and the facts

Condition grammar (one connector per line): atoms joined by " and " or " or ", each atom one of
    `fact` = true | false | "text" | number        `fact` < | <= | > | >= number        `fact` is a non-empty list
"the plan's `fact`" reads a plan-level fact. A rule without a parsable condition is a prose rule: it is left to the
Mistral critic. An unknown (null) fact never breaks a rule.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Tuple

from fenetre.agents.schemas import RunbookFlag

RULE_ID = re.compile(r"\b(R\d+)\b")
_RULE_START = re.compile(r"^\s*(R\d+)\.\s*(.*)$")
_BROKEN = re.compile(r"Broken when\s+(.*?)\.?\s*$", re.I)
_ATOM = re.compile(r"^(?:the plan's\s+)?`(\w+)`\s*(is a non-empty list|<=|>=|=|<|>)\s*(.*)$")

Atom = Tuple[str, str, Any]


@dataclass
class Condition:
    connector: str  # "and" | "or"
    atoms: List[Atom]


@dataclass
class Rule:
    rule_id: str
    text: str
    condition: Optional[Condition]

    def facts(self) -> List[str]:
        return [a[0] for a in self.condition.atoms] if self.condition else []


def rule_ids(text: str) -> List[str]:
    return sorted(set(RULE_ID.findall(text)), key=lambda r: int(r[1:]))


def parse(text: str) -> List[Rule]:
    rules: List[Rule] = []
    for line in text.splitlines():
        m = _RULE_START.match(line)
        if m:
            rules.append(Rule(m.group(1), m.group(2).strip(), None))
        elif rules and line.strip():
            rules[-1].text += " " + line.strip()
    for r in rules:
        b = _BROKEN.search(r.text)
        r.condition = _condition(b.group(1)) if b else None
    return rules


def _condition(s: str) -> Optional[Condition]:
    connector = "or" if " or " in s else "and"
    if " or " in s and " and " in s:
        return None  # mixed connectors: leave to the LLM rather than guess precedence
    atoms = []
    for part in s.split(f" {connector} "):
        m = _ATOM.match(part.strip())
        if not m:
            return None
        fact, op, raw = m.groups()
        if op == "is a non-empty list":
            atoms.append((fact, op, None))
            continue
        value = _value(raw.strip())
        if value is _BAD:
            return None
        atoms.append((fact, op, value))
    return Condition(connector, atoms)


_BAD = object()


def _value(raw: str) -> Any:
    if raw in ("true", "false"):
        return raw == "true"
    if len(raw) >= 2 and raw[0] == raw[-1] == '"':
        return raw[1:-1]
    try:
        return float(raw)
    except ValueError:
        return _BAD


def _atom(fact_value: Any, op: str, value: Any) -> Optional[bool]:
    """True/False, or None when the fact is unknown."""
    if fact_value is None:
        return None
    if op == "is a non-empty list":
        return isinstance(fact_value, list) and len(fact_value) > 0
    if op == "=":
        return fact_value == value
    if isinstance(fact_value, bool) or not isinstance(fact_value, (int, float)):
        return None
    return {"<": fact_value < value, "<=": fact_value <= value, ">": fact_value > value, ">=": fact_value >= value}[op]


def _broken(cond: Condition, facts: Dict[str, Any]) -> bool:
    results = [_atom(facts.get(f), op, v) for f, op, v in cond.atoms]
    return all(r is True for r in results) if cond.connector == "and" else any(r is True for r in results)


def _flag(rule: Rule, target: str, facts: Dict[str, Any]) -> RunbookFlag:
    shown = ", ".join(f"{f} = {facts.get(f)!r}" for f in dict.fromkeys(rule.facts()))
    return RunbookFlag(rule_id=rule.rule_id, text=f"{target}: {shown}, which breaks {rule.rule_id}")


def evaluate(rule: Rule, facts: Dict[str, Any]) -> List[RunbookFlag]:
    """Flags for one rule over the chosen plan's facts (from critic.rule_facts)."""
    if rule.condition is None:
        return []
    plan_level = [k for k in facts if k != "assignments"]
    if all(f in plan_level for f in rule.facts()):
        return [_flag(rule, "plan", facts)] if _broken(rule.condition, facts) else []
    return [_flag(rule, job["job_id"], job) for job in facts.get("assignments") or [] if _broken(rule.condition, job)]
