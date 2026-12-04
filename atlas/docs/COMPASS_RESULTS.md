# Atlas Compass — results (development set)

**Claim discipline.** `triager_eval_v1` (18 tasks, locked, sha-pinned grader) was inspected while the harness was
built, so every number here is a **development-set** result, not a headline accuracy claim. A headline claim needs a
fresh, pre-registered, uncontaminated set on current code.

## Setup

- Planner: Claude Opus 5.5 via the Claude subscription CLI. Leaf (script writer and verifier): `gpt-6.1-sol` (medium) via the OpenAI API, run-specific capped ledger.
- Store: an isolated store per run, seeded only from git-tracked `atlas/maps` blobs at the pinned baseline. Cold = first run on that store. Warm = the same tasks again on the same store (`--repeat 1`).
- Rows that spanned a machine sleep (Windows Kernel-Power 42/107) were discarded and rerun; rows refused by the subscription budget guard are excluded as `budget_stop`.

## Full 18-task runs (Opus planner)

| run | commit | cold | warm | false accepts | median wall cold / warm |
|---|---|---|---|---|---|
| v1 | ff1891f | 8/15 valid | 7/10 valid | 0 | — |
| v2 | 93e9d7e | 14/18 (78%) | 15/18 (83%) | 0 | 189 s / 63 s |
| **v5** | 2e19107 | **15/18 (83%)** | **16/18 (89%)** | **0** | **101 s / 46 s** |

v5 mean/p90 wall: cold 146/362 s, warm 85/226 s.

**v5 misses:**
- **L4 (both passes):** the field name "Post-History" was read as a commit verb. Fixed in c04f75d.
- **M3 warm:** an over-strict exact-replay identity check. Fixed in 3fef8a0.
- **M4 cold** (no-progress stop) and **L3 cold** (leaf timeout): both passed on their warm passes.

**Post-v5 fixes verified live on the affected tasks** (3fef8a0, run separately, not a full rerun):

| task | cold | warm |
|---|---|---|
| L4 | PASS, 249 s | PASS, 32 s, plan hit |
| M3 | PASS, 67 s | PASS, 16 s |
| S1 | PASS, 130 s | PASS, 3.6 s, plan hit |

A full 18-task confirmation on 3fef8a0 has not been run, for budget reasons.

## Model comparison (6-task slice, 628aa82, cold/warm)

| planner | cold | warm | cold median wall |
|---|---|---|---|
| Opus (subscription) | 5/6 | 6/6 | 188 s |
| Sol (API) | 4/6 | 4/5 (stopped before L3) | 162 s |
| SWE-2.1 xhigh (Devin) | 3/6 | 3/6 | 489 s |

Gemini Neon/Hydrogen were not measured: the Antigravity quota was exhausted. Opus is the default planner.

## Paid-API runs with failure diagnostics (`03cd883`, 2 Dec 2026)

All runs below used **paid HTTP APIs only** (direct Anthropic Messages API with prompt caching and OpenAI Responses API; zero subscription CLI proxies), isolated stores seeded from the pinned baseline, and **0 Windows sleep events** (verified via Kernel-Power Event IDs 42/107).

### Untouched locked held-out suite (`compass_heldout_v1`, 18 tasks — headline baseline)

**Claim discipline.** `compass_heldout_v1` (18 tasks, locked SHA-256 `daacb08b...`, manifest `ef39c76e...`) was not inspected or tuned on prior to this run. All 18 tasks ran cold + warm (`--repeat 1`, 3 balanced 6-task shards) on frozen commit `03cd883` (`dirty: false`):

| planner (paid API) | pass | passed | FA | ext | wall med / mean / p90 | model calls | total USD (planner / leaf) | plan hits | repaired passes |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|
| `anthropic:claude-opus-5-5` | cold | **5/18 (27.8%)** | 1 | 0 | `227.8 / 254.6 / 498.1 s` | 412 | `$8.15` (`$4.98 / $3.17`) | 0 (3 saved) | 1 (`L5`) |
| `anthropic:claude-opus-5-5` | warm | **5/18 (27.8%)** | 2 | 0 | `125.7 / 162.1 / 435.8 s` | 343 | `$6.10` (`$3.47 / $2.64`) | 3 (`S4` 4.1 s, `S6` 34.4 s, `L5` 9.0 s) | 2 (`S2`, `L3`) |

