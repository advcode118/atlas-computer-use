# Failure bundles (Atlas eval path)

A failure bundle is one small JSON file written for each **failed** Atlas eval task. Read it, or hand it to a
fixer, without re-running the task. Passing tasks write nothing. The writer is `atlas/eval/bundles.py`.

## Guarantees

- **Observe only.** The writer runs after the eval has made every grade, verifier, `reuse_check`, fault and
  pass/fail decision. It never changes a row, a count or a saved script.
- **Never fatal.** Any writer error goes to stderr as `[bundles] warning: ...` and `write_bundle` returns
  `None`. The eval carries on.
- **No model calls and no network.** The only subprocess is `git rev-parse --short HEAD`, run once and cached.
- **Opt-in.** Nothing is written unless you pass `--bundles`.

## Path layout

```
atlas/eval/bundles/                      default root (bare --bundles), or any DIR given to --bundles DIR
  .gitkeep                               committed
  index.json                             reserved for a future run index (not ignored by git)
  <run_id>/<task_dir>/bundle.json        one per failed task; everything else here is git-ignored
```

`run_id` defaults to the UTC start time, for example `20261123T020000Z`. Set it with `--run-id`. Ids are
cleaned for the filesystem: every character outside `[A-Za-z0-9._-]` becomes `_`, leading and trailing
dots and underscores are stripped, and an empty result becomes `unnamed`. The run dir is the cleaned
`run_id` capped at 120 chars. The task dir (`task_dir`) is the cleaned `task_id` cut to 60 chars, then `-`,
then the first 10 hex chars of `sha1(task_id)` over the full raw id, so two long ids that share a prefix
never collide and paths stay well under the Windows `MAX_PATH` limit. The full `task_id` stays inside
`bundle.json`. The same run and task always map to the same path, so re-running with the same `--run-id`
overwrites the bundle. (Changed 23 Nov without a `schema_version` bump, since the fields are unchanged:
bundles written before then used the bare cleaned `task_id`, capped at 120, as the directory name.)

## Which evals write bundles

| eval | flag | bundle for | task_id |
|---|---|---|---|
| `eval/globe.py` (zero-call sweep, plus `--heal`) | `--bundles [DIR] --run-id ID` | each row whose **final** status is not `pass` / `patched` / `drift` (in practice, `broken`) | `<site>__<task_key>` |
| `eval/shape_eval.py` | `--bundles [DIR] --run-id ID` | each row whose grade is not `pass: True` | `<phase>_<task id>` |
| `eval/live_drift.py` | `--bundles [DIR] --run-id ID` | each `solve_script` run that is not `verified`, plus each sweep row that does not pass (`eval_name: live_drift_sweep`) | `<phase>_<task id>` or `<site>__<task_key>` |

Globe writes after the optional heal pass, so a row that `--heal` patched, or that passed on its re-run, gets
no bundle. Globe sweep rows carry no traceback or screenshot. When `--bundles` is on, globe keeps the last
`answer` / `error` / `final_url` of each replay in memory and copies them into the bundle.

## Schema (`schema_version: 1`)

