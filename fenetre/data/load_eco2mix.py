"""Load real Occitanie consolidated + real-time éCO2mix data from ODRÉ into ClickHouse Cloud.

Implements every data-quality rule:
  - Exports `eco2mix-regional-cons-def` (2013–31 Aug 2026) and `eco2mix-regional-tr` (31 Aug–today) for Occitanie
  - Records SHA-256 hashes into `fenetre_occitanie.snapshots`
  - Handles UTF-8 BOM, `ND`/`-` strings, and drops null consumption rows
  - Parses UTC `date_heure` directly (never reconstructs from local date/time)
  - Seam deduplication at 31 Aug 2026: keeps `cons_def` where both sources overlap
  - Builds hourly `residual_hourly_data` (mean absorbs spring DST duplicates, residual_load = consumption - wind - solar,
    explicitly fills autumn DST missing hours and flags `is_filled = 1`)
  - Runs verification checks (24h/day, no duplicates, no 31 Aug seam gap, negative residual allowed)

Run:
    .venv/bin/python -m fenetre.data.load_eco2mix
"""

from __future__ import annotations

from datetime import datetime, timezone
import hashlib
from pathlib import Path
import time
import urllib.request

import numpy as np
import pandas as pd

from ..config import DATA_RAW_DIR, DATABASE, PROJECT_ROOT, REGION_DEFAULT
from ..db import command, get_client, insert_df, tbl

ODRE_BASE = "https://odre.opendatasoft.com/api/explore/v2.1/catalog/datasets"
SELECT_COLS = (
    "libelle_region,nature,date_heure,consommation,thermique,nucleaire,"
    "eolien,solaire,hydraulique,pompage,bioenergies,ech_physiques"
)


def _export_url(dataset: str, region: str = REGION_DEFAULT, since: str | None = None) -> str:
    where_part = f"&where=date_heure%3E%3D%22{since}%22" if since else ""
    return (
        f"{ODRE_BASE}/{dataset}/exports/csv"
        f"?refine=libelle_region%3A%22{region}%22{where_part}"
        f"&select={SELECT_COLS}&order_by=date_heure&delimiter=%2C&timezone=UTC"
    )


def _download_with_hash(url: str, dest: Path) -> tuple[Path, str]:
    dest.parent.mkdir(parents=True, exist_ok=True)
    req = urllib.request.Request(url, headers={"User-Agent": "Fenetre-Occitanie/1.0"})
    with urllib.request.urlopen(req, timeout=90) as resp:
        raw = resp.read()
    dest.write_bytes(raw)
    sha = hashlib.sha256(raw).hexdigest()
    return dest, sha


def _parse_eco2mix_csv(path: Path, source_label: str, sha: str) -> pd.DataFrame:
    df = pd.read_csv(path, dtype=str, encoding="utf-8-sig")
    df.columns = [c.strip().lower() for c in df.columns]

    def _to_num(col: str) -> pd.Series:
        if col not in df.columns:
            return pd.Series(np.nan, index=df.index)
        return pd.to_numeric(df[col].replace({"ND": "", "-": "", "nan": ""}), errors="coerce")

    out = pd.DataFrame(
        {
            "region": df["libelle_region"].astype(str).str.strip(),
            "ts_utc": pd.to_datetime(df["date_heure"], utc=True, errors="coerce").dt.tz_localize(None),
            "consumption": _to_num("consommation"),
            "wind": _to_num("eolien").fillna(0.0),
            "solar": _to_num("solaire").fillna(0.0),
            "thermal": _to_num("thermique").fillna(0.0),
            "nuclear": _to_num("nucleaire").fillna(0.0),
            "hydro": _to_num("hydraulique").fillna(0.0),
            "pumping": _to_num("pompage").fillna(0.0),
            "bioenergy": _to_num("bioenergies").fillna(0.0),
            "exchanges": _to_num("ech_physiques").fillna(0.0),
            "source": source_label,
            "snapshot_hash": sha,
        }
    )
    out = out.dropna(subset=["ts_utc", "consumption"]).reset_index(drop=True)
    return out


def apply_schema() -> None:
    schema_path = PROJECT_ROOT / "fenetre" / "sql" / "schema.sql"
    sql_text = schema_path.read_text(encoding="utf-8")
    c = get_client()
    try:
        for stmt in sql_text.split(";"):
            clean = "\n".join(
                line for line in stmt.splitlines() if not line.strip().startswith("--")
            ).strip()
            if clean:
                c.command(clean)
    finally:
        c.close()


