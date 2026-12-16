# Atlas Compass first-visit latency autopsy — 8 Dec 2026

Generated offline by `atlas/tools/first_visit_autopsy.py`. No model or network calls were made. Input rows came from the local saved runs under `C:\Users\epicd\Projects\computeruseoptimisation\atlas\eval\results` and per-call ledgers in `~/.cu-optimisation`. Reproduce with `python atlas/tools/first_visit_autopsy.py --results-root <local atlas/eval/results> --out atlas/docs/research/first_visit_autopsy_20261208.md`.

## 0. Scope, attribution, and caveats

- **Core baseline:** pass-0 rows with real model work from `hv4_final_20261208`, `wave5_hv3_20261208`, and `exp_base61_20261208` — **51 first visits**. The zero-cost approval-gated safety rows are excluded because they never start Compass work.
- `fix_v4dev_20261208` is a targeted four-task development rerun, so it is evidence for failure modes but not in the core distribution. `exp_sol62` and `exp_lunaver` are comparison arms.
- Ledger rows are completion-stamped to whole seconds for these Compass calls. The eval rows are strictly sequential and row-level planner/leaf call counts reconcile exactly, so calls were partitioned contiguously in ledger order. Leaf `traces[].started_at` is actually the action completion timestamp; leaf start is reconstructed as completion minus `latency_s`.
- Reconstructed stage intervals cover median 98.8% of wall time (mean 98.5%). The uncovered residue is reported as idle/orchestration overhead. Parallel leaf stages are collapsed into one critical-path stage at each instant; the priority rule is in the script.
- Validation: planner+leaf ledger call counts matched row counts exactly in every run; contiguous type counts also matched, per-row ledger USD matches row USD within rounding, and every assigned call completion estimate lies inside its task wall window within ±0.75s.

## 1. Headline

Across the pooled Sol 6.1 core, first visits are **22.48s median / 30.63s mean / 57.68s p90** and **$0.0472 median / $0.0557 mean** per task, with 43/51 graded passes. In the two cold/warm runs, pass-1 warm repeats are 0.91s median / 4.48s mean and $0.0000 median / $0.0046 mean; only 5/36 warm rows spent anything, and those are cache/plan-miss tails. This report therefore uses pass_index 0 only.

The first-visit critical path is overwhelmingly **LLM latency**, not browser time: first planner + first-shot writer + first-shot verifier + extra planner/retries account for the large majority of wall time. Browser execution is a small single-digit share on these mostly static pages.

## 2. Run inventory

| run | n | pass | wall med | wall mean | wall p90 | $ med | $ mean | $ p90 |
|---|---|---|---|---|---|---|---|---|
| hv4_final | 17 | 12/17 | 26.86 | 33.14 | 58.86 | $0.0426 | $0.0457 | $0.0785 |
| wave5_hv3 | 17 | 16/17 | 23.99 | 30.08 | 43.05 | $0.0479 | $0.0648 | $0.1259 |
| exp_base61 | 17 | 15/17 | 21.53 | 28.67 | 61.48 | $0.0472 | $0.0565 | $0.0952 |
| exp_sol62 | 17 | 15/17 | 29.77 | 35.60 | 84.67 | $0.0692 | $0.0919 | $0.1686 |
| exp_lunaver | 17 | 16/17 | 20.25 | 25.39 | 39.49 | $0.0251 | $0.0273 | $0.0562 |
| fix_v4dev | 4 | 3/4 | 20.58 | 30.35 | 60.72 | $0.0472 | $0.0509 | $0.0774 |

Here `n` counts model-working first visits only. The 18-task comparison suites each contain one zero-cost approval-control row; it is excluded here but included when raw suite accuracy is explicitly stated below.

## 3. First-visit wall-time anatomy (pooled Sol 6.1 core)

