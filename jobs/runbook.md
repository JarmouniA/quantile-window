# Occitanie Grid Outage Coordinator Runbook

Numbered operational rules verified by the **Critic Agent** before any maintenance window proposal may proceed to Human Approval:

- **R1 — No Double Asset Outage:** Never schedule two overlapping maintenance jobs on the same generation unit or substation asset.
- **R2 — Protect Top-Decile Stress Hours:** Do not remove local dispatchable capacity during hours where predicted `q90` residual load falls in the tightest 10% of the 7-day horizon (`mwh_in_tightest_decile` must be 0 whenever a feasible alternative exists).
- **R3 — Minimum Shift Notice:** Moving an already scheduled job requires at least 24 hours advance notice from the forecast origin (48 hours preferred for outages >= 150 MW).
- **R4 — Crew Concurrency Cap:** At most 3 maintenance jobs may run concurrently across Occitanie, and no crew may be double-booked across overlapping hours.
- **R5 — Winter Evening Peak Ban (18:00–21:00 Paris):** From November through February, short jobs (<= 8 h) must not overlap working-day evening peak hours (17:00–20:00 UTC / 18:00–21:00 Paris) unless no non-peak window exists.
- **R6 — Positive Worst-Case Headroom:** Every recommended window must maintain a positive worst-case `margin_q10` (`supply_assumed - jobs_mw - residual_q90 > 0 MW`).
- **R7 — Explicit Assumption Disclosure:** Because `supply_assumed` (8,505 MW = 7,705 MW 12-month peak + 800 MW reserve buffer) is an engineering assumption, every proposal must state it transparently.
- **R8 — Strict Numeric Grounding:** Every MW, GW, hour, or margin figure cited in the Orchestrator's explanation must match a verified tool output from the current run; ungrounded numbers trigger automatic Critic rejection.
- **R9 — Solar-Midday Habit Audit:** When solar forecast is depressed or uncertain (`q90 - q10` wide at midday), prefer overnight or high-wind valleys over the habitual 12:00 midday slot.
- **R10 — Human-in-the-Loop Gate:** No maintenance work order or calendar dispatch touches real grid equipment; approved proposals emit `[SANDBOX]` dry-run artifacts only after named human sign-off.
