# Fenêtre on Occitanie — Held-Out Backtest Protocol (`BACKTEST.md`)

Pre-registered evaluation protocol:

- **Region & Target:** Occitanie (`FR-76`), hourly `residual_load = consumption - wind - solar` (MW).
- **Holdout Window:** Strictly post–Timestral release origins starting **2026-10-15 00:00 UTC** through the latest full 168-hour window before **2026-12-05** (provisional ODRÉ real-time data joined cleanly at the 2026-08-31 21:30 UTC seam).
- **Forecast Metrics (No MAPE):** Pinball loss at `q10`, `q50`, `q90` (MW), empirical `q10–q90` coverage (nominal 80%), and MAE (MW). Percentage errors are intentionally omitted because Occitanie residual load crosses zero (12-month min `-592.5 MW`).
- **Baseline to Beat:** **Calendar 8-Week Rule** (weekday × hour mean & empirical `q10/q90` over the preceding 8 weeks), plus Calendar 52-Week, Seasonal-Naive (`t - 168h`), and Perfect-Hindsight Oracle ceiling.
- **Decision Replay:** All 6 policies (`Timestral q90`, `Timestral q50`, `Calendar 8w`, `Calendar 52w`, `Seasonal-Naive`, `Oracle`) pass through the exact same deterministic max-min `margin_q10` optimizer. Metrics: realized peak residual load (MW), mean regret vs. Oracle (MW), and MWh placed in the tightest decile.
- **Expected Failure Modes:** Sudden unforecasted Mediterranean wind shifts or cloud fronts over Occitanie solar farms when running calendar-only (no weather covariates), surfaced transparently in the **Honesty About the Misses** table.
