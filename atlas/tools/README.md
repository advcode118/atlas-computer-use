# Atlas page-text tools

Run these commands from the repository root with the Python project dependencies
installed. Grading uses the read-only CU benchmark checkout (`ATLAS_CU_ROOT`,
defaulting to the sibling `cuo-tip3`); the tools do not call a model.

### `rescore_whole_page.py`

Re-grade stored heldout5 shape rounds. The input directory must contain
`tasks.json`, `labels.json` (a task-ID mapping, optionally wrapped in `labels`),
and `results/dev3_shape_claude-sonnet_h5_<tag>.jsonl` for each tag. Where
available, `pages/<md5 of URL>.txt` provides cached HTTP text. The tool tries
the labelled final URL then the prelabel URL, checking the task's URL substring
and optional suffix when choosing the cache.

Stored passes stay passes, and non-text failures are unchanged. Text failures
are re-graded using the proxy cache at the old and current caps, or marked
ungradable if no proxy text is available. Proxy results are not recovered live
observations. JSON defaults to `<heldout-dir>/rescore/rescore_whole_page.json`.

```sh
python atlas/tools/rescore_whole_page.py --heldout-dir /path/to/local-heldout5 r0 r10
```

### `rescore_dev3_stored.py`

Compare old and current cap grades for stored dev3 JSONL files, using the
dev3 tasks from that checkout and either top-level or `last_run` observations. Prints
counts and grade flips per file. Rows stored at the old 8,000-character cap
cannot recover text beyond it.

```sh
python atlas/tools/rescore_dev3_stored.py atlas/eval/results/dev3_baseline.jsonl atlas/eval/results/dev3_map.jsonl
```

### `page_sizes.py`

Reports character counts for headings plus body text, without the total page
cap, and first case-insensitive answer positions (`-1` if missing). Offline
input is a JSON array of objects with `url`, `headings` (strings), `text` (body),
and `targets` (triples of set name, task ID, expected answer).

```sh
python atlas/tools/page_sizes.py --observations atlas/tests/fixtures/atlas_page_sizes.json --output /path/to/page_sizes.json
```

Explicit `--live` mode requires Playwright Chromium and a network connection.
It visits the heldout tasks' labelled and prelabel URLs (`tasks.json`,
`labels.json`) and URLs from `dev3_baseline.jsonl`, `dev3_map.jsonl`, and
`dev3_script_opus.jsonl` in the specified results directory.

```sh
python atlas/tools/page_sizes.py --live --heldout-dir /path/to/local-heldout5 \
  --dev3-results-dir atlas/eval/results --output /path/to/page_sizes.json
```
