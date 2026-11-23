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
  <run_id>/<task_id>/bundle.json         one per failed task; everything else here is git-ignored
```

`run_id` defaults to the UTC start time, for example `20261123T020000Z`. Set it with `--run-id`. Both ids
are cleaned for the filesystem: every character outside `[A-Za-z0-9._-]` becomes `_`, leading and trailing
dots and underscores are stripped, an empty result becomes `unnamed`, and the length is capped at 120. The
same run and task always map to the same path, so re-running with the same `--run-id` overwrites the bundle.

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
| `generated_script` | source text of the saved or last generated script |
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

- `generated_script`: 4000 chars
- `traceback`: 4000 chars
- every other string, including strings nested in `verifier`, `atlas_spend` and `extra`: 1000 chars
- nested dicts keep at most 30 keys and lists at most 20 items

If a bundle still comes out over 32 KB, the script, traceback and `extra` are cut again to 1000 chars each. In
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
  "generated_script": "def run(page, params):\n    goto(page, 'https://books.toscrape.com/catalogue/sharp-objects_331/index.html')\n    return read_field(page, 'a.crumb')\n",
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

That bundle is written to `atlas/eval/bundles/20261123T020000Z/books.toscrape.com__category_of_the_book_sharp_objects/bundle.json`.

## Not covered yet

- The runtime does not yet report `failing_step`, `traceback` or `screenshot`. The fields are wired through and
  fill in once `runtime.run_script` returns `step` / `traceback` / `screenshot`.
- Other evals (`dev3.py`, `replay_bench.py`, `parallel_bench.py`, ...) do not write bundles. Each one can call
  `bundles.solve_bundle(...)` or `bundles.write_bundle(...)` on its failed rows.
- There is no `index.json` writer yet. The path is reserved and is not git-ignored.
