# Store backend: SQLite or shared Postgres (21 Nov, $0, offline)

Switch: `ATLAS_DB_URL=postgresql://...` uses Postgres. When it is unset, the store uses the SQLite file at `ATLAS_DB`
and behaves as before. Any file you name explicitly (`ATLAS_DB`, or `store.DB = copy` as the benches and tests do)
wins over the URL, and a one-line warning goes to stderr. That means a bench working on a copy can never write the
shared DB. The only exception is `store.log_run`: run rows go to `ATLAS_DB_URL` whenever it is set.

| check | SQLite | real Postgres 16.2 (embedded, this PC) |
|---|---|---|
| `python -m pytest -q` | 108 passed, 9 skipped (PG variants) | 117 passed |
| new store tests (`tests/test_store_backend.py`) | 15 | 24 (same 9 backend tests run on PG too) |
| migrate copy of `data/atlas.db` | n/a | 99 versions, 32 active, 41 scripts (41 with code), 197 events, 33.6k FTS rows, 2.3 s |
| migrate copy of `data/atlas_shape_eval.db` | n/a | 53 shapes (53 with code), 106 task_index, 2.2 s; a re-run adds 0 rows |
| dev3 lookups, SQLite vs PG (40 tasks) | — | same active version and shapes 40/40; same top-8 actions and top-14 pages 40/40; same order 35/40 (the 5 differ only in tie order) |
| store calls per exact repeat + lookups (ms, loopback) | median 28.9, mean 29.9, p90 39.1 | median 78.8, mean 99.5, p90 209.5; 12 queries per task |

Everything on SQLite is tested offline. The tests cover versions, activate and rollback, events, FTS lookup, shapes,
task_index, compiled counters and canary, runs, migration, WAL and busy_timeout, retry on lock, and 6 threads × 10
writes losing nothing. The same tests also passed against a real Postgres 16.2. I ran it from the `pgserver` wheel's
binaries, unpacked into the scratchpad (no system install). Its `libpq.dll` worked with `PSYCOPG_IMPL=python`. The
DLL in the `psycopg[binary]` wheel is **blocked by Windows Application Control on this PC**, so on this machine
psycopg needs `PSYCOPG_IMPL=python` plus a libpq.dll on PATH. On Linux or EC2, plain `psycopg[binary]` works.
Plain `ts_rank` ranked differently from FTS5 (top-1 agreed on only 16/40). Postgres now filters candidates with a GIN
tsquery, then scores them with FTS5's own bm25 formula, so the model sees the same actions and pages on both
backends. Postgres fits this job: about 25 MB of JSON and text, joins on the active version, full-text search, many
writers. Plain RDS for PostgreSQL (small single-AZ instance) is enough. Aurora's cost floor buys nothing at this
size, and DynamoDB or S3 would lose the joins and the search.

## What changed
- `atlas/store.py`:
  - `conn()` returns sqlite3 (now `PRAGMA journal_mode=WAL` + `PRAGMA busy_timeout=10000`) or a thin `PG` wrapper that
    takes the same `?` SQL. The wrapper uses one autocommit connection per thread, reconnects if dropped, and creates
    the schema once per process under an advisory lock.
  - Atomic writes go through `tx()`. `upsert()` behaves like INSERT OR REPLACE (`ON CONFLICT ... DO UPDATE`, unlisted
    columns reset to their default). `_retry` re-runs a write up to 4 times on lock, busy, dropped connection or
    version-number collision.
  - New `fts_search`, `log_event`, `log_run`, `log_run_opt_in`, `runs`, `local_script`, `connect`. Public signatures
    are unchanged.
- Script source in the DB: `shapes.code` and `scripts.code` (added to old SQLite files by ALTER). `save_shape` and
  `save_verified_script` store the file's source. `shapes_for`, `indexed_task` and `verified_script` return a local
  path. If the stored path is not on this machine, the source is fetched and written once to
  `ATLAS_SCRIPT_CACHE` (default `~/.cache/atlas/scripts`, content-addressed). So `scriptgen.solve_script`'s
  `Path(...).exists()` checks, `_code_of` and `replay_visit` work unchanged, with no edit to scriptgen.py. Source is
  only fetched for missing files, so the main PC never pulls code.
- `atlas/migrate.py`: `python -m atlas.migrate --to URL [--from file] [--dry-run]`. It reads the source read-only,
  inlines script source, upserts keyed tables, replaces FTS rows per site and appends events and runs without
  duplicates, all in one transaction.
