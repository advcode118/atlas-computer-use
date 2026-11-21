# Parallel runs: worker pool + reuse-aware batch runner (21 Nov, dev3, gpt-6.1-sol medium)

Built: `ATLAS_WORKERS=N` (runtime.py `_Pool`, default 1 = as before) keeps N warm worker processes, each killed and
respawned on its own timeout/crash. `atlas/batch.py` `solve_batch(tasks, model, concurrency=4, per_site=2)`.
`store.conn()`: WAL + 30 s busy timeout. `run_script` hands the cookie file to the script's env instead of
`os.environ` (threads could otherwise give one site's cookies to another site's run). Bench: `eval/parallel_bench.py`.

**1. $0 exact replays** (106 indexed tasks x 2 rounds, warm browser, HTTP replay off, arm order alternated)

| arm | wall s, whole set (r0 / r1) | per-task median s | mean s | p90 s | pass (no model needed) | same answer / grade as seq |
|---|---|---|---|---|---|---|
| seq, 1 worker | 337.6 / 334.2 | 1.05 | 1.55 | 3.34 | 188/188 | - |
| batch, 4 workers, cap 2/site | 112.3 / 111.8 | 1.03 | 1.54 | 3.26 | 188/188 | 212/212 / 212/212 |

12 tasks per round (fileformat.info x6, MySQL JSON x3, Godot signals x2, ESO x1) needed a model call in **both** arms
(site drift / reuse check refused; 60 s and 30 s Playwright timeouts), so they are left out of the time columns above.
Peak concurrency was 4 overall and 2 per site. No `database is locked`, no 429/bot pages, and per-task time did not rise.

**2. Paid, 16 phase B/C tasks** (ffmpeg, CommonMark, Erlang, MS Learn; run-2 library, these tasks' own exact-repeat rows removed)

| arm | wall s | per-task median / mean / p90 s | pass | false accepts | calls | $ (billed) | $ if no prompt cache |
|---|---|---|---|---|---|---|---|
| batch (ran first) | **31.2** | 5.80 / 6.02 / 11.35 | 16/16 | 0 | 27 | 0.1443 | 0.156 |
| seq (ran second) | 91.9 | 5.50 / 5.74 / 12.26 | 16/16 | 0 | 27 | 0.0501 | 0.156 |

**3. Paid, does the wave order save writes?** Empty library on 4 sites, 5 (original, new value) pairs of the same
shape, interleaved, both arms concurrency 4 / cap 2.

| arm | wall s | per-task median / mean / p90 s | pass | FA | exact / shape / write | calls | $ billed | $ if no prompt cache |
|---|---|---|---|---|---|---|---|---|
| reuse-aware waves (first) | **30.4** | 5.37 / 10.13 / 22.75 | 10/10 | 0 | 0 / 5 / 5 | **16** | 0.1126 | **0.133** |
| naive, all at once (second) | 46.1 | 11.74 / 13.80 / 18.81 | 10/10 | 0 | 0 / 0 / 10 | 23 | 0.1070 | 0.183 |

Concurrency cut wall time about 3x for replays (336 s to 112 s) and for shape reuse (92 s to 31 s). Answers,
grades and per-task times stayed the same, with 0 false accepts. The billed $ gap in table 2 comes from prompt caching:
the arm that ran second found the first arm's identical prompts cached (82% vs 9% of input tokens). At equal cache
the two arms cost the same, $0.156 each, because the tokens are the same. Naive parallelism really does defeat reuse: with an
empty library every task wrote (10 writes), while leader-then-followers wrote once per shape and the followers
reused it (5 writes + 5 shape reuses). That cost 30% fewer calls, 27% less uncached spend, and 34% less wall time, even though the naive arm
had the warm cache. Heuristic: a task's "skeleton" (quoted strings, numbers and capitalised words blanked out);
per site, ready reuses plus one leader per skeleton run first, and the rest wait for that site's first wave.
A rewording that changes the skeleton just becomes another leader, so the worst case is no worse than naive.
Spend from the rows: $0.414. The sample is small (one rep each, 16 and 10 tasks).