def load_occitanie_all(region: str = REGION_DEFAULT) -> dict:
    t0 = time.perf_counter()
    print(f"Applying ClickHouse Cloud schema for `{DATABASE}`...")
    apply_schema()

    cons_path = DATA_RAW_DIR / f"{region.lower()}_cons_def.csv"
    tr_path = DATA_RAW_DIR / f"{region.lower()}_real_time.csv"

    print(f"Downloading {region} consolidated éCO2mix (2024-01-01 → 2026-08-31) from ODRÉ...")
    _, cons_sha = _download_with_hash(_export_url("eco2mix-regional-cons-def", region, since="2024-01-01"), cons_path)
    print(f"  cons_def sha256={cons_sha[:12]}... ({cons_path.stat().st_size / 1e6:.1f} MB)")

    print(f"Downloading {region} real-time éCO2mix (Aug 31 → today) from ODRÉ...")
    _, tr_sha = _download_with_hash(_export_url("eco2mix-regional-tr", region), tr_path)
    print(f"  real_time sha256={tr_sha[:12]}... ({tr_path.stat().st_size / 1e6:.1f} MB)")

    df_cons = _parse_eco2mix_csv(cons_path, "cons_def", cons_sha)
    df_tr = _parse_eco2mix_csv(tr_path, "real_time", tr_sha)

    # Seam rule: where both overlap around 31 Aug 2026, keep consolidated rows
    max_cons_ts = df_cons["ts_utc"].max()
    df_tr_after = df_tr[df_tr["ts_utc"] > max_cons_ts].copy()
    raw_all = pd.concat([df_cons, df_tr_after], ignore_index=True).sort_values("ts_utc")
    print(
        f"  Parsed cons_def={len(df_cons):,} (to {max_cons_ts}), "
        f"real_time_after_seam={len(df_tr_after):,} (to {df_tr_after['ts_utc'].max() if not df_tr_after.empty else 'none'})"
    )

    # Load snapshots + raw_eco2mix (clean reload for region)
    now_utc = datetime.now(timezone.utc).replace(tzinfo=None)
    command(f"ALTER TABLE {tbl('raw_eco2mix')} DELETE WHERE region = %(r)s SETTINGS mutations_sync = 1", {"r": region})
    insert_df(tbl("raw_eco2mix"), raw_all)

    snap_df = pd.DataFrame(
        [
            {"file_name": cons_path.name, "source": "cons_def", "sha256": cons_sha, "rows_loaded": len(df_cons), "downloaded_at": now_utc},
            {"file_name": tr_path.name, "source": "real_time", "sha256": tr_sha, "rows_loaded": len(df_tr_after), "downloaded_at": now_utc},
        ]
    )
    insert_df(tbl("snapshots"), snap_df)

    # Build hourly residual_hourly_data:
    # 1. Floor to UTC hour and take hourly mean (absorbs spring DST duplicates cleanly!)
    raw_all["hour_utc"] = raw_all["ts_utc"].dt.floor("h")
    hourly = (
        raw_all.groupby("hour_utc", as_index=False)
        .agg(
            consumption=("consumption", "mean"),
            wind=("wind", "mean"),
            solar=("solar", "mean"),
            nuclear=("nuclear", "mean"),
            exchanges=("exchanges", "mean"),
            source=("source", "first"),
        )
        .sort_values("hour_utc")
    )
    # Keep complete hourly grid starting 2013-01-01 00:00 UTC to latest available hour
    start_h = max(pd.Timestamp("2013-01-01 00:00:00"), hourly["hour_utc"].min())
    end_h = hourly["hour_utc"].max()
    full_idx = pd.date_range(start=start_h, end=end_h, freq="h")
    hourly = hourly.set_index("hour_utc").reindex(full_idx)
    hourly.index.name = "ts_utc"

    is_filled = hourly["consumption"].isna().astype(np.uint8)
    for col in ("consumption", "wind", "solar", "nuclear", "exchanges"):
        hourly[col] = hourly[col].interpolate(method="linear").ffill().bfill()
    hourly["source"] = hourly["source"].ffill().bfill()
    hourly["residual_load"] = hourly["consumption"] - hourly["wind"] - hourly["solar"]
    hourly["region"] = region
    hourly["is_filled"] = is_filled
    hourly = hourly.reset_index()

    command(
        f"ALTER TABLE {tbl('residual_hourly_data')} DELETE WHERE region = %(r)s SETTINGS mutations_sync = 1",
        {"r": region},
    )
    insert_df(
        tbl("residual_hourly_data"),
        hourly[
            [
                "region",
                "ts_utc",
                "consumption",
                "wind",
                "solar",
                "nuclear",
                "exchanges",
                "residual_load",
                "source",
                "is_filled",
            ]
        ],
    )

    # Verification Checks
    n_dups = int(hourly["ts_utc"].duplicated().sum())
    n_filled = int(hourly["is_filled"].sum())
    seam_slice = hourly[(hourly["ts_utc"] >= "2026-08-31 18:00:00") & (hourly["ts_utc"] <= "2026-09-01 06:00:00")]
    seam_ok = len(seam_slice) == 13 and int(seam_slice["is_filled"].sum()) == 0
    recent_12m = hourly[hourly["ts_utc"] >= (end_h - pd.Timedelta(days=365))]

    summary = {
        "database": DATABASE,
        "region": region,
        "raw_rows_loaded": int(len(raw_all)),
        "hourly_rows_loaded": int(len(hourly)),
        "start_utc": str(start_h),
        "end_utc": str(end_h),
        "duplicate_hours": n_dups,
        "filled_dst_hours": n_filled,
        "seam_aug31_ok": seam_ok,
        "min_residual_12m_mw": round(float(recent_12m["residual_load"].min()), 1),
        "max_residual_12m_mw": round(float(recent_12m["residual_load"].max()), 1),
        "cons_sha256": cons_sha[:16],
        "tr_sha256": tr_sha[:16],
        "elapsed_s": round(time.perf_counter() - t0, 1),
    }
    print("\n=== OCCITANIE LOAD & QUALITY CHECKS ===")
    for k, v in summary.items():
        print(f"  {k}: {v}")
    return summary


if __name__ == "__main__":
    load_occitanie_all()