| field | meaning |
|---|---|
| `schema_version` | always `1` for this layout |
| `task_id`, `eval_name`, `run_id` | the ids the bundle is filed under (`task_id` is the raw id, before cleaning) |
| `prompt` | task text (globe uses the saved `task_key`, which is the indexed task text) |
| `site` | site key |
| `status` | `broken` (globe), `fail` (graded wrong or unverified), `abstain` (no answer and no grade), `error` (crashed before any run) |
| `map_version` | active map version for the site, or the version `solve_script` used; `null` if unknown |
| `saved_shape` | matched shape key / task_key, or the string `"none"` |
| `generated_script` | source text of the saved or last generated script, with the inlined runtime helpers (`# --- Atlas runtime helpers ...` through `# --- end helpers ---`) replaced by one line `# [atlas runtime helpers elided: N chars]`; the header comments and the task-specific `run()` are kept |
| `failing_step` | the step the runtime reported as failing, if it reported one (often `null`) |
| `error` | last error or refusal reason (globe: the `reuse_check` refusal or the exception) |
| `traceback` | runtime traceback, if there was one |
| `screenshot` | path string only; no image is copied into the bundle |
| `final_answer` | the script's answer (for an unverified solve, its unverified answer) |
| `verifier` | `{verdict, why, quote}`: the last verifier verdict (globe: the refusal as `why`) |
| `started_at`, `finished_at` | ISO8601 UTC (`2026-11-23T02:00:04Z`) |
| `duration_s` | the task's wall time in seconds |
| `git_sha` | short HEAD sha; `null` if git is unavailable |
| `atlas_spend` | `{llm_calls, usd}` for this task (globe sweep: always 0 calls) |
| `extra` | small per-eval context: globe `drift` and `final_url`; shape_eval `phase`, `grade_reason`, `fault`, `model`; live_drift `phase` |

## Size caps

Each text field is truncated and given a visible marker: `...[truncated N chars]`, where N is the number of
chars removed.

- `generated_script`: 4000 chars, applied after the helpers are elided. Over the cap it keeps the first and
  last 2000 chars around `\n...[truncated N chars]...\n`, so the end of `run()` survives. A script without
  the helper markers is only capped.
- `traceback`: 4000 chars
- every other string, including strings nested in `verifier`, `atlas_spend` and `extra`: 1000 chars
- nested dicts keep at most 30 keys and lists at most 20 items

If a bundle still comes out over 32 KB, the script (head and tail), traceback and `extra` are cut again to
1000 chars each. In
practice a bundle is about 1 to 10 KB. Output uses `sort_keys=True, indent=2`, so the same inputs give the
same bytes.

## Example

```json
{
  "atlas_spend": {
    "llm_calls": 0,
    "usd": 0.0
  },
  "error": "answer not on the final page",
  "eval_name": "globe",
  "extra": {
    "drift": null,
    "final_url": "https://books.toscrape.com/catalogue/sharp-objects_331/index.html"
  },
  "failing_step": null,
  "final_answer": null,
  "finished_at": "2026-11-23T02:00:05Z",
  "generated_script": "# Atlas model-written script (shot 1). Task: category of the book sharp objects\n# [atlas runtime helpers elided: 13414 chars]\n\ndef run(page, params):\n    goto(page, 'https://books.toscrape.com/catalogue/sharp-objects_331/index.html')\n    return read_field(page, 'a.crumb')\n",
  "git_sha": "c3cc478",
  "map_version": 7,
  "prompt": "category of the book sharp objects",
  "run_id": "20261123T020000Z",
  "saved_shape": "books.toscrape.com|book|category of the book {title}",
  "schema_version": 1,
  "screenshot": null,
  "site": "books.toscrape.com",
  "started_at": "2026-11-23T02:00:04Z",
  "status": "broken",
  "task_id": "books.toscrape.com__category of the book sharp objects",
  "traceback": null,
  "verifier": {
    "quote": null,
    "verdict": "fail",
    "why": "answer not on the final page"
  }
}
```

That bundle is written to `atlas/eval/bundles/20261123T020000Z/books.toscrape.com__category_of_the_book_sharp_objects-59683f826b/bundle.json`.

## Nightly replay in CI

The zero-call globe sweep can run in GitHub Actions with no DB, no secrets and no model calls. CI has no
`atlas/data/atlas.db` (git-ignored, and private), so it builds a fresh library from two committed sources:

- `atlas/eval/replay_lib.json`: the portable library (about 300 KB). It holds every indexed task's
  `task_key`, `shape_key`, `params` and `answer_sig`, plus each shape's template, slots, fixed slots,
  fingerprint and answer_sig, and its verified script source. The source is stored as deduplicated chunks,
  with a sha256 per script. A script whose file is committed under `atlas/generated/` byte for byte is
  referenced by `repo_path` instead. The library holds no maps, timestamps, local paths, cookies or
  signed-in (`site#state`) data.
