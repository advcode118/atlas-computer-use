# Atlas results scoreboard

Canonical Atlas-only scoreboard, curated 26 Nov 2026. It summarizes the result artifacts in `atlas/eval/results/`;
it does not reinterpret the pre-Atlas `bench/` cascade numbers, which are quarantined under `docs/`.

## Claim discipline

- **No headline accuracy claim yet.** dev3, books.toscrape.com and Wikipedia were used during development and prompt
  tuning. new15 broadened the site types but ran on Claude Opus, not the default `gpt-6.1-sol` arm.
- A headline claim needs a fresh, uncontaminated, pre-registered external set run on current code with the default model.
- Pass counts below exclude a row from the denominator only when the artifact has evidence that the site was down,
  unreachable, or challenging/blocking the browser (`external`). Those rows are never counted as passes and are not bypassed.
- Median, mean and p90 are reported wherever the source artifact provides them. False accepts are explicit: a false
  accept is worse than an abstention.
- The 19 Nov no-map script baseline is **not** a clean 40-task control: after quota failures it covered only **33/40
  unique dev3 tasks** (66 completed rows across two reps; SPA was never measured). See the supplementary artifact
  `atlas/eval/results/dev3_baseline.md` before making any baseline comparison.

## 1. Default-model dev3 shape-reuse run

Source: `atlas/eval/results/dev3_shape_gpt-6.1-sol_full_fixed.md` (plus its `.jsonl`), 21 Nov 2026,
`gpt-6.1-sol` medium, batch 4, 151 rows over phases A-D. The run used a copy of the existing dev3 map store with
all saved scripts deleted: phase A was an empty **script** library, not a cold first-contact mapping benchmark. For
sites already mapped, per-task times exclude the original mapping cost; unmappable sites can still include a failed
automap attempt. Phase wall times for this invocation: A 175 s, B 90 s,
C 121 s, D 45 s (431 s total).

| phase | what changed | n (ours) | pass | ours failed | external | false accepts | exact / shape / write | calls/task | $/task | median s | mean s | p90 s |
|---|---|---:|---:|---:|---:|---:|---|---:|---:|---:|---:|---:|
| A original | first write, empty script library | 36 | 36/36 | 0 | 4 | 0 | 0 / 0 / 38 | 2.27 | 0.0179 | 14.9 | 15.8 | 24.1 |
| B reworded | same values, reworded task | 36 | 36/36 | 0 | 2 | 0 | 0 / 30 / 8 | 1.87 | 0.0089 | 4.2 | 7.3 | 13.9 |
| C new value | same shape, new slot value | 31 | 30/31 | 1 | 2 | 0 | 0 / 12 / 21 | 2.12 | 0.0152 | 8.1 | 12.8 | 22.0 |
| D exact repeat | same task again | 36 | 35/36 | 1 | 4 | 1 | 32 / 2 / 4 | 0.25 | 0.0012 | 1.4 | 3.6 | 7.1 |

Reading the table:

- Across the four phases, 137/139 non-external rows passed; 12 rows were external. This is a dev-set result, not a
  headline accuracy claim.
- Shape reuse is the visible speedup: reworded tasks had median 4.2 s versus 14.9 s for first writes, and exact
  repeats had median 1.4 s and mean model cost $0.0012/task.
- The `exact / shape / write` path counts are the artifact's execution-path counts over all rows, including some rows
  later marked external; rows with no executable path are not represented in those three buckets.
- The one false accept was the ESO exact repeat (`1.8-metre` returned where the verified form was `1.8m`). The fix —
  exact repeats return the verifier quote when re-verification is required — landed after the affected row and is
  documented in `atlas/eval/results/fault_fixes_20261121.md`; the table above still records the original outcome.
- The remaining non-external failure in phase C was the DevDocs `includes` new-value row. dev3 was used to tune the
  system, so even the 36/36 phase rows must not be treated as external evidence.

## 2. Breadth check: new15 on Opus

Source: `atlas/eval/results/new15_20261122.md`, 22 Nov 2026. 45 live-checked tasks on 15 sites outside dev3,
written blind to the Atlas code. Model: `claude-opus` through the local Claude CLI; first-contact automap used
code-only labels; robots.txt `Disallow` and `Crawl-delay` were honored. Run wall 1854 s; Claude ledger +$5.60.

