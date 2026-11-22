# Calls experiment: batch match, speculative overlap, parallel first writes (21 Nov, gpt-6.1-sol medium, dev3)

Code: `atlas/scriptgen.py` (all off by default), tests `tests/test_calls.py` (17, offline), bench `eval/calls_bench.py`.
Rows: `calls_bench_match.jsonl`, `calls_bench_spec.jsonl`, `calls_bench_writes.jsonl`. Spend in rows: $0.809
($0.121 match, $0.237 spec, $0.451 writes).

## 1. Batch match (`ATLAS_MATCH_BATCH=1` + `prematch(tasks)`), matching only, no browser

54 B+C tasks that template_fill cannot fill, 25 sites (1-4 tasks per batch, mean 2.2), library = phase A shapes.

| arm | tasks | hits | picks the base task's shape | s per task median / mean / p90 | $ per task |
|---|---|---|---|---|---|
| per-task `_match` | 54 | 42 | 42/50 | 2.3 / 2.6 / 3.6 | 0.00124 |
| `match_batch` per site | 54 | 42 | 42/50 | 1.4 / 1.7 / 2.6 | 0.00100 |

Same shape key 54/54, same key and params 52/54. The two differences are both verbatim spans of the task
("React JSX" vs "React"; "every reserved and contextual C# keyword" vs "reserved and contextual C# keyword"), and the
verifier checks either run. The batch call itself takes 3.0 s median (vs 2.3 s), so it only saves time when a batch
runner matches a site's tasks up front; a single task gets no gain.

## 2. Speculative overlap (`ATLAS_SPEC=1`, `ATLAS_SPEC_WRITE=1`), end to end, 10 B/C tasks, order alternated

| arm | n | pass | false accepts | abstain | shape / write | calls/task | $/task (wasted) | s median / mean / p90 |
|---|---|---|---|---|---|---|---|---|
| off | 10 | 9/10 | 0 | 1 | 7 / 3 | 2.40 | 0.0107 (0) | 7.7 / 22.9 / 14.9 |
| spec | 10 | 9/10 | 0 | 1 | 7 / 3 | 2.60 | 0.0130 (0.0024) | 5.4 / 14.9 / 9.8 |

Without the one task that failed in both arms (fileformat heart, 153 s vs 93 s, which is noise): 7.6 / 8.5 / 9.5 s
off vs 5.4 / 6.2 / 8.2 s spec. Speculative run (code picks the closest shape whose example values are all verbatim in
the task, runs it during the match call): fired 6 times, used 6 of 6, saved 1.1 to 3.1 s each (mean 2.3 s), $0.
Speculative write (when there is no such guess): used 2 of 4 (saved 5.2 s and 2.6 s); wasted 2 of 4 when the shape
won, $0.012 each.

## 3. Parallel first writes (`ATLAS_WRITES_PARALLEL=2`), empty library, 8 A tasks, order alternated

4 tasks needed a repair in run 2 and 4 did not (chosen that way, so the gain is not understated).

| arm | n | pass | false accepts | abstain | calls/task | $/task (wasted) | s median / mean / p90 |
|---|---|---|---|---|---|---|---|
| sequential | 8 | 6/8 | 0 | 2 | 2.50 | 0.0254 (0) | 19.2 / 27.4 / 48.1 |
| 2 writers | 8 | 7/8 | 0 | 1 | 3.25 | 0.0310 (0.0076) | 19.9 / 28.1 / 46.3 |

## 4. Batch verify

`verify_batch` exists as an offline design with one test and is not wired in. A run passes only if its own entry
passes and its quoted span is on its own page and overlaps its own answer. A missing entry is a fail that gets
re-verified alone.

## Reading

The speculative shape run is the clear win. It saves about 2.3 s of the 10 s shape reuse at no cost, because it is
the same script with the same values the matcher then confirms, so it adds no new way to accept a wrong answer:
**keep, turn on**. Batch match agrees with per-task matching on every shape and on 52 of 54 slot fills, at 80% of
the cost. It is worth turning on only inside a per-site batch runner (the parallel experiment's `batch.py`), where
the 2.3 s match leaves the per-task path. The speculative write trades $0.012 per wasted write for 2.6 to 5.2 s on
the tasks that do write. That is too few rows to judge, so keep it off and opt-in. Parallel first writes added 22%
in $ and saved no time on these 8 tasks: both candidates still run one after the other in the single warm browser,
and a 30 s Playwright timeout on candidate 1 blocks candidate 2 (crummy, mysql). The one extra pass (archlinux) is
within noise: **drop**, or retest only with two browser workers. No mechanism added a false accept (0 in every arm).
