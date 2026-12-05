"""Time-span helpers shared by the critic's facts and the stub optimizer (the optimizer uses them too), so a
plan and its check agree on what "overlap" and "clash" mean."""
from __future__ import annotations

from datetime import datetime
from typing import Any, Dict, Iterable, List, Optional, Tuple

CLASH_KEYS = ("asset", "corridor", "crew")  # one job at a time per asset, per zone, per crew


def parse_time(v: Any) -> Optional[datetime]:
    try:
        return datetime.fromisoformat(v) if isinstance(v, str) and v else None
    except ValueError:
        return None


def overlap(a0: datetime, a1: datetime, b0: datetime, b1: datetime) -> bool:
    """Half-open spans [a0, a1) and [b0, b1) share time."""
    return a0 < b1 and b0 < a1


def same_key_overlaps(job: Dict[str, Any], start: datetime, end: datetime, key: str,
                      others: Iterable[Tuple[Dict[str, Any], datetime, datetime]]) -> List[str]:
    """Job ids of `others` sharing `job[key]` whose span overlaps [start, end)."""
    value = job.get(key)
    return sorted(o["job_id"] for o, o0, o1 in others
                  if value and o.get("job_id") != job.get("job_id") and o.get(key) == value and overlap(start, end, o0, o1))


def clashes(job: Dict[str, Any], start: datetime, end: datetime,
            others: Iterable[Tuple[Dict[str, Any], datetime, datetime]]) -> bool:
    others = list(others)
    return any(same_key_overlaps(job, start, end, k, others) for k in CLASH_KEYS)


def max_concurrent(spans: List[Tuple[datetime, datetime]]) -> int:
    events = sorted([(s, 1) for s, _ in spans] + [(e, -1) for _, e in spans])  # an end sorts before a start at the same time
    best = cur = 0
    for _, d in events:
        cur += d
        best = max(best, cur)
    return best