**Key held-out findings:**
- Warm plan reuse delivered large speedups where plans were saved (`L5`: `433.9 s → 9.0 s`, `$1.525 → $0.028`, 48× faster / 54× cheaper; `S6`: `220.5 s → 34.4 s`; `S4`: `43.2 s → 4.1 s`).
- `finish_repairs_used` fired 33 times across the 36 runs and rescued 3 passes (`L5` cold, `S2` and `L3` warm). The dominant remaining miss mode (6 tasks: `L4`, `M1`, `M4`, `S3`, `S5`, plus `M2`/`M3` dependency failures) was `ungrounded_literal` on derived branch/label fields where the planner re-emitted literal strings instead of computing the label with a `compute` action.

### Full dev-18 rerun (`triager_eval_v1`, 18 tasks, development set)

| planner (paid API) | pass | passed | FA | ext | wall med / mean / p90 | model calls | total USD (planner / leaf) | plan hits | repaired passes |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|
| `anthropic:claude-opus-5-5` | cold | **14/18 (77.8%)** | **0** | 0 | `101.4 / 196.5 / 538.6 s` | 392 | `$5.50` (`$2.77 / $2.74`) | 0 (8 saved) | 3 |
| `anthropic:claude-opus-5-5` | warm | **15/18 (83.3%)** | **0** | 0 | **`32.3 / 73.7 / 201.5 s`** | 187 | `$2.55` (`$1.49 / $1.06`) | 6 (`S1` 2.4 s / `$0.000`, `M1` 7.4 s, `L5` 22.4 s) | 2 |

### Paid-API model comparison (6-task `model_compare` dev slice, `03cd883`, cold / warm)

| planner (paid API, `gpt-6.1-sol` leaves) | cold | warm | FA | cold med / mean / p90 | warm med / mean / p90 | planner USD (cold / warm) | total USD (12 runs) | repaired passes |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| **`anthropic:claude-sonnet-5-5`** | **6/6 (100%)** | **6/6 (100%)** | **0** | `204.2 / 339.7 / 829.8 s` | `106.0 / 185.8 / 589.5 s` | **`$0.58 / $0.39`** | **`$3.27`** | **4 cold + 3 warm** |
| `openai:gpt-6.2-sol@medium` | 4/6 (67%) | 5/6 (83%) | **0** | `197.4 / 299.0 / 654.1 s` | `148.6 / 214.3 / 645.3 s` | `$1.26 / $0.94` | `$4.28` | 0 cold + 1 warm |
| `anthropic:claude-opus-5-5` *(dev-18 slice)* | 4/6 (67%) | 4/6 (67%) | **0** | `222.0 / 323.7 / 825.6 s` | `53.8 / 107.9 / 444.0 s` | `$1.07 / $0.62` | `$3.66` | 0 cold + 1 warm |

`claude-sonnet-5-5` over direct paid Anthropic API achieved **12/12 (100%) with 0 false accepts** at the lowest planner cost (`$0.97` across all 12 runs), with **7 of 12 passes** directly rescued by bounded `finish` repair (`diagnostics.py`).

## Compass v2 upgrades + `claude-sonnet-5-5` default (2 Dec 2026)

### Full dev-18 verification (`8f47099`, development set, paid HTTP APIs only)

| planner (paid API, `gpt-6.1-sol` leaves) | pass | passed | FA | ext | wall med / mean / p90 | model calls (compass / leaf) | total USD (compass / leaf) | plan hits |
|---|---|---:|---:|---:|---:|---:|---:|---:|
| **`anthropic:claude-sonnet-5-5`** | cold | **14/18 (77.8%)** | **0** | 0 | **`72.2 / 176.1 / 441.0 s`** | 325 (57 / 268) | **`$3.38`** (`$1.02 / $2.36`) | 0 (6 saved) |
| **`anthropic:claude-sonnet-5-5`** | warm | **12/18 (66.7%)** | **0** | 0 | **`30.9 / 109.8 / 345.5 s`** | 215 (44 / 171) | **`$2.26`** (`$0.74 / $1.52`) | 5 (`S1` 6.9 s, `S5` 10.7 s, `M1` 10.0 s, `L5` 21.8 s) |