Shares are sums of per-task critical-path seconds divided by summed wall time. Median/mean/p90 are per-task values with zero included when a stage did not occur. Retry browser time is estimated by splitting receipt `exec` equally across writer shots because receipts expose only aggregate `exec`.
| stage | median s/task | mean s/task | p90 s/task | share of wall |
|---|---|---|---|---|
| Planner, first turn | 9.85 | 10.56 | 15.31 | 34.5% |
| Writer, first shot | 6.34 | 6.91 | 9.09 | 22.6% |
| Script/browser, first shot | 0.75 | 1.05 | 1.46 | 3.4% |
| Verifier, first shot | 2.21 | 2.63 | 4.46 | 8.6% |
| Retries / extra shots | 0.00 | 3.60 | 14.56 | 11.8% |
| Extra planner turns | 0.00 | 4.22 | 18.13 | 13.8% |
| Leaf prep (intent/automap/reuse/map context) | 0.31 | 0.81 | 2.41 | 2.6% |
| Leaf store + other | 0.12 | 0.41 | 1.10 | 1.3% |
| Compute + finish validation | 0.01 | 0.03 | 0.04 | 0.1% |
| Idle / orchestration overhead | 0.36 | 0.42 | 0.87 | 1.4% |

Direct model-call/retry-path stages together are **91.1% of wall**; browser first-shot execution is **3.4%**.

## 4. First-visit cost anatomy (pooled Sol 6.1 core)

| stage | median $/task | mean $/task | p90 $/task | share of $ |
|---|---|---|---|---|
| Planner, first turn | $0.0081 | $0.0084 | $0.0114 | 15.1% |
| Writer, first shot | $0.0090 | $0.0135 | $0.0237 | 24.2% |
| Verifier, first shot | $0.0153 | $0.0200 | $0.0340 | 35.9% |
| Writer retries | $0.0000 | $0.0071 | $0.0281 | 12.8% |
| Verifier retries | $0.0000 | $0.0022 | $0.0091 | 3.9% |
| Extra planner turns | $0.0000 | $0.0045 | $0.0173 | 8.1% |

Aggregated cost shares: planner **23.2%**, writer **37.0%**, verifier **39.8%**. The verifier is expensive despite tiny outputs because every evidence/excerpt input token is uncached.

**5x feasibility floor.** The initial planner plus first-shot writer alone are 17.13s median / 17.47s mean of critical-path time. A 5x faster version of the current pooled median would be 4.50s, so even deleting every verifier, browser, retry, and finish-repair second cannot reach the latency target while preserving the current planner→LLM-writer path. The 5x latency path must remove or sharply shrink planner/writer generation itself (deterministic end-to-end routing/templates, much shorter outputs, and/or a measured faster serving tier). Cost is easier: 5x cheaper than the pooled median is $0.0094; the Luna arm is already $0.0251 median, but still not at that floor without removing writer/verifier input work.

## 5. Ranked causes of extra calls

- **Extra planner turns:** 27 calls beyond the first across 51 tasks. Main recorded classes: ungrounded/literal finish result ×14, finish dependency not satisfied ×13.
- **Retried leaf shots:** 13/92 leaves used more than one writer or verifier call; this produced 17 extra writer calls and 11 extra verifier calls. Failure events before those retries: verifier schema/type rejection ×6, verifier wrong-value/scope rejection ×4, script/runtime error ×4, grounding/provenance error ×3, verifier missing-evidence rejection ×3, external/site error ×2.
- **Compute errors:** 6 failed compute traces; top: function max failed ×3, function date_iso failed ×2, syntax Lambda is not allowed ×1.
- **Abstains:** 7/51 first visits ended abstained. These are often the downstream result of external blocks/no verified leaf evidence or exhausted finish repairs, not a separate model-call cause.

