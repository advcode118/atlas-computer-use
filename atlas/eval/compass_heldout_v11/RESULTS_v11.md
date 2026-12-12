# Compass held-out v11: stress-test results (10 December 2026)

**Bottom line:** On the harder, fairer, fully blind v11 stress test (**30 unseen families × 4 tiers × 3 arms = 360 rows**, all on `gpt-6.1-sol` at medium effort, no fallback, PR #191 excluded), **Compass won 0 of 4 tiers under the pre-registered rules.** Its warm lead from v9/v10 came from **exact-repeat caching** (where it replayed 28/30 tasks in 1.59s median at $0.0000 and beat Playwright MCP on every rule, but missed an official tier win by 1 extra wrong answer vs Browser Use) and **did not survive rewording or sibling targets**.

---

## 1. Timeline verification (v9, v10, v11)

- **v9 — FAILS check #1 (treat as non-blind):**
  - Engine commit `d28f288f` was committed at `2026-12-10T04:07:20Z` — **after** v9 authors wrote tasks (`01:04Z–03:14Z`; solver finished `03:27Z`).
  - Set hash `cea27445…` was committed (`a686f583`) at `04:13:27Z`, before the first paid v9 call (`04:24:17Z`, `ledger-pilot.json`).
  - Author `sessions.db` audit was clean (authors never touched Compass code, traces, or failures).
  - No engine changes occurred between `04:13:27Z` and end of run (`05:15:46Z`).
- **v10 — PASSES all 4 checks** *(caveat: check #1 relies on local git commit time, pushed later)*:
  - Engine commit `881bd2f0` at `05:20:35Z` (~4 min before v10 authors started).
  - Set hash `30ac51a1…` committed (`52bd2380`) at `06:16:34Z`, before first paid v10 call (`06:27:21Z`).
  - Author `sessions.db` audit clean; no engine changes through end of run (`06:52:11Z`).
- **v11 — PASSES all 4 checks with server-side GitHub timestamps:**
  - Engine frozen at `d23cb367` (`10:28:51Z`, without PR #191), tagged `v11-freeze` (`78abc2e2`, `10:29:28Z`, pushed to GitHub `10:29:31Z`) before any author started (`10:31Z`).
  - Set hash `57a38eafb709e90e11e79c7d06ce1e69f0c0e2579796205371c8e7f14cfc5382` committed & pushed (`4263bc77`) at `12:43:05Z`, before the first paid call (`12:53:56Z`).
  - All 5 authors, 5 live key checkers, and 2 settlers audited clean (touched only brief/own output folders).
  - `engine_is_frozen()` enforced zero diff against `v11-freeze` at launch; no engine changes through completion (`20:00:58Z`).

---

## 2. Runner fix & free re-scoring of v9 and v10 (`$0.00`)

`atlas/eval/compass/pagelog.py` now records every main document and script-initiated request returning `< 400` for all arms, and excludes error pages (`>= 400`) equally for all arms. Re-scoring saved traces (`atlas/eval/results/rescore_v9_v10_20261210.json`, zero wrong answers):

| Set | Arm | Pass | Before | Pages-only | Strict (no 404 proof) | Note |
|---|---|---|---:|---:|---:|---|
| v9 | Playwright MCP | cold | 23/24 | **24/24** | **24/24** | `CL1` added 4 script-opened pages |
| v9 | Playwright MCP | warm | 24/24 | 24/24 | 24/24 | unchanged |
| v9 | Compass / Browser Use | cold & warm | 24/24 | 24/24 | 24/24 | unchanged |
| v10 | Playwright MCP | cold & warm | 21/24 | **22/24** | 21/24 | `DL2` gained 2–3 script pages; `AN1` 404 excluded in strict |
| v10 | Compass | cold & warm | 23/24 | 23/24 | 23/24 | unchanged |

---

## 3. v11 results by tier (30 unseen families × 3 arms = 360 rows)

All metrics are exact outputs of the pre-registered `score.py` on `rows.jsonl` (`0` skipped tiers, `0` runner crashes, `gpt-6.1-sol` verified on every ledger call). Speedup and cost ratios report **Rival / Compass** (values `> 1.0×` favor Compass), with **mean listed first**.

> **OS-sleep disclosure on `cold E1 compass`:** The host machine slept between `13:05:11Z` and `16:44:08Z`, inflating `cold E1 compass`'s wall clock to `13,136.8s` (it timed out on wakeup at `$0.0579`). Per the no-second-chances rule, `rows.jsonl` is untouched. Raw `score.py` cold Compass mean is `473.18s`; excluding `E1` (`n=29`) it is `36.50s` (or `45.28s` capping `E1` at `300s`); median (`28.37s`) is unaffected. Cold Compass still loses on both time and cost under either number.

### Tier 0 — Cold (base questions, first visit)

| Arm | Passed | Wrong | Abstained | Right, page not proven | Mean s | Median s | p90 s | Cost / task | Total USD |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| Compass | 26/30 | 2 | 2 | 0 | 473.18* | 28.37 | 96.48 | $0.06102 | $1.8306 |
| Playwright MCP (best rival) | **27/30** | 2 | 0 | 1 | 38.27 | 29.97 | 61.89 | **$0.02665** | **$0.7995** |
| Browser Use | 26/30 | **1** | 1 | 2 | **30.06** | 29.92 | **46.77** | $0.03337 | $1.0012 |

*\*Sleep-adjusted Cold Compass mean: `36.50s` excl. `E1` (`n=29`), `45.28s` capping `E1` at `300s`.*

- **Ratios (Rival / Compass, mean first):**
  - vs Playwright MCP: speed **0.08× mean** *(sleep-adj excl. E1: 1.05×)* / **1.06× median** (95% CI mean no-startup `[0.02, 1.26]`); cost **0.44× mean** / **0.36× median** (95% CI `[0.34, 0.54]`).
  - vs Browser Use: speed **0.06× mean** *(sleep-adj excl. E1: 0.82×)* / **1.05× median** (95% CI `[0.02, 0.91]`); cost **0.55× mean** / **0.65× median** (95% CI `[0.46, 0.65]`).
- **By kind (passed / wrong / total):** Hard: Compass `10/0/12`, PMCP `11/0/12`, BU `11/0/12`. Plain: Compass `14/2/16`, PMCP `14/2/16`, BU `14/1/16`. Absent: Compass `2/0/2`, PMCP `2/0/2`, BU `1/0/2`.
- **Verdict (Cold):** **Compass loses** — roughly tied on accuracy (`26/30` vs `27/30` and `26/30`) and median latency, but **1.83×–2.29× more expensive** due to running two full solvers.

### Tier a — Warm: exact repeat (same wording)

| Arm | Passed | Wrong | Abstained | Right, page not proven | Mean s | Median s | p90 s | Cost / task | Total USD |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| Compass (28/30 replayed) | 26/30 | 2 | 2 | 0 | **6.63** | **1.59** | **13.64** | **$0.00770** | **$0.2310** |
| Playwright MCP | 27/30 | 2 | 0 | 1 | 34.49 | 30.68 | 49.19 | $0.02480 | $0.7441 |
| Browser Use (best rival) | **27/30** | **1** | 0 | 2 | 34.38 | 31.75 | 64.22 | $0.03459 | $1.0376 |

- **Ratios (Rival / Compass, mean first):**
  - vs Browser Use (best rival): speed **5.19× mean** (4.93× no-startup, 95% CI `[2.21, 20.26]`) / **19.97× median**; cost **4.49× mean** / median `$0.03139 vs $0.00000` (`∞`).
  - vs Playwright MCP: speed **5.20× mean** (4.80× no-startup, 95% CI `[2.27, 17.55]`) / **19.30× median**; cost **3.22× mean** / median `$0.02082 vs $0.00000` (`∞`) — **all 3 win rules met against Playwright MCP (`rule_met = true`)**.
- **By kind:** Hard: Compass `10/0/12`, PMCP `11/0/12`, BU `11/0/12`. Plain: Compass `14/2/16`, PMCP `14/2/16`, BU `15/1/16`. Absent: Compass `2/0/2`, PMCP `2/0/2`, BU `1/0/2`.
- **Verdict (Exact repeat):** **Compass fails the official win rule (`compass_wins = false`)** — despite **5.2× faster mean / ~19–20× faster median** and **3.2×–4.5× lower total cost** (`28/30` zero-cost replays), caching its cold date-format mismatch on `E7` (`2024-03-19` vs `19 March 2024`) gave it 2 wrong vs Browser Use's 1 wrong.

### Tier b — Warm: reworded (same intent, new wording)

| Arm | Passed | Wrong | Abstained | Right, page not proven | Mean s | Median s | p90 s | Cost / task | Total USD |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| Compass (0/30 replayed) | **24/30** | **4** | 2 | 0 | **28.21** | **19.10** | 65.78 | $0.03749 | $1.1248 |
| Playwright MCP | 22/30 | 6 | 0 | 2 | 33.58 | 28.67 | **58.65** | **$0.02177** | **$0.6531** |
| Browser Use (best rival) | **24/30** | **4** | 0 | 2 | 33.97 | 30.18 | 62.41 | $0.02761 | $0.8284 |

- **Ratios (Rival / Compass, mean first):**
  - vs Browser Use (best rival): speed **1.20× mean** (1.15× no-startup, 95% CI `[0.91, 1.48]`) / **1.58× median**; cost **0.74× mean** / **0.93× median** (95% CI `[0.56, 1.00]`).
  - vs Playwright MCP: speed **1.19× mean** (1.09× no-startup, 95% CI `[0.83, 1.44]`) / **1.50× median**; cost **0.58× mean** / **0.69× median** (95% CI `[0.48, 0.72]`).
- **By kind:** Hard: Compass `9/1/12`, PMCP `9/1/12`, BU `10/1/12`. Plain: Compass `13/3/16`, PMCP `11/5/16`, BU `13/3/16`. Absent: Compass `2/0/2`, PMCP `2/0/2`, BU `1/0/2`.
- **Verdict (Reworded):** **Compass loses** — prior-site hints helped Compass cut its own cost 39% vs cold (`$1.12` vs `$1.83`) and run modestly faster than rivals (`1.20×` mean, `1.58×` median), while tying Browser Use and beating Playwright MCP on accuracy, **but with 0/30 cache hits it still fails both the `<= 0.75×` speed and cost bars**.

### Tier c — Warm: sibling (same site & question type, different target)

| Arm | Passed | Wrong | Abstained | Right, page not proven | Mean s | Median s | p90 s | Cost / task | Total USD |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| Compass (0/30 replayed) | 25/30 | 2 | 3 | 0 | 49.80 | 38.52 | 105.27 | $0.04682 | $1.4046 |
| Playwright MCP (best rival) | **28/30** | **1** | 1 | 0 | **40.06** | **34.81** | **71.65** | **$0.02480** | **$0.7439** |
| Browser Use | 27/30 | **1** | 1 | 1 | 50.67 | 43.35 | 104.74 | $0.03173 | $0.9518 |

- **Ratios (Rival / Compass, mean first):**
  - vs Playwright MCP (best rival): speed **0.80× mean** (0.75× no-startup, 95% CI `[0.62, 0.91]`) / **0.90× median**; cost **0.53× mean** / **0.51× median** (95% CI `[0.44, 0.64]`).
  - vs Browser Use: speed **1.02× mean** (0.99× no-startup, 95% CI `[0.78, 1.25]`) / **1.13× median**; cost **0.68× mean** / **0.69× median** (95% CI `[0.56, 0.82]`).
- **By kind:** Hard: Compass `10/0/12`, PMCP `12/0/12`, BU `11/0/12`. Plain: Compass `13/2/16`, PMCP `14/1/16`, BU `15/1/16`. Absent: Compass `2/0/2`, PMCP `2/0/2`, BU `1/0/2`.
- **Verdict (Sibling):** **Compass loses clearly** — 0/30 replays, lowest pass rate (`25/30` vs `28/30` and `27/30`), slower than Playwright MCP (`0.80×` mean / `0.90×` median), and **1.89× Playwright MCP's cost** (`$1.40` vs `$0.74`), showing the current saved-program cache does **not** generalise to sibling targets.

---

## 4. Failure breakdown by cause (all 360 rows trace-audited)

| Arm | Failed / 120 | Wrong answer (format/wording) | Wrong answer (extraction) | Ran out of turns / gave up | Solver disagreement | Site blocked us (CAPTCHA/429) | Required page/token not proven | Timeout | Runner crash |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| Compass | 19 | 10 | 0 | 8 | 0 | 0 | 0 | 1* | 0 |
| Playwright MCP | 16 | 8 | 3 | 0 | — | 1 | 4 | 0 | 0 |
| Browser Use | 16 | 7 | 0 | 1 | — | 1 | 7 | 0 | 0 |

*\*`cold E1 compass` timed out across the 3.65h OS sleep window; on exact/reworded/sibling both Compass solvers hit the 8-turn limit on `E1`.*

Key trace findings:
- **Zero hallucinations or extraction errors for Compass (0/120), and zero provenance misses (0/120):** Every Compass `wrong` row was a formatting/translation mismatch (`B2` Europeana English `'Fine Arts Museum Vienna'` vs German `'Kunsthistorisches Museum Wien'` — also failed by both rivals on cold/exact/sibling; `E7` WMO ISO `'2024-03-19'` vs `'19 March 2024'`; `C1` reworded comma string vs list — failed by all 3 arms; `D6` reworded `'library(lists)'` vs `'lists'` — failed by all 3 arms; `E7` reworded `'above the pre-industrial baseline'` — failed by all 3 arms).
- **Compass's real weakness on hard interactive flows (9 abstentions):** On `B1` (Irish Statute Book multi-filter advanced search, 4/4 tiers), `E1` (Van Gogh Museum 4-filter SPA panel, 4/4 tiers), and `C6` sibling (NHL player search, 1/1), **both solvers independently exhausted the 8-turn cap** without producing a working program (`0` solver disagreements). Both rivals solved `B1` and `E1` reliably (`4/4` tiers each).
- **Rivals' failures:** Playwright MCP had `3` real extraction errors (`A4` Bioconductor `linking_to_count = 0` vs `1` across cold/exact/reworded), `3` snapshot-truncation misses on `B3` (`'Goals Leaders'` outside 16K snapshot), `1` single-page miss on `B5` reworded, and `1` Google 429 CAPTCHA on `C6` sibling. Browser Use had `4` query-param URL provenance misses on `B7` (in-place FEC SPA filtering), `3` other URL/token provenance misses (`E3`, `A3`, `A1`), `1` Google 429 CAPTCHA (`C7` cold), and `1` abstention (`B5` sibling).

---

## 5. Total spend ($15.00 hard cap, all OpenAI `gpt-6.1-sol`)

| Item | Settled USD | Held USD (HTTP 503) | Worst-case USD |
|---|---:|---:|---:|
| Runner smoke + 12s cut-off tests (`SPEND.md`) | $0.1100 | $0.0000 | $0.1100 |
| v11 Compass (`529` calls, `ledger-compass.json`) | $4.5910 | $0.6436 | $5.2346 |
| v11 Playwright MCP (`ledger-rivals.json`) | $2.9405 | $0.0000 | $2.9405 |
| v11 Browser Use (`ledger-rivals.json`) | $3.8189 | $0.0000 | $3.8189 |
| **Total (all providers)** | **$11.4604** | **$0.6436** | **$12.1040** |

Zero non-`gpt-6.1-sol` calls; zero Anthropic API calls; Devin stayed well above the 10% usage floor.

---

## 6. Top 3 next steps

1. **Make the cache parameterised & intent-keyed so Tier b (reworded) and Tier c (sibling) actually replay:** Today `0/30` reworded and `0/30` sibling questions hit the cache because cache lookup matches exact goal text. Extracting a site-level parameterised skill/template (e.g. `(site, schema/intent, target_params)`) and validating a cheap single-call slot-binding against the saved program is the only path to winning reworded and sibling tiers on speed and cost.
2. **Cut two-solver cold cost and fix multi-filter interactive convergence (`B1`, `E1`):** Running two full `gpt-6.1-sol` medium solvers makes cold/reworded/sibling `1.5×–2.3×` more expensive than Playwright MCP, while the 8-turn cap caused `8/9` Compass abstentions on multi-filter SPAs (`B1`, `E1`). Use a single primary solver with a lightweight verification/replay check (only invoking solver B on ambiguity/low confidence) and raise/improve interactive filter-control handling (e.g. `12–16` turns or compact control summaries).
3. **Preserve literal page date/string formats unless ISO is explicitly requested (`E7`):** Compass lost the official `exact` tier win solely because it converted `'19 March 2024'` to `'2024-03-19'` on `E7` and replayed that normalized string. Instructing solvers to transcribe page strings verbatim unless a specific format (like ISO `YYYY-MM-DD`) is requested eliminates that entire class of avoidable wrong answers.
