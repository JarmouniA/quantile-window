-- Fenêtre on Occitanie — ClickHouse Cloud Schema

CREATE DATABASE IF NOT EXISTS fenetre_occitanie;

CREATE TABLE IF NOT EXISTS fenetre_occitanie.snapshots (
    file_name String,
    source LowCardinality(String),
    sha256 String,
    rows_loaded UInt64,
    downloaded_at DateTime
)
ENGINE = MergeTree()
ORDER BY (downloaded_at, file_name);

CREATE TABLE IF NOT EXISTS fenetre_occitanie.raw_eco2mix (
    region LowCardinality(String),
    ts_utc DateTime,
    consumption Float64,
    wind Float64,
    solar Float64,
    thermal Float64,
    nuclear Float64,
    hydro Float64,
    pumping Float64,
    bioenergy Float64,
    exchanges Float64,
    source LowCardinality(String),
    snapshot_hash String
)
ENGINE = MergeTree()
ORDER BY (region, ts_utc, source);

-- Hourly cleaned residual load table + view (absorbs spring duplicates via mean,
-- deduplicates 31 Aug seam favoring cons_def, and flags autumn DST filled hours)
CREATE TABLE IF NOT EXISTS fenetre_occitanie.residual_hourly_data (
    region LowCardinality(String),
    ts_utc DateTime,
    consumption Float64,
    wind Float64,
    solar Float64,
    nuclear Float64,
    exchanges Float64,
    residual_load Float64,
    source LowCardinality(String),
    is_filled UInt8
)
ENGINE = MergeTree()
ORDER BY (region, ts_utc);

CREATE OR REPLACE VIEW fenetre_occitanie.residual_hourly AS
SELECT
    region,
    ts_utc,
    consumption,
    wind,
    solar,
    nuclear,
    exchanges,
    residual_load,
    source,
    is_filled
FROM fenetre_occitanie.residual_hourly_data;

CREATE TABLE IF NOT EXISTS fenetre_occitanie.jobs (
    job_id String,
    region LowCardinality(String),
    asset String,
    asset_type LowCardinality(String),
    corridor LowCardinality(String),
    mw Float64,
    duration_h UInt16,
    scheduled_start DateTime,
    earliest_start DateTime,
    latest_end DateTime,
    crew LowCardinality(String),
    notes String,
    source LowCardinality(String)
)
ENGINE = MergeTree()
ORDER BY (region, scheduled_start, job_id);

CREATE TABLE IF NOT EXISTS fenetre_occitanie.forecasts (
    forecast_id String,
    run_id String,
    region LowCardinality(String),
    series LowCardinality(String),
    origin DateTime,
    horizon_h UInt16,
    target_ts DateTime,
    q10 Float64,
    q50 Float64,
    q90 Float64,
    model LowCardinality(String),
    model_size LowCardinality(String),
    context_h UInt32,
    latency_ms Float32,
    created_at DateTime
)
ENGINE = MergeTree()
ORDER BY (region, series, origin, forecast_id, target_ts);

CREATE TABLE IF NOT EXISTS fenetre_occitanie.margin_index (
    run_id String,
    forecast_id String,
    origin DateTime,
    ts_utc DateTime,
    supply_assumed Float64,
    residual_q50 Float64,
    residual_q90 Float64,
    jobs_mw Float64,
    margin_q10 Float64,
    margin_q50 Float64
)
ENGINE = MergeTree()
ORDER BY (run_id, ts_utc);

-- Append-only proposals table (status changes insert a new versioned row)
CREATE TABLE IF NOT EXISTS fenetre_occitanie.proposals (
    proposal_id String,
    run_id String,
    forecast_ids Array(String),
    plan_id String,
    job_id String,
    region LowCardinality(String),
    asset String,
    mw Float64,
    duration_h UInt16,
    action LowCardinality(String),
    original_start DateTime,
    window_start DateTime,
    window_end DateTime,
    margin_q10_mw Float64,
    margin_q50_mw Float64,
    peak_q50_mw Float64,
    peak_q90_mw Float64,
    numbers_used_json String,
    reasoning String,
    critic_pass UInt8,
    critic_summary String,
    status LowCardinality(String),
    approver String,
    approval_reason String,
    approved_at DateTime,
    trace_id String,
    trace_url String,
    cost_usd Float64,
    created_at DateTime
)
ENGINE = MergeTree()
ORDER BY (created_at, proposal_id);

CREATE TABLE IF NOT EXISTS fenetre_occitanie.actions (
    action_id String,
    proposal_id String,
    kind LowCardinality(String),
    payload String,
    file_path String,
    dry_run UInt8,
    created_at DateTime
)
ENGINE = MergeTree()
ORDER BY (created_at, action_id);

CREATE TABLE IF NOT EXISTS fenetre_occitanie.eval_scores (
    run_id String,
    metric LowCardinality(String),
    value Float64,
    method LowCardinality(String),
    region LowCardinality(String),
    notes String,
    created_at DateTime
)
ENGINE = MergeTree()
ORDER BY (created_at, run_id, metric);

CREATE TABLE IF NOT EXISTS fenetre_occitanie.agent_outputs (
    run_id String,
    created_at DateTime,
    trace_id String,
    trigger_summary String,
    orchestrator_model LowCardinality(String),
    critic_model LowCardinality(String),
    agents_invoked Array(String),
    critic_pass UInt8,
    critic_loops UInt8,
    proposal_id String,
    total_tokens UInt32,
    cost_usd Float64,
    latency_ms Float32,
    output_json String
)
ENGINE = MergeTree()
ORDER BY (created_at, run_id);