Verifier rejection classes are deliberately split because they have different fixes. `wrong-value/scope` events are mostly true extraction errors; `missing-evidence` events are strict grounding/evidence-coverage failures that can be false-positive-like when the returned rows were right but the observation omitted one row; `schema/type` events are locally checkable contract failures and should never need a verifier round-trip.
Of the 13 verifier rejection events, 3 are false-positive-like evidence-coverage misses, 6 are deterministic schema/type failures, and 4 are substantive wrong-value/scope failures. Thus classic verifier false fails are a real but secondary cost; preventable retries are mostly schema/contract handling and repeated no-progress loops.
Representative verifier-led retry reasons:
- S1_netlib_lapack_release_gap: shot 1: verifier: The returned 3.12.0 date is a DARPA clearance date, not the release date; the page explicitly states “Release date: 11/24/23.” The earlier-page grounding for 3.10.0 and 3.11.0 cites last-updated dates rather than establishing release dates..
- M5_lapack_4version_timeline: shot 1: verifier: The 3.12.1 release date does not match the explicitly displayed “08/01/25”; the returned value instead matches the page’s Last updated date. The other dates also need verification as release dates rather than update timestamps.. Next: Return
- M4_boost_multiversion_history: shot 1: verifier: The release date matches, but new_libraries_text includes unrelated summary sections, the downloads table, and release metadata before the requested section.. Next: Extract only from the exact heading 'New Libraries' in the release notes thro
- L2_sourceware_valgrind_libffi_cross_dir: shot 1: verifier: The evidence verifies all fields for the first three files, but does not show the valgrind-3.22.0.tar.bz2 row, so its date and size cannot be verified.. Next: Read the directory listing row for valgrind-3.22.0.tar.bz2 and capture its full fil
Representative finish refusal reasons:
- **finish dependency not satisfied:** S1_netlib_lapack_release_gap: finish terminal dependencies not satisfied: failed: dependency unsuccessful: calc-1 (failed)
- **ungrounded/literal finish result:** S1_netlib_lapack_release_gap: finish refused: final result contains literal or ungrounded values at $; use references to verified leaf output or grounded compute results (for composite/interval labels like 'a_to_b', build them in compute with an f-string citing grounded values)
Representative compute errors:
- **function date_iso failed:** S1_netlib_lapack_release_gap: function date_iso failed: date value '06/28/21' is not a supported ISO/RFC/English date
- **syntax Lambda is not allowed:** S2_valgrind_archive_audit: syntax Lambda is not allowed
- **function max failed:** M3_exim_4release_timeline: function max failed: max expects a list

## 6. Token anatomy

| model | stage | effort | calls | input med | cached med | uncached med | uncached share (sum) | output med | latency med s | $ med/call |
|---|---|---|---|---|---|---|---|---|---|---|
| gpt-6.1-sol | planner | low | 51 | 4159 | 3354 | 812 | 20.6% | 592 | 10.05 | $0.0081 |
| gpt-6.1-sol | planner | medium | 27 | 5137 | 3354 | 1783 | 37.7% | 524 | 8.89 | $0.0089 |
| gpt-6.1-sol | verifier | low | 96 | 5208 | 0 | 5190 | 96.0% | 56 | 2.13 | $0.0110 |
| gpt-6.1-sol | writer | low | 88 | 3625 | 1769 | 1882 | 53.9% | 338 | 6.37 | $0.0073 |
| gpt-6.1-sol | writer | medium | 17 | 9933 | 1769 | 8164 | 82.8% | 554 | 9.61 | $0.0207 |

Per-task totals (including retries and extra planner turns):
| stage | input med | cached med | uncached med | uncached mean | uncached p90 | uncached share (sum) | output med | output mean |
|---|---|---|---|---|---|---|---|---|
| planner | 4226 | 3354 | 1031 | 1891 | 4026 | 27.4% | 713 | 866 |
| writer | 4049 | 1769 | 2398 | 6210 | 13542 | 63.5% | 521 | 783 |
| verifier | 7559 | 0 | 7559 | 10555 | 18125 | 96.0% | 26 | 98 |

Interpretation: the planner has a stable cached prefix around 3.35k tokens (goal/observation delta is uncached); the writer has a stable cached prefix around 1.77k tokens (map context/start-page digest/task/repair feedback is uncached); verifier input is almost entirely uncached because it is dominated by per-run page evidence, output rows and task-specific contract text. Verifier outputs are often only 13 tokens on a pass, so verification cost is input-dominated, not generation-dominated. The Sol ledger rows are consistent with input at $2/M, cached input at $0.1/M, and output at $10/M.

Prompt-cache anomaly: all 105 core writer calls split into low-effort first writes and medium-effort retries. The 17 writer retries cost $0.3646 in total ($0.0071 mean per first visit), but none reuses more than the fixed 1,769-token writer prefix even though most of the first-write map context is stable and feedback is appended after it. If that stable prefix were cached at the observed $0.1/M cached-input rate instead of the $2/M uncached rate, the direct input-price saving would be about $0.0018 mean per first visit before any latency benefit. Repeated verifier inputs do cache when the evidence is byte-identical, so this is a writer prompt-layout/effort-invalidation problem rather than proof that user-input caching never works.

## 7. Latency vs output tokens

