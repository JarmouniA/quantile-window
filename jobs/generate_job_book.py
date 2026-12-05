"""Generate jobs/job_book.csv: SYNTHETIC short maintenance jobs for Occitanie. Deterministic (fixed seed).

    python jobs/generate_job_book.py            # rewrites jobs/job_book.csv
    python jobs/generate_job_book.py --out x.csv

Every job is invented and labelled `source = synthetic`: operators do not publish short-job schedules for regional assets.
Asset names are generic (no real plant), capacities are plausible orders of magnitude, not facts.

How the jobs are built:
- 25 jobs scheduled over the held-out weeks, 15 Oct - 4 Dec 2026, roughly one every two days, so every backtest origin
  has jobs in its 7-day horizon.
- `scheduled_start` is the planner's habit: a weekday, 10:00-12:00 Paris time.
- Durations are weighted toward 4-8 h, with a few 24 h jobs. `mw` = the asset's capacity (the whole asset is off).
- Flexibility: `earliest_start` = scheduled - 72 h, `latest_end` = scheduled + duration + 72 h.
- Mostly local units (Occitanie often exports, so local capacity, not imports, is the story), a few grid elements.
- One deliberate "habit cluster" (Tue 24 Nov, midday): three jobs placed by habit at the same time, two of them sharing a
  crew and a zone, so the habit plan breaks the runbook and the optimizer has something to fix. Labelled in `notes`.
"""
from __future__ import annotations

import argparse
import csv
import random
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

SEED = 20261205
N_JOBS = 25
FIRST_DAY, LAST_DAY = date(2026, 10, 15), date(2026, 12, 4)
PARIS = ZoneInfo("Europe/Paris")
FLEX_H = 72
OUT = Path(__file__).resolve().parent / "job_book.csv"
COLUMNS = ["job_id", "region", "asset", "asset_type", "corridor", "crew", "mw", "duration_h", "scheduled_start",
           "earliest_start", "latest_end", "notes", "source"]

# asset, asset_type, network zone ("corridor"), crew, capacity MW, what the job is, weight in the draw
ASSETS = [
    ("OCC-HYD-01", "local_unit", "pyrenees", "crew-pyrenees", 120.0, "hydro unit turbine inspection", 4),
    ("OCC-HYD-02", "local_unit", "pyrenees", "crew-pyrenees", 85.0, "hydro unit governor test", 3),
    ("OCC-HYD-03", "local_unit", "massif-central", "crew-massif", 150.0, "hydro unit generator check", 3),
    ("OCC-HYD-04", "local_unit", "massif-central", "crew-massif", 60.0, "hydro unit valve maintenance", 2),
    ("OCC-TH-01", "local_unit", "toulouse", "crew-toulouse", 110.0, "thermal unit burner maintenance", 3),
    ("OCC-BIO-01", "local_unit", "littoral", "crew-littoral", 35.0, "biomass unit boiler inspection", 2),
    ("OCC-WF-01", "local_unit", "littoral", "crew-littoral", 70.0, "wind farm substation work", 2),
    ("OCC-BAT-01", "local_unit", "littoral", "crew-littoral", 40.0, "battery inverter firmware update", 2),
    ("OCC-TR-225-01", "grid_element", "toulouse", "crew-toulouse", 200.0, "225 kV transformer oil sampling", 2),
    ("OCC-LN-225-02", "grid_element", "pyrenees", "crew-pyrenees", 250.0, "225 kV line insulator replacement", 2),
]
DURATIONS = [(2, 1), (3, 1), (4, 5), (5, 3), (6, 5), (8, 4), (12, 1), (24, 2)]  # hours, weight
CLUSTER_DAY = date(2026, 11, 24)
CLUSTER = [("OCC-HYD-01", 6), ("OCC-LN-225-02", 8), ("OCC-TH-01", 4)]  # asset, duration_h: placed by habit at 11:00


def _weekday(d: date) -> date:
    while d.weekday() >= 5:  # habit: weekdays only
        d += timedelta(days=1)
    return d


def _shift(t: datetime, hours: float) -> datetime:
    """Elapsed-time arithmetic (through UTC), so a clock change cannot add or remove an hour."""
    return (t.astimezone(timezone.utc) + timedelta(hours=hours)).astimezone(PARIS)


def _row(job_id: str, asset: tuple, start: datetime, duration_h: float, note: str) -> dict:
    name, atype, zone, crew, mw, what, _ = asset
    return {"job_id": job_id, "region": "occitanie", "asset": name, "asset_type": atype, "corridor": zone, "crew": crew,
            "mw": f"{mw:.1f}", "duration_h": f"{duration_h:g}", "scheduled_start": start.isoformat(),
            "earliest_start": _shift(start, -FLEX_H).isoformat(),
            "latest_end": _shift(start, duration_h + FLEX_H).isoformat(),
            "notes": f"synthetic: {what}{note}", "source": "synthetic"}


def generate() -> list:
    rng = random.Random(SEED)
    by_name = {a[0]: a for a in ASSETS}
    n_random = N_JOBS - len(CLUSTER)
    span = (LAST_DAY - FIRST_DAY).days
    jobs = []
    for i in range(n_random):
        day = _weekday(FIRST_DAY + timedelta(days=round(i * span / n_random) + rng.randint(0, 1)))
        if day > LAST_DAY or day == CLUSTER_DAY:
            day = _weekday(day - timedelta(days=3))
        asset = rng.choices(ASSETS, weights=[a[-1] for a in ASSETS])[0]
        dur = rng.choices([d for d, _ in DURATIONS], weights=[w for _, w in DURATIONS])[0]
        start = datetime(day.year, day.month, day.day, rng.choice([10, 11, 12]), tzinfo=PARIS)
        jobs.append((start, asset, dur, ""))
    for name, dur in CLUSTER:
        start = datetime(CLUSTER_DAY.year, CLUSTER_DAY.month, CLUSTER_DAY.day, 11, tzinfo=PARIS)
        jobs.append((start, by_name[name], dur, " (habit cluster: placed at the same time as two other jobs)"))
    jobs.sort(key=lambda j: (j[0], j[1][0]))
    return [_row(f"J{i:02d}", asset, start, dur, note) for i, (start, asset, dur, note) in enumerate(jobs, 1)]


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--out", type=Path, default=OUT)
    out = p.parse_args().out
    with out.open("w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=COLUMNS, lineterminator="\n")
        w.writeheader()
        w.writerows(generate())
    print(f"wrote {out}")


if __name__ == "__main__":
    main()