| phase | pass | false accepts | exact / shape(+intent/patched) / write | calls/task | $/task | median s | mean s | p90 s |
|---|---:|---:|---|---:|---:|---:|---:|---:|
| A first visit (site unmapped) | 29/30 | 0 | 0 / 0 / 30 | 2.43 | 0.149 | 197.8 | 225.7 | 393.6 |
| C new value (same shape) | 15/15 | 0 | 0 / 15 / 0 | 1.13 | 0.041 | 10.7 | 12.4 | 22.6 |
| D exact repeat | 30/30 | 0 | 27 / 2 / 1 | 0.40 | 0.017 | 4.0 | 7.3 | 16.6 |

Caveats:

- n=45, one run; task writers chose the sites. This is a breadth check, not an accuracy claim.
- Opus is stronger than the default `gpt-6.1-sol` arm, so these numbers do not measure the shipping default.
- First-visit latency is dominated by first-contact mapping: automap mean 197 s, max 417 s, including robots
  crawl-delays (Hacker News 30 s, arXiv 15 s). Write/run/verify means after that were about 12.7/9.0/5.7 s.
- The one failure was the GOV.UK reworded navigation task. `/search` is disallowed by robots.txt, so the map had no
  search probe and all three writes failed to find the guide. It passed in phase D with a fresh write.
- Some expected answers are short common strings, but the grader also requires the correct end URL.

## 3. Exact-replay runtime speed

Source: `atlas/eval/results/replay_bench.md`, dev3 saved scripts, two rotated rounds, no model calls in pure replay
rows. `cold_media` is the old cold-browser/media-loaded runtime; `cold` blocks media; `warm` uses the warm worker;
`warm_http` additionally uses narrow compiled HTTP replay where available.

| config | rows | pass | needs model | served by HTTP | median s | mean s | p90 s |
|---|---:|---:|---:|---:|---:|---:|---:|
| cold_media | 70 | 70/70 | 4 | 0 | 2.20 | 4.07 | 6.72 |
| cold | 70 | 70/70 | 4 | 0 | 2.09 | 2.91 | 5.30 |
| warm | 70 | 70/70 | 4 | 0 | 0.94 | 1.68 | 3.61 |
| warm_http | 70 | 70/70 | 4 | 20 | 0.73 | 1.61 | 3.58 |

Caveat: each config had 74 attempted rows; **4/74 still needed a model** and are excluded from the rows/pass/time
columns. The artifact's 74/74 same-answer and same-grade comparison includes all attempted rows. Within those rows,
warm workers cut median replay time from 2.20 s to 0.94 s, and narrow HTTP replay reduced it further to 0.73 s without
a measured answer or grade change.

## 4. Parallelism and reuse-aware batching

Source: `atlas/eval/results/parallel_bench.md`, 21 Nov 2026, dev3, `gpt-6.1-sol` medium.

### Exact replays

106 indexed tasks x 2 rounds, warm browser, HTTP replay off, arm order alternated. 12 tasks per round needed a model
in both arms (site drift/reuse refusals and Playwright timeouts), so those rows are outside the no-model pass/time
columns.

| arm | wall s, whole set (round 0 / round 1) | per-task median s | mean s | p90 s | pass (no model needed) | same answer / grade as sequential |
|---|---:|---:|---:|---:|---:|---:|
| sequential, 1 worker | 337.6 / 334.2 | 1.05 | 1.55 | 3.34 | 188/188 | - |
| batch, 4 workers, cap 2/site | 112.3 / 111.8 | 1.03 | 1.54 | 3.26 | 188/188 | 212/212 / 212/212 |

### Paid shape-reuse batch

16 phase B/C tasks, four sites, concurrency 4 / cap 2 per site.

| arm | wall s | per-task median / mean / p90 s | pass | false accepts | calls | $ billed | $ if no prompt cache |
|---|---:|---|---:|---:|---:|---:|---:|
| batch (ran first) | 31.2 | 5.80 / 6.02 / 11.35 | 16/16 | 0 | 27 | 0.1443 | 0.156 |
| sequential (ran second) | 91.9 | 5.50 / 5.74 / 12.26 | 16/16 | 0 | 27 | 0.0501 | 0.156 |

The billed-cost difference is a prompt-cache artifact: the second arm found identical prompts warm. At equal cache,
both cost $0.156.

### Reuse-aware wave ordering

10 interleaved original/new-value pairs on four sites, empty script library, concurrency 4 / cap 2 per site.

