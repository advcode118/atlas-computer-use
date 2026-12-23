# Agent benchmark, blind set 3: result (23 December 2026)

The rules were written down before the run: [PREREG_blind3.md](PREREG_blind3.md). An agent (`gpt-6.2-sol`, low effort) did the same 60 tasks on 12 brand-new websites (0 overlaps with the 423 previously used benchmark domains), once with Compass (`ffb014f1`, frozen before the tasks were written; includes PRs #383, #384, #385, and #386) and once with Playwright MCP `0.0.84`.

**100% accuracy on both arms (60 of 60 right, 0 wrong), and first-call repeat reuse rose from 4/48 (blind set 2) to 26/48 (27/48 any call). However, the cost and time targets were still missed overall: 1.38x cost ($0.0067 vs $0.0049) and 1.34x time (9.0 s vs 6.7 s).**

| | Compass | Playwright MCP |
|---|---|---|
| Right | **60 of 60** | **60 of 60** |
| Wrong | **0** | **0** |
| Cost per task: mean / median / p90 | $0.0067 / $0.0059 / $0.0133 | **$0.0049 / $0.0032 / $0.0097** |
| Seconds per task: mean / median / p90 | 9.0 / 9.2 / 12.4 | **6.7 / 5.5 / 11.6** |
| First visits (12): cost, seconds (means) | $0.0091, 11.1 | **$0.0058, 8.1** |
| Repeats (48): cost, seconds (means) | $0.0061, 8.4 | **$0.0046, 6.4** |

| Kind of repeat (12 each) | Compass: right, cost, median s | Playwright MCP: right, cost, median s |
|---|---|---|
| Same words, other values (`sibling`) | 12, $0.0056, 9.6 | 12, $0.0046, 4.7 |
| Other words (`reworded`) | 12, $0.0061, 8.2 | 12, $0.0048, 6.1 |
| Casual words (`casual`) | 12, $0.0061, 7.2 | 12, $0.0038, 4.5 |
| Another question about the same (`related`) | 12, $0.0066, 8.4 | 12, $0.0052, 5.0 |

**Targets**
1. At least 95% as many right answers: **met** (60 to 60, 0 wrong in both arms).
2. Repeats cheaper and faster than with Playwright MCP: **missed** (cost 1.32x, mean time 1.31x).
3. First visits at most 1.2 times the cost and time: **missed** (cost 1.56x, mean time 1.38x).

**Progress vs blind sets 1 and 2 (different tasks, so only indicative)**
- First-call repeat reuse jumped from **4 of 48** (set 2) to **26 of 48** (set 3: 5 verified, 3 likely, 11 ahead, 7 repair; 27 of 48 across any call).
- Overall cost ratio stayed around **1.38x** (vs 1.74x in set 1 and 1.40x in set 2), while absolute Compass cost dropped to **$0.0067/task** (fresh tokens: 1,772 vs 1,177 for Playwright; output tokens: 162 vs 94; turns: 3.15 vs 3.75).

**Per-family breakdown (where Compass won vs lost)**
| Family | Compass mean cost / s | Playwright mean cost / s | Cost ratio | First-call reuse (4 repeats) |
|---|---:|---:|---:|---|
| `h8_wals` | **$0.0039 / 7.1 s** | $0.0081 / 12.5 s | **0.48x** | 1 verified, 3 ahead |
| `h6_pokemondb` | **$0.0032 / 11.5 s** | $0.0040 / 11.0 s | **0.79x** | 1 verified, 2 ahead, 1 driving |
| `h12_iso3166` | **$0.0028 / 5.5 s** | $0.0029 / 4.8 s | **0.97x** | 1 likely, 3 ahead |
| `h3_amortization` | $0.0123 / 11.8 s | $0.0099 / 11.0 s | 1.25x | 2 repair, 2 driving |
| `h1_cidr` | $0.0103 / 10.3 s | $0.0081 / 7.3 s | 1.28x | 4 driving |
| `h7_metmuseum` | $0.0041 / 7.1 s | $0.0030 / 5.5 s | 1.36x | 1 verified, 1 likely, 1 ahead, 1 driving |
| `h4_blscpi` | $0.0088 / 10.7 s | $0.0062 / 5.4 s | 1.43x | 4 driving |
| `h11_spdx` | $0.0034 / 5.6 s | $0.0022 / 4.2 s | 1.55x | 1 verified, 1 likely, 1 ahead, 1 driving |
| `h5_oeis` | $0.0060 / 7.6 s | $0.0032 / 5.0 s | 1.88x | 1 ahead, 1 repair, 2 driving |
| `h2_colorhexa` | $0.0088 / 11.7 s | $0.0043 / 4.3 s | 2.05x | 4 repair (0 steps done) |
| `h10_cwe` | $0.0052 / 6.8 s | $0.0020 / 4.6 s | 2.56x | 1 verified, 3 driving |
| `h9_rfc` | $0.0116 / 12.1 s | $0.0044 / 4.9 s | 2.65x | 4 driving |

**Why.**
1. **Multi-step interactive search sites win clearly:** on `h8_wals`, Compass was **2.1x cheaper and 1.8x faster** ($0.0039 vs $0.0081, 7.1 s vs 12.5 s) because 4/4 repeats replayed or ran ahead on call 1; on `h6_pokemondb` and `h12_iso3166`, Compass also beat Playwright on cost.
2. **Direct-URL / 0-step pages cost far more with Compass (`h10_cwe` 2.56x, `h11_spdx` 1.55x, `h9_rfc` 2.65x, `h2_colorhexa` 2.05x):** Playwright MCP uses `browser_navigate` (~400 chars, returning URL + title) and often answers in 2 turns for $0.0016–$0.0028, whereas Compass returns 3,000–5,800 chars on `act_start`, still pays ~50 extra Turn-1 output tokens for `task` + `values`, and adds an extra `act_done` turn (plus `h2_colorhexa` triggered a 0-step `repair` fallback on all 4 repeats).
3. **Interactive calculators that POST or didn't match (`h1_cidr`, `h4_blscpi`, `h3_amortization`):** `h1_cidr` and `h4_blscpi` stayed `driving` on all 4 repeats (strict no-send guard blocks POSTing ahead, and some route/value pairs did not match).
4. **Output & fresh tokens:** Compass still sends ~1.5x more fresh input tokens (1,772 vs 1,177) and ~1.7x more output tokens (162 vs 94) per task, largely because every non-replay task calls `act_done` (extra turn + evidence/answer arguments) and `act_start` returns a full element+text view even on direct-read pages where `browser_navigate` + `browser_find` is tiny.

**Every answer that was not right:** none (60/60 right in both arms).

No task was left out. Nothing was run again. Spent: **$0.4024** (Compass) and **$0.2913** (Playwright MCP) — **$0.6937 total**.