- `atlas/maps/<site>/v<N>.json`: the committed map exports. Import loads each site's active map from here
  and checks its sha against the version sha recorded at export.

The library therefore reproduces exactly what globe reads: `store.all_indexed`, `store.indexed_task`
(through `shapes_for` and the active version) and `store.get` for `reuse_check`. Grading, `reuse_check`
and the sweep logic are unchanged.

### Workflow steps, in order

The workflow is `.github/workflows/nightly-replay.yml`: cron `0 2 * * *` (02:00 UTC) plus a manual
`workflow_dispatch` with an optional `site` input. Run everything from the repo root unless a
`working-directory` is given. Python 3.11+ (the offline CI uses 3.12).

```bash
pip install -e '.[dev]' httpx                     # atlas/llm.py imports httpx at module load (no call is made)
python -m playwright install --with-deps chromium
cd atlas
python -m eval.replay_lib import --into "$RUNNER_TEMP/atlas_ci/replay.db"
ATLAS_DB="$RUNNER_TEMP/atlas_ci/replay.db" \
ATLAS_SCRIPT_CACHE="$RUNNER_TEMP/atlas_ci/script_cache" \
  python -m eval.globe --ci --min-scripts 50 --bundles "$RUNNER_TEMP/atlas_ci/bundles" --run-id "nightly_$GITHUB_RUN_ID"
```

- The import writes the DB and the scripts to `$RUNNER_TEMP/atlas_ci/replay_scripts/<site>/`.
- Bundles go to `$RUNNER_TEMP/atlas_ci/bundles/nightly_<run id>/<task_dir of site__task_key>/bundle.json`, one per
  broken row. Upload that directory as an artifact (`if: always()`). It is empty when nothing broke.
- `--min-scripts 50` sits below the 102 tasks in the current library. Raise it as the library grows. Never
  set it to 0 in CI.
- `--site S` sweeps a single site. The minimum then counts only that site's tasks.

### Environment

| var | value in CI |
|---|---|
| `ATLAS_DB` | the imported DB path (required: without it globe reads the absent `atlas/data/atlas.db`) |
| `ATLAS_SCRIPT_CACHE` | optional; a temp dir (otherwise `~/.cache/atlas/scripts`, used only for scripts not on disk) |
| `ATLAS_DB_URL` | must be **unset** |
| `OPENAI_API_KEY`, `ANTHROPIC_API_KEY`, any secret | must be **unset**. No secrets are needed. |

Never pass `--heal` in CI. `--ci` refuses it.

### What fails, and how

| condition | result |
|---|---|
| `--ci` together with `--heal` | globe exits **2** before the sweep: `--ci refuses --heal` |
| any `llm.call` inside a `--ci` process | raises `RuntimeError: globe --ci: model call blocked` (no globe path reaches it) |
| `ATLAS_DB` file missing | globe exits **2**: `no script library: SQLite file ... does not exist`. It does not create an empty DB. |
| fewer than `--min-scripts` indexed tasks (in `--site`, if given) | globe exits **2**: `library too small: N indexed task(s) ... need --min-scripts M` |
| a committed map changed since export | import exits **2**: `map ... sha X != library Y: the committed map changed`. Re-export. |
| a script chunk was edited | import exits **2**: `script ... does not match its sha256` |
| `--into` already exists | import exits **2** (it only builds fresh libraries) |
| a live site broke or drifted | the row is `broken` and gets a bundle. globe still exits **0**: the sweep is a report, and a site change is not a CI fault. Read the counts line or use `--json` to alert on broken rows. |

Without `--min-scripts`, globe still "passes" 0 of 0 on an empty library, exactly as before (default 0).

### Refreshing the library (dev PC, not CI)

```bash
cd atlas
python -m eval.replay_lib export --db data/atlas.db --out eval/replay_lib.json
```