| arm | wall s | per-task median / mean / p90 s | pass | false accepts | exact / shape / write | calls | $ billed | $ if no prompt cache |
|---|---:|---|---:|---:|---|---:|---:|---:|
| reuse-aware waves (first) | 30.4 | 5.37 / 10.13 / 22.75 | 10/10 | 0 | 0 / 5 / 5 | 16 | 0.1126 | 0.133 |
| naive, all at once (second) | 46.1 | 11.74 / 13.80 / 18.81 | 10/10 | 0 | 0 / 0 / 10 | 23 | 0.1070 | 0.183 |

Reuse-aware ordering wrote once per shape and let followers reuse it; naive parallelism defeated reuse and wrote all
10 scripts. These are small samples (one rep each), but they explain why batching policy affects both cost and wall time.

## 5. Full dev3 fast-vs-sequential benchmark

Source: `atlas/eval/results/full_bench_20261121.md` plus the paired fast/sequential `.jsonl` files, 21 Nov 2026,
`gpt-6.1-sol` medium. Both arms started from empty script libraries. Fast ran first, so prompt-cache warmth favored
the sequential arm.

| arm | wall A-D | D2 wall | pass A-D | false accepts | model calls | $ billed | $ at no cache | D2 exact-http / exact / other | D2 median / mean / p90 s |
|---|---:|---:|---:|---:|---:|---:|---:|---|---|
| fast (`--batch 4`, workers/spec/match-batch/http-wide) | 795 s | 91 s | 131/151 | 0 | 281 | 2.08 | 2.14 | 16 / 17 / 7 | 1.0 / 7.0 / 7.0 |
| sequential defaults | 2630 s | 370 s | 132/151 | 0 | 297 | 1.78 | 2.29 | 10 / 23 / 7 | 1.1 / 9.2 / 7.4 |

Caveats:

- This is a speed comparison under the raw 151-row count, before the later fault-only external-row accounting used in
  section 1. It is not the current accuracy scoreboard.
- The 3.3× reduction in wall time is for the bundle of batching, warm workers, speculation, batch matching and wider
  HTTP replay, not the effect of batching alone.
- Paired grades differed on **3/151 rows**: Godot signals passed only in fast, while the Hamlet reworded/new-value rows
  passed only sequentially. With one run per configuration, the cause of these differences is not established.
- Fast-arm per-task B/C latencies are flattering because the batch match call can finish before a task's clock starts;
  the whole-phase wall times above include that work and are the honest comparison.
- The billed-cost ordering is reversed at equal cache. Fast cost more as billed because it ran first; at no cache it
  used fewer calls and cost slightly less.

## 6. Early Opus validation on pre-mapped dev3 sites

Source: `atlas/eval/results/dev3_script_opus.md`, 19 Nov 2026. This was the first full evidence that model-written,
map-grounded verification could work. It used Claude Opus with pre-built maps, so it is not the current default-model
result and its per-task latency excludes mapping.

| arm | model | n | accuracy | false accepts | run errors | mean s | median s | p90 s | mean LLM calls | mean writes | total $ | $/task |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| model-written script, pre-mapped, verified | claude-opus | 40 | 37/40 (92%) | 0 | 3 | 16.0 | 12.0 | 28.8 | 2.12 | 1.12 | 3.9541 | 0.0989 |

One-time mapping for those dev3 sites cost $5.4116 and took 112.5 summed site-minutes (crawl + label + verify)
across 30 attempts, yielding 28 usable maps. The three misses were two unmappable
bot-blocked sites (adaic.org, linux.die.net) and the MySQL MEDIUMINT verifier-parse bug. The parse bug was fixed and
its targeted rerun passed, but the original 37/40 table is preserved here. dev3 is still a development set.

## What may be claimed now

Supported, narrow statements:

1. On the tuned dev3 set, the current default-model shape-reuse system passed 137/139 non-external rows in the fixed
   run, with one recorded false accept that has since been fixed in code.
2. Exact replay is much faster than first writes in the dev3 evidence: median 1.4 s in the shape run, and median
   0.73-0.94 s in the controlled replay runtime bench depending on whether HTTP replay is included.
3. Parallelism reduced wall time about 3x in the controlled exact-replay and paid shape-reuse benches without measured
   answer/grade changes; reuse-aware batch ordering avoided duplicate writes in a small sample.
4. new15 shows breadth across 15 additional site types on Opus, including login, SPA, AJAX and documentation sites.

Not supported yet:

- "Atlas is X% accurate" as a product claim.
- "Atlas beats browser_use" or any competitor claim from these artifacts.
- Any claim based on the incomplete no-map baseline, heldout3, or the historical pre-Atlas cascade documents.