- `runs` table (`id, tag, ts, task_id, row_json` JSONB on PG) and `store.log_run(tag, row)`. Opt-in for benches:
  set `ATLAS_RUN_TAG=<tag>`; `evalrun_dev3.py` and `eval/shape_eval.py` then also write each row there.
- `lookup.py` calls `store.fts_search`. `stale.py` now writes its event through `log_event` (it never committed
  before, so stale_check events were lost).
- `requirements-postgres.txt` (optional `psycopg[binary]>=3.2`).

## Schema (Postgres; SQLite is the same, but the two `*_fts` tables are FTS5 virtual tables)
`versions(site, version, parent, status, created_at, sha, map_json, notes_json, diff_json, cost_usd)` PK(site, version) ·
`active(site PK, version, changed_at, reason)` · `events(ts, site, version, event, detail)` ·
`action_fts(site, version, action, doc, tsv, ntok, id)` and `page_fts(site, url, visited, label, doc, tsv, ntok, id)`,
where tsv, ntok and id are generated, with a GIN index on tsv ·
`scripts(site, task_key, path, map_version, verified_at, code)` ·
`shapes(site, shape_key, shape, template, slots_json, path, map_version, answer_sig_json, example_task, verified_at, uses, fails, fixed_json, code)` ·
`compiled(site, task_key, entry_json, map_version, made_at, uses, canary_ok, canary_fail, disabled)` ·
`task_index(site, task_key, shape_key, params_json, map_version, answer_sig_json, verified_at)` ·
`runs(id identity, tag, ts, task_id, row_json jsonb)`.

## Steps once RDS exists
1. Create RDS for PostgreSQL 16 or later. Use a security group that allows 5432 only from your IP (or VPC), and
   turn off public access if you run from EC2.
2. Create the database and a dedicated user, not the master user:
   `CREATE DATABASE atlas; CREATE USER atlas_app PASSWORD '...'; GRANT ALL ON DATABASE atlas TO atlas_app;`
   then, connected to atlas: `GRANT ALL ON SCHEMA public TO atlas_app;`.
3. Download the RDS CA bundle (`global-bundle.pem`) and run `pip install -r atlas/requirements-postgres.txt`. On this
   Windows PC you also need `PSYCOPG_IMPL=python` and a libpq.dll on PATH (Application Control blocks the wheel's
   DLL), or run from WSL or EC2.
4. Set the URL in your shell or secret store, never in the repo:
   `ATLAS_DB_URL="postgresql://atlas_app:<pw>@<endpoint>:5432/atlas?sslmode=verify-full&sslrootcert=/path/global-bundle.pem"`.
   Better: keep the password in AWS Secrets Manager, or use IAM auth tokens, and build the URL at startup.
5. Run `cd atlas && python -m atlas.migrate --from data/atlas.db --to "$ATLAS_DB_URL" --dry-run`, then again without
   `--dry-run`. Repeat with `--from data/atlas_shape_eval.db` if you want that library. Upserts mean the last file
   migrated wins on shared keys (active pointers, shapes).
6. Run with `ATLAS_DB_URL` set and `ATLAS_DB` **unset**, since a named file wins. To log a bench, add
   `ATLAS_RUN_TAG=<tag>`.

## Security and caveats
- TLS: use `sslmode=verify-full` with the RDS CA bundle. Never commit the URL; the migrate log masks the password.
- **Signed-in maps (`site#member`) hold personal data.** The repo keeps them out of `maps/`, but in a shared DB
  everyone with DB access can read them. Either keep those sites on SQLite or limit who can access the DB.
- Latency: an exact repeat makes about 12 store queries. At a 30–80 ms round trip from home to AWS that adds about
  0.4–1 s, against a 0.73 s warm replay. Put the runners in the RDS region if speed matters. On PG, page search
  pulls a site's candidate rows to rank them; that is fine at this size.
- WAL (the parallel experiment adds the same 2 lines): benches that `shutil.copyfile` a DB that another process has
  open can miss writes still in `-wal`. Use `sqlite3`'s backup API for copies.
- Not routed: `eval/replay_bench.py` reads `shapes.path` with its own SQL (bench only, works on this PC). The PG
  candidate filter does not fold accents (FTS5 does), so docs with accents can be missed on PG.
