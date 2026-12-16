# heldout_v7 blind run, 9 Dec 2026

24 tasks, first contact for every arm. Compass on commit f527bacb, Sol everywhere (planner and leaf `gpt-6.1-sol`), no env flags.

## Cold pass

| Arm | Pass | False accept | Abstain | Median | Mean | p90 | $/task |
|---|---|---|---|---|---|---|---|
| Compass | 5/24 | 2 | 17 | 153.4 s | 152.3 s | 241.8 s | $0.227 |
| browser_use | 13/24 | 8 | – | 18.9 s | 21.9 s | 35.0 s | $0.024 |
| playwright_mcp | 13/24 | 9 | – | 22.3 s | 23.8 s | 39.7 s | $0.021 |

Compass false accepts: S3_abs_jun2024_state_population_table, L5_cross_site_standards_dublin_oasis_synthesis.

## Repeat of the 5 cold passes

The in-run warm pass was stopped after S1, because failed tasks re-ran cold at full price. A follow-up `--tasks` run of the 5 passes got a fresh timestamped store (`compass_work/00-…194406…`), so it was a **second cold run**, not a warm replay:

| Task | Cold 1 | Cold 2 |
|---|---|---|
| S7 solidity | PASS 22 s | PASS 23 s |
| M4 openlibrary | PASS 246 s | abstain 210 s |
| M6 gtfs | PASS 173 s | **false accept** 45 s |
| M7 safety | PASS 0 s | PASS 0 s |
| M8 dublincore | PASS 202 s | failed 87 s |

So the 5/24 is not stable: 2 of the 5 survive a repeat and one turns into a false accept. Warm speed on v7 was not measured.

Spend: $6.11 on ledger `openai-spend-p20-v7-compass.json`.

Failure classes (ours vs external): see FAILURE_ANALYSIS.md.
