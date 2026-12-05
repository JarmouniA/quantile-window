"""ClickHouse Cloud client and instrumented SQL helpers for Fenêtre on Occitanie."""

from __future__ import annotations

import contextvars
import time
from typing import Any, Callable

import clickhouse_connect
import pandas as pd

from .config import DATABASE, clickhouse_settings

SqlEmitFn = Callable[[dict[str, Any]], None]
_SQL_EMIT_VAR: contextvars.ContextVar[SqlEmitFn | None] = contextvars.ContextVar("_fenetre_sql_emit", default=None)
_SQL_LOG_VAR: contextvars.ContextVar[list[dict[str, Any]] | None] = contextvars.ContextVar("_fenetre_sql_log", default=None)


def get_client():
    cfg = clickhouse_settings()
    return clickhouse_connect.get_client(
        host=cfg["host"],
        port=cfg["port"],
        username=cfg["username"],
        password=cfg["password"],
        secure=cfg["secure"],
        send_receive_timeout=180,
    )


def query_df(
    sql: str,
    params: dict[str, Any] | None = None,
    label: str = "clickhouse-sql",
    note: str = "",
) -> tuple[pd.DataFrame, dict[str, Any]]:
    clean_sql = "\n".join(line.rstrip() for line in sql.strip().splitlines())
    t0 = time.perf_counter()
    client = get_client()
    try:
        df = client.query_df(clean_sql, parameters=params or {})
    finally:
        client.close()
    ms = round((time.perf_counter() - t0) * 1000.0, 1)
    meta = {
        "tool": label,
        "sql": clean_sql,
        "duration_ms": ms,
        "row_count": int(len(df)),
        "note": note or f"{len(df)} rows",
    }
    log_list = _SQL_LOG_VAR.get()
    if log_list is not None:
        log_list.append(meta)
    emitter = _SQL_EMIT_VAR.get()
    if emitter is not None:
        emitter(meta)
    return df, meta


def command(sql: str, params: dict[str, Any] | None = None) -> Any:
    client = get_client()
    try:
        return client.command(sql, parameters=params or {})
    finally:
        client.close()


def insert_df(table: str, df: pd.DataFrame) -> None:
    if df.empty:
        return
    client = get_client()
    try:
        client.insert_df(table, df)
    finally:
        client.close()


def tbl(name: str) -> str:
    return f"{DATABASE}.{name}"
