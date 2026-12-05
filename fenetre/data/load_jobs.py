"""Load synthetic Occitanie maintenance job book into ClickHouse Cloud (`fenetre_occitanie.jobs`)."""

from __future__ import annotations

import pandas as pd

from ..config import JOBS_DIR, REGION_DEFAULT
from ..db import command, insert_df, query_df, tbl


def load_jobs_from_csv() -> int:
    path = JOBS_DIR / "job_book.csv"
    df = pd.read_csv(path)
    for col in ("scheduled_start", "earliest_start", "latest_end"):
        # the book carries Paris offsets (+01:00/+02:00 across the clock change); the table stores naive UTC
        df[col] = pd.to_datetime(df[col], utc=True).dt.tz_localize(None)
    df["mw"] = df["mw"].astype(float)
    df["duration_h"] = df["duration_h"].astype(float).round().astype(int)

    # tables created before the job book had zones: add the column the critic's R2 (one job per zone) needs
    command(f"ALTER TABLE {tbl('jobs')} ADD COLUMN IF NOT EXISTS corridor LowCardinality(String) AFTER asset_type")
    command(f"TRUNCATE TABLE {tbl('jobs')}")
    insert_df(tbl("jobs"), df)
    return int(len(df))


def read_jobs(region: str = REGION_DEFAULT) -> list[dict]:
    df, _ = query_df(
        f"""
        SELECT job_id, region, asset, asset_type, corridor, mw, duration_h,
               scheduled_start, earliest_start, latest_end, crew, notes, source
        FROM {tbl('jobs')}
        WHERE lower(region) = lower(%(r)s)
        ORDER BY scheduled_start ASC
        """,
        {"r": region},
        label="clickhouse:read_jobs",
        note=f"Occitanie job book ({region})",
    )
    out = []
    for _, r in df.iterrows():
        out.append(
            {
                "job_id": str(r["job_id"]),
                "region": str(r["region"]),
                "asset": str(r["asset"]),
                "asset_type": str(r["asset_type"]),
                "corridor": str(r["corridor"]),
                "mw": float(r["mw"]),
                "duration_h": int(r["duration_h"]),
                "scheduled_start": str(r["scheduled_start"])[:19],
                "earliest_start": str(r["earliest_start"])[:19],
                "latest_end": str(r["latest_end"])[:19],
                "crew": str(r["crew"]),
                "notes": str(r["notes"]),
                "source": str(r["source"]),
            }
        )
    return out


def read_runbook() -> str:
    """The runbook the critic checks (jobs/runbook.md)."""
    return (JOBS_DIR / "runbook.md").read_text(encoding="utf-8")


if __name__ == "__main__":
    n = load_jobs_from_csv()
    print(f"Loaded {n} Occitanie maintenance jobs into {tbl('jobs')}.")