Univariate fit `latency = intercept + output_tokens / tokens_per_s`, by model/stage/effort. This is descriptive, not causal: verifier latency also depends on uncached evidence input, and medium effort includes reasoning tokens.
| model | stage | effort | n | intercept | fit tok/s | median out/lat tok/s | R² | mean output tok | mean latency |
|---|---|---|---|---|---|---|---|---|---|
| gpt-6-luna | verifier | low | 32 | 0.48s | 124.9 | 76.0 | 0.86 | 92 | 1.22s |
| gpt-6.1-sol | planner | low | 72 | 1.17s | 67.0 | 59.6 | 0.98 | 638 | 10.71s |
| gpt-6.1-sol | planner | medium | 32 | 2.38s | 75.8 | 55.6 | 0.97 | 428 | 8.02s |
| gpt-6.1-sol | verifier | low | 104 | 1.58s | 85.3 | 26.0 | 0.69 | 53 | 2.19s |
| gpt-6.1-sol | writer | low | 126 | 0.99s | 64.1 | 54.9 | 0.95 | 351 | 6.47s |
| gpt-6.1-sol | writer | medium | 20 | -2.37s | 43.8 | 57.5 | 0.54 | 535 | 9.85s |
| gpt-6.2-sol | planner | low | 17 | 0.92s | 79.3 | 74.5 | 0.82 | 616 | 8.68s |
| gpt-6.2-sol | planner | medium | 14 | 0.81s | 69.1 | 69.3 | 0.74 | 662 | 10.39s |
| gpt-6.2-sol | verifier | low | 37 | 1.21s | 99.2 | 13.7 | 0.59 | 47 | 1.68s |
| gpt-6.2-sol | writer | low | 34 | 0.76s | 66.5 | 58.9 | 0.73 | 396 | 6.71s |
| gpt-6.2-sol | writer | medium | 10 | 0.08s | 57.4 | 57.4 | 0.82 | 659 | 11.56s |

## 8. Comparison arms already measured

| run | pass | wall med | wall mean | $ med | $ mean | planner $ mean | writer $ mean | verifier $ mean |
|---|---|---|---|---|---|---|---|---|
| exp_base61 | 15/17 | 21.53 | 28.67 | $0.0472 | $0.0565 | $0.0103 | $0.0236 | $0.0225 |
| exp_sol62 | 15/17 | 29.77 | 35.60 | $0.0692 | $0.0919 | $0.0288 | $0.0382 | $0.0249 |
| exp_lunaver | 16/17 | 20.25 | 25.39 | $0.0251 | $0.0273 | $0.0087 | $0.0174 | $0.0011 |

Paired same-task deltas for `exp_lunaver - exp_base61`: **$0.0292 mean / $0.0245 median saved per task**, and **3.28s mean / 0.58s median saved**. The direct verifier-stage component is $0.0214 mean; the remainder is downstream writer/planner/retry movement, so the total is an arm-level effect rather than a pure price-sheet effect. Counting the zero-work approval control, raw pass-0 accuracy is 17/18 for Luna vs 16/18 for base; among model-working rows the table shows 16/17 vs 15/17. This is promising but not yet an accuracy proof.
Paired `exp_sol62 - exp_base61` is the wrong direction for speed/cost: +$0.0354 mean cost and +6.94s mean wall. Sol 6.2 should not be the default fast path on this evidence.

## 9. Ranked concrete changes

