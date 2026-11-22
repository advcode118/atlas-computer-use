# Full dev3 benchmark, speed branch, 21 Nov 2026

t3/atlas-speed, gpt-6.1-sol medium, dev3 phases A–D (151 rows) plus a second exact-repeat pass (D2, 40 rows).
Each arm starts from an empty script library (own store copy). Fast ran first, so prompt-cache warmth favours seq.

- **fast**: `--batch 4`, ATLAS_WORKERS=4, ATLAS_SPEC=1, ATLAS_MATCH_BATCH=1, ATLAS_HTTP_WIDE=1
- **seq**: today's defaults, one task after another (warm worker, HTTP replay as before)

| | fast | seq |
|---|---|---|
| wall time A / B / C / D | 301 / 161 / 184 / 149 s | 1040 / 588 / 645 / 357 s |
| **wall time A–D** | **795 s (13.3 min)** | **2630 s (43.8 min)** — 3.3x |
| D2 wall time | 91 s | 370 s — 4.1x |
| pass A / B / C / D | 34/40, 34/38, 29/33, 34/40 | 33/40, 35/38, 30/33, 34/40 |
| pass A–D | 131/151 | 132/151 |
| false accepts | 0 | 0 |
| model calls (ledger) | 281 | 297 |
| $ billed | $2.08 (5% of input cached) | $1.78 (35% cached) |
| $ at no cache | $2.14 | $2.29 |
| D2 path exact-http / exact / other | 16 / 17 / 7 | 10 / 23 / 7 |
| D2 median / mean / p90 | 1.0 / 7.0 / 7.0 s | 1.1 / 9.2 / 7.4 s |

Per-task latency (from the .md files): A median 16.2 vs 16.7 s, B 3.7 vs 8.0 s, C 6.6 vs 9.9 s, D 1.4 vs 1.6 s.
Caveat: in the fast arm the batch match call runs before each task's clock starts, so per-task B/C times are
flattering; the wall times above include it and are the honest comparison.

Read: same accuracy and zero false accepts in both arms (±1 task is run noise); the speed-up is wall time from
running four tasks at once, not faster single tasks. Billed $ is higher for fast only because it ran first and
missed the prompt cache; at equal caching it is slightly cheaper (fewer calls from batch match).

Both arms are below the 20 Nov run 2 (A 36/40, D 36/40). The shared misses are site drift or rules, not the speed
work: fileformat.info (2 tasks) and MIT Hamlet fail in both arms; guru99 register refuses by design (password rule);
adaic.org and linux.die.net have no map. Godot signals passed only in fast.

Files: dev3_shape_gpt-6.1-sol_full_{fast,seq,fast_d2,seq_d2}.{jsonl,md}