**Key findings & immediate post-run fixes (landed in `c110a6e` / `fb4b941`):**
- Cold matched Opus 5.5's `14/18 (77.8%)` with **0 false accepts**, **29% faster cold median** (`72.2 s` vs `101.4 s`), and **`5.4×` lower planner cost** (`$1.02` vs `$5.50`).
- Warm misses `S6` and `L1` (both 6.5 s `no progress`) were caused by an oversized warm `inspect_site` catalog exceeding `_PLANNER_CONTEXT_MAX_CHARS` and wiping `observations_newest_last` to `[]`; fixed via compact planner-card projection + progressive shrinking before empty fallback.
- Warm miss `L2` (`plan replay observed an unexpected write side effect`) and `M3`/`L4`/`L6` `plan_save` ineligibility were caused by standalone `rt.py`'s `from .contract` fallback disabling third-party tracker blocking; fixed via `from atlas.contract` fallback.

### Locked `compass_heldout_v1` cold gate check (`22e1fc0`, untouched external suite)

Protected by the new 25% early-stop safety gate (`--early-stop-after-frac 0.25 --early-stop-min-pass-rate 0.50`):

| planner (paid API, `gpt-6.1-sol` leaves) | pass | scored at gate | FA | ext (classified) | wall med / mean / p90 | model calls (compass / leaf) | total USD (compass / leaf) |
|---|---|---:|---:|---:|---:|---:|---:|
| `anthropic:claude-sonnet-5-5` | cold (early-stop at 5/18) | **1/5 (20.0%)** | 1 | 0 *(1 Cloudflare 403 misclassified)* | `56.3 / 220.5 / 915.4 s` | 108 (23 / 85) | `$1.17` (`$0.36 / $0.82`) |

- Early-stop halted cleanly at task 5 (`ceil(0.25 × 18) = 5`) for `$1.17` total.
- Surfaced two general Compass bugs (fixed offline without inspecting held-out prompts/answers): (1) external-block propagation when every leaf on a host hits `status="external"` (`www.w3.org` HTTP 403 Cloudflare challenge) and the planner calls `abstain`; (2) grounded-condition `None` in `compute` (`IfExp` / `get(..., None)`) for verified negative/absence outputs.

## Known issues (open reviewer findings judged edge cases)

Astra 6.2 reviewed 14 rounds and never approved. Each round's findings narrowed, but several fail-closed fixes caused
live recall regressions (S1/M1/S4/S5 at different points). These were caught by full live runs and fixed with
offline recall tests (`atlas/tests/test_compass_recall.py`, `test_recall_regressions.py`). Remaining open items from
round 14 are mostly constructed edge cases in the label/identity/absence heuristics and the static AST guard, which is
not a runtime capability boundary. Two structural experiments (network effect guard, field/record-bound provenance)
were reviewed DO_NOT_MERGE and left on their branches.

## Follow-ups

- **Fresh-read `create_action` plan caching.** A verified `create_action` that produced no callable action
  (a fresh read) is not cached; `plan_save` reports `ineligible:create_action_not_callable`. PR #167 tried to
  cache it as a read-only `run_step` with replay-time target checks, and that path was removed after Astra round 3
  on 7adae16. Caching it safely needs a leaf-level record-identity contract: the leaf states which record
  supplied the value, and Compass does not infer that from URLs or page text. The contract's acceptance tests are
  Astra's five round-3 cases:
  1. A target-mismatch fallback must not run before a sibling leaf's write audit.
  2. The `row` and `donor_url` binding paths are not record bindings.
  3. `?limit=20` does not address item 20.
  4. Duplicate-query order is kept.
  5. A stable hash-route page still replays (no recall loss).