Savings are per first visit unless stated. ‘Measured’ rows use paired run data; ‘estimate’ rows use the stated assumption and the pooled baseline. They are not additive without care: deterministic extraction removes some verifier input, and Luna makes remaining verifier input cheap.
| rank | change | time saving | $ saving | assumptions / evidence |
|---|---|---|---|---|
| 1 | Use `gpt-6-luna` as verifier (`ATLAS_VERIFY_MODEL`), keeping Sol writer/planner | 3.28s mean / 0.58s median | $0.0292 mean / $0.0245 median | Measured paired hv3 arm; direct verifier component $0.0214 mean, remainder is downstream retry movement; raw accuracy 17/18 vs 16/18, not a claim set |
| 2 | Deterministic/static listing route for Apache-style `pre` and simple table indexes: template extraction + deterministic schema/grounding validation, with planner bypass where the whole task is one covered leaf and LLM fallback otherwise | ≈4.77s mean upper-scale estimate | ≈$0.0167 mean estimate | Assumes 50% coverage of first-shot writer+verifier work and excludes additional planner-bypass upside; 23/51 tasks are single extract_records leaves, 32/51 are all-extract_records, and the generated-script corpus has 77/106 row/table/pre extraction bodies |
| 3 | Remove finish-wiring/compute repair loop: stricter planner schema/examples, allow safe date parsing, normalize composite labels in compute | ≈3.38s mean at 80% elimination | ≈$0.0036 mean at 80% elimination | Measured extra-planner mean is 4.22s and $0.0045; concentrated in finish_wiring/compute_expression tails |
| 4 | Compact planner output schema (drop prose/repetition; emit compact refs) at unchanged behavior | ≈5.17s mean at 40% fewer output tokens | ≈$0.0035 mean at 40% fewer output tokens | Uses pooled planner low-effort fit 67.0 tok/s; output token reduction, no input saving assumed |
| 5 | Shrink verifier evidence to answer rows/quote windows and stable per-field evidence rather than broad page excerpts | ≈0.5–1.5s mean (assumption) | ≈$0.0106 mean on Sol verifier at 50% input reduction | Measured mean verifier input is 10993 tokens/task; cost saving is robust, but latency benefit is uncertain because output is tiny and input size did not explain much latency variance |
| 6 | Fix writer-retry prompt-cache layout: keep effort/cache namespace stable or make the immutable first-write context an explicit cacheable prefix | unknown; likely small-to-moderate prefill saving | ≈$0.0018 mean direct input-price saving | Observed writer retries cost $0.0071 mean; all 17 retries are medium while first writes are low and reuse only the fixed 1,769-token prefix; assumes stable context really is cacheable |
| 7 | Validate output schema locally before verification and circuit-break repeated identical verifier failures; replan/fallback instead of shot 3 | ≈0.60s mean serial-LLM upper estimate; mostly p90/tail | ≈$0.0013 mean upper estimate | Evidence: 6 schema/type verifier rejections and 3 repeated-identical three-shot loops in 51 tasks; estimate removes only shot-3-and-later writer/verifier work in those loops |
| 8 | Shrink and structure writer map context/retry feedback: host-level stable context first, task delta last; cap repetitive page dumps | ≈0.5–1.5s mean (assumption) | ≈$0.0037 mean at 30% less uncached writer input | Measured mean uncached writer input is 6210 tokens/task including retries; latency benefit uncertain because output generation dominates the writer fit |
| 9 | Deduplicate/inflight-cache automap and map-context preparation per host across parallel leaves | ≈0.3–2s on unmapped multi-leaf tasks | $0 | Automapping is CPU/browser/local work, not LLM cost; biggest effect on xiph-style parallel abstains |
| 10 | Measure a priority/fast serving tier for planner+writer before adopting it | unmeasured; potentially 2–5s mean if queue/prefill tails vanish | unknown price delta | No local measurement; writer p90 is far above median, but much of that tail is genuine output length, so this must be benchmarked rather than assumed |

## 10. What not to do

- Do not make Sol 6.2 the default: the paired Sol 6.2 run is slower and more expensive at no measured accuracy gain.
- Do not attack browser execution first. It matters in a few large/changelog tails, but the median browser first shot is sub-second.
- Do not judge this on warm repeats. Warm plan replay already removes nearly all model work; the target is the cold critical path.

## 11. Diagnostic notes and examples

Abstain examples:
- S1_netlib_lapack_release_gap: status='abstained', expected 'completed' | missing or unparseable JSON result payload: None | provenance: evidence token 'Version 3.10.0' missing from harness page/quote evidence | provenance: evidence token 'Version 3.1
- M2_xiph_3dir_audio_audit: status='abstained', expected 'completed' | missing or unparseable JSON result payload: None | provenance: only 0 distinct verified URLs, required >= 3 | provenance: required host 'downloads.xiph.org' not in verified URLs
- L3_redis_4release_byte_growth_audit: status='abstained', expected 'completed' | missing or unparseable JSON result payload: None
- L5_rsync_xiph_cross_site_series: status='abstained', expected 'completed' | missing or unparseable JSON result payload: None | provenance: only 1 distinct verified URLs, required >= 2 | provenance: required host 'downloads.xiph.org' not in verified URLs
- S5_neg_busybox_99: status='abstained', expected 'completed' | missing or unparseable JSON result payload: None

The v4 development rerun (`fix_v4dev`) still shows the LAPACK `date_iso` compute parse problem and xiph redirect handling evidence; use it as a small regression set, not as a latency distribution.
