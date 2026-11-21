# Speed round, 21 Nov 2026 (t3/atlas-speed = store + parallel + calls + http)

Small benches, one rep each, dev3 only, gpt-6.1-sol medium. Indicative, not an accuracy claim.

| mechanism | switch | result | verdict |
|---|---|---|---|
| Worker pool + reuse-aware batch runner | `ATLAS_WORKERS=4`, `atlas.batch.solve_batch` | replays 336 s → 112 s for 188 rows, same answers 212/212; 16 B/C tasks 92 s → 31 s; empty library: leaders-then-followers halves writes (10 → 5) | keep |
| Speculative shape run during the match call | `ATLAS_SPEC=1` | 10 B/C tasks mean 22.9 → 14.9 s (6.2 vs 8.5 s without the shared miss), $0 extra, 0 FA | keep; benefit small when reuse is already ~4.6 s |
| Speculative write during the match call | `ATLAS_SPEC_WRITE=1` | used 2 of 4, wasted $0.012 twice | opt-in, needs rows |
| Batch match (one call per site and wave) | `ATLAS_MATCH_BATCH=1` | 52/54 same shape and values; combined run 27 → 23 calls, wall time unchanged | keep inside solve_batch only |
| Parallel first writes | `ATLAS_WRITES_PARALLEL=2` | no speed gain, +22% $ | drop |
| Wider HTTP replay | `ATLAS_HTTP_WIDE=1` | 10/37 → 18/37 compiled, 74/74 same answers, new rows 0.64 s vs 0.88 s warm browser | keep behind switch until a soak run fires the canary |
| Postgres-ready store | `ATLAS_DB_URL=postgresql://…` | real Postgres 16.2 (embedded): migration of both DBs, search agrees 40/40 on top-8; store calls 29 ms → 79 ms median locally | ready for RDS |

## Combined run (all switches on, 16 phase B/C tasks, 4 sites)

See `combined_bench_paid.md`. par (solve_batch, 4 workers, batch match) 31.9 s vs seq 88.3 s; 16/16 both, 0 false
accepts, same answers 16/16; 23 vs 27 calls. The extra switches add nothing to wall time on top of the pool here:
the batch match call sits on each wave's critical path, and shape reuse on these sites is already ~4.6 s per task.
Billed $ differ mainly by prompt-cache order (par runs first), not by mechanism.
