# Compass v1 Spend Ledger

- **Budget cap:** $100.00 OpenAI API credits (hard stop enforced in code via `~/.cu-optimisation/openai-spend-compass-v1.json`)
- **Anthropic API spend:** $0.00 (prohibited; never used; Claude Opus 5.5 adversarial review ran on subscription via T3 `claudeAgent`)
- **AGY inside Compass loops:** none (prohibited; never used)

## Summary

| Metric | Amount |
|---|---:|
| Cap | $100.000000 |
| Spent to date | $74.523435 |
| Remaining | $25.476565 |

## Run Log

| Timestamp (UTC) | Run | Model(s) | Calls | USD | Cumulative USD | Notes |
|---|---|---|---:|---:|---:|---|
| 2026-12-16 | Initialization | — | 0 | $0.000000 | $0.000000 | Dedicated ledger initialized |
| 2026-12-16 | Live dev smoke #1 (non-blind PyPI ×4 Compass + ×1 BU) | `gpt-6.1-sol` | 8 | $0.020772 | $0.020772 | Cold 25.35s, sibling 3.50s, reworded 3.03s, exact 0.11s; BU 8.72s |
| 2026-12-16 | Effort support probe (`gpt-6.1-sol`) | `gpt-6.1-sol` | 1 | $0.000190 | $0.020962 | Confirmed `low` is fastest supported effort on `gpt-6.1-sol` |
| 2026-12-16 | `blind_v1` interim baseline (stopped at 182/800 rows, retired) | `gpt-6.1-sol` | 342 | $1.029331 | $1.050293 | Stopped early after +4 wrong on `s07_nuget` prereleases & 2.33× speedup (<3× bar) |
| 2026-12-16 | Conservative settlement of cancelled `blind_v1` in-flight reserves | `gpt-6.1-sol` | 0 | $0.827244 | $1.877537 | Counted conservatively against $100 cap |
| 2026-12-16 | Live dev smoke #2 (non-blind PyPI after template fast-path) | `gpt-6.1-sol` | 4 | $0.012850 | $1.890387 | Cold 12.25s, sibling **0.09s ($0)**, reworded 3.41s, 2nd reworded sibling **0.14s ($0)** |
| 2026-12-16 | `blind_v2` full paired benchmark (20 sites × 10 tasks × 2 reps = 800 rows, incl. conservative cancelled reserves) | `gpt-6.1-sol` | 1,490 | $4.204815 | $6.095202 | Compass `$0.892` vs BU `$3.142` (+ conservative cancelled reserves on `man.openbsd.org` outage); all 6 proof bars passed |
| 2026-12-16 | Post-adversarial-review live sanity check (non-blind PyPI) | `gpt-6.1-sol` | 4 | $0.013630 | $6.108832 | Cold 13.98s, sibling **0.09s ($0)**, reworded 2.90s, exact 0.13s ($0); zero answers in SQLite |
| 2026-12-16 | `blind_v3` full paired benchmark (20 sites × 10 tasks × 2 reps = 800 rows), plus a 3-question install check on PyPI | `gpt-6.1-sol` | 2,774 | $7.719867 | $13.828699 | Compass `$3.30` vs BU `$4.37` on 399 graded pairs; both 3x speed bars failed, the other 4 passed |
| 2026-12-17 | `dev_v4` practice runs (v1.0.1, Browser Use, two smoke checks, v1.1.0) | `gpt-6.1-sol` | — | $3.313992 | $17.142691 | 150/150 right in each full run; practice only, not a claim |
| 2026-12-17 | `blind_v4` full paired benchmark (20 sites × 10 tasks × 2 reps = 800 rows) | `gpt-6.1-sol` | 1,912 | $6.472479 | $23.615170 | Compass `$2.35` (incl. `$1.01` background learning) vs BU `$4.13`; all 6 bars passed |
| 2026-12-17 | v1.1.0 install check: every Python example from the site, run from a clean install | `gpt-6.1-sol` | — | $0.046295 | $23.661465 | |
| 2026-12-18 | Browser tasks for v1.1.1: nine `actions_v1` blind sets (189 pairs), practice runs, diagnosis runs and the website's demo recordings | `gpt-6.1-sol` | — | $5.492718 | $29.154183 | Blind sets: Compass `$1.74` vs BU `$2.57`; the rest is practice and recording |
| 2026-12-18 | Fewer stalls and model calls (after 1.1.1): the retired sets before and after (161 tasks each), two partial checks, then blind set 10 (28 pairs) | `gpt-6.1-sol` | — | $2.251071 | $31.405254 | Set 10: Compass `$0.21` vs BU `$0.37` |
| 2026-12-18 | 1.1.2: practice on 185 retired tasks (several runs), then blind set 11 (120 pairs) | `gpt-6.1-sol` | — | $4.220370 | $35.625624 | Set 11: Compass `$0.73` vs BU `$2.07`. From here on the ledger counts the charge for writing to the prompt cache, which earlier rows miss |
| 2026-12-19 | Blind sets 12 to 17, practice runs, diagnosis and live accuracy passes on retired sets (to the handoff) | `gpt-6.1-sol` | — | $32.299043 | $67.924667 | Set runs, Compass / BU: 12 `$0.81` / `$2.24`, 13 `$0.59` / `$1.85`, 14 `$0.90` / `$2.24`, 15 `$0.58` / `$1.85`, 16 `$1.98` / `$1.85`, 17 `$0.90` / `$1.75`; the rest is tuning. Total read from the ledger, no open reservation |
| 2026-12-19 | Two live passes on retired sets 17, 16 and 13 before merging #315, a key check (one request of 13 tokens, not in the ledger), then blind set 18 | `gpt-6.1-sol` | — | $4.574481 | $72.499148 | Set 18: Compass `$0.68` vs BU `$1.67`; live passes `$2.23`. Total read from the ledger, no open reservation |
| 2026-12-19 | Blind set 19 (90 pairs) | `gpt-6.1-sol` | — | $2.024287 | $74.523435 | Compass `$0.45` vs BU `$1.58`. Total read from the ledger, no open reservation |
| 2026-12-29 | Saved route offers: practice on seen tasks, then offers set 1 (old, new, new, old) | `gpt-6.2-sol` | — | $1.99 | $128.444782 | Failed its own bar, see `benchmarks/agent_v1/RESULTS_offers1.md`. Total read from the ledger; spending between 19 and 29 December has no rows here |