Export reads a temp copy of the DB, so the source is never opened for writing and gets no `-shm` sidecar.
It skips, and counts in `skipped`: signed-in sites, sites whose active map is not committed under
`atlas/maps` with a matching sha, shapes with no source, and stale shapes. Output is deterministic. Commit
the new maps together with the JSON. Fixture values such as `alex@example.com` and the guru99 demo password
come from the public demo-form tasks and are not personal data.

### Verified locally (23 Nov)

Exported from a copy of the dev library: 102 tasks, 52 shapes, 27 sites, 0 skipped, 308,548 bytes, and
byte-identical across two exports. Ran import, then `globe --ci --min-scripts 1 --site devdocs.io --bundles ...
--run-id ci_local` with no API keys: `pass=2 drift=0 healed=0 patched=0 broken=0 of 2 scripts, 2.5s`.
Before the follow-up, the full sweep (`--ci --min-scripts 50`, every site) gave `pass=95 drift=0 healed=0 patched=0 broken=7 of 102
scripts, 147.7s`, exit 0, and wrote 7 bundles. All 7 broken rows are `reuse_check` answer-form refusals
on the live page: archlinux.org 3 (answer wrap changed), dev.mysql.com 3 and shakespeare.mit.edu 1 (answer
length outside the verified range). None is a library or import fault. Allow at least 15 minutes for the job.

Follow-up (23 Nov): four saved scripts returned the browser tab title instead of the on-page heading
(dev.mysql.com x2 shapes, archlinux.org, shakespeare.mit.edu). Their run() now reads the section heading,
`#pkgdetails h2` and `td.play` respectively; checks and saved answers are unchanged. After re-exporting the
library, `globe --ci --min-scripts 50` gives `pass=102 drift=0 healed=0 patched=0 broken=0 of 102 scripts,
141.5s`.

## Index and narration

`bundles.write_index(dir)` (and `python -m eval.bundles index [--dir DIR]`) scans every
`<run_id>/<task_dir>/bundle.json` under the bundle root and writes two files next to the run dirs:

- `index.json` — `{"schema_version": 1, "generated_at", "skipped", "runs"}`. Each run is
  `{run_id, n_bundles, bundles}`, newest `run_id` first; each bundle entry is
  `{task_id, eval_name, site, status, saved_shape, one_line, final_url, path}` sorted by `task_id`, with
  `path` relative to the root in forward slashes and `final_url` taken from `extra.final_url` (`null` if
  absent). `one_line` is `"<site> | <status> | <error or verifier why, 120 chars>"`, followed by
  `" | answer: <final_answer, 60 chars>"` when there is a final answer, for example
  `shakespeare.mit.edu | broken | answer length 19 outside 20-88 | answer: ...`. `skipped` counts corrupt
  bundle files (they never abort the index). Apart from `generated_at` the output is deterministic.
- `LATEST.md` — a markdown list of the newest run's bundles, one line each, for a quick human read.

The read CLI (no network, no model calls):

```
python -m eval.bundles list [--dir DIR] [--run RUN_ID]   # one line per bundle; newest run by default
python -m eval.bundles show RUN_ID TASK [--dir DIR]      # print the bundle JSON
python -m eval.bundles index [--dir DIR]                 # write index.json + LATEST.md
```

`show`'s `TASK` is the full raw `task_id`, the bundle directory name, or a unique prefix of the directory
name (an ambiguous or unknown prefix exits 1 and lists the matches on stderr).

`--dir` defaults to `atlas/eval/bundles`. Globe runs `write_index` automatically after writing bundles
(still inside the never-fatal guard), so `index.json` and `LATEST.md` are fresh after every `--bundles`
sweep. Both files are committed; run dirs stay git-ignored.

## Not covered yet

- The runtime does not yet report `failing_step`, `traceback` or `screenshot`. The fields are wired through and
  fill in once `runtime.run_script` returns `step` / `traceback` / `screenshot`.
- Other evals (`dev3.py`, `replay_bench.py`, `parallel_bench.py`, ...) do not write bundles. Each one can call
  `bundles.solve_bundle(...)` or `bundles.write_bundle(...)` on its failed rows.
