# Fenêtre runbook: Occitanie short maintenance jobs (SYNTHETIC)

Written the way a regional maintenance coordinator would state their rules. It applies to
the synthetic job book `jobs/job_book.csv`. These rules are not RTE's or any operator's real procedures.

How the critic uses it: code computes facts for every job of the chosen plan (`fenetre/agents/critic.py`, `rule_facts`;
the allowed fact names are its `FACTS` catalogue), and `fenetre/agents/runbook.py` applies each rule's "Broken when"
line to those facts, in code. A rule written in prose without a "Broken when" line goes to the Mistral critic agent.
A fact that is null means the data cannot decide the rule, so the rule is not flagged. A test fails if a rule names a
fact code does not compute, or if its condition cannot be parsed.

**Definitions**
- *Decision time*: the forecast origin of the run.
- *Action*: "keep" (the job stays at its `scheduled_start`) or "shift" (the plan moves it, by `moved_h`).
- *Tightest window*: the hours of the forecast horizon where the q90 residual load is highest (the forecast summary
  gives it as `tightest_window_start` / `tightest_window_end`).
- *Zone*: the `corridor` column of the job book, the part of the regional network the asset feeds.

**Defaults (the optimizer respects them too)**: flexibility ±72 h around `scheduled_start`; at most
3 jobs at once in the region; 48 h minimum notice to move a job; one job at a time per crew; starts between 06:00 and
18:00 Paris time.

## Rules

R1. One job at a time per asset. Two jobs on the same asset must never overlap.
    Broken when `overlaps_same_asset` is a non-empty list.

R2. One job at a time per zone. Taking two assets of the same zone out together weakens that zone twice.
    Broken when `overlaps_same_corridor` is a non-empty list.

R3. One job at a time per crew. A crew cannot be in two places.
    Broken when `overlaps_same_crew` is a non-empty list.

R4. Keep capacity for the tightest hours. No job may overlap the forecast's tightest window.
    Broken when `overlaps_tightest_window` = true.

R5. Notice. A job may only be moved if its new start is at least 48 h after the decision time. Kept jobs are exempt.
    Broken when `action` = "shift" and `notice_h` < 48.

R6. Stay in the job's window. Every job must run between its `earliest_start` and its `latest_end`.
    Broken when `within_job_window` = false.

R7. Regional concurrency. At most 3 jobs may run at the same time in the region.
    Broken when the plan's `max_concurrent_jobs` > 3.

R8. Day shift. Crews start jobs between 06:00 and 18:00 Paris time.
    Broken when `start_hour_local` < 6 or `start_hour_local` >= 18.
