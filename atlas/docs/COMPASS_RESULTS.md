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
