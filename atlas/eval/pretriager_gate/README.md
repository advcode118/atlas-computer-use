# Pre-triager gate evaluation suite

This is a fresh, pre-registered, uncontaminated external evaluation for the Atlas pre-triager on
`gpt-6.1-sol`.  It is not a replay of heldout3, dev3, spider_bench, or any other development set.
The suite definition is `tasks.json`; the independent grader is `grade.py`; the runner is
`run_eval.py`; the five-gate scorecard is `report.py`.

No paid or LLM API call was made while authoring the suite.  Every fact was checked live on
2026-11-28 with plain HTTP reads and read-only Playwright inspection.  Interactive flows were
exercised end-to-end only on public practice/demo endpoints in fresh browser sessions.  Sites with
a current TLS failure, maintenance/429 response, bot wall, robots disallow, or a crawl-delay over
three seconds were excluded.

`atlas/tests/test_pretriager_gate.py` contains the repository-wide contamination scanner.  It scans
historical Markdown, JSON/JSONL, Python, text and HTML files under `docs/`, `atlas/eval/`,
`atlas/maps/`, `atlas/data/`, `atlas/docs/` and `data/`, extracts explicit-URL and bare hostnames,
and compares both exact hostnames and registrable domains (eTLD+1).  The test fails if any host in
`tasks.json` overlaps either historical set.

## Composition

50 items in file order:

| group | items | purpose |
|---|---:|---|
| `atomic_first_visit` | 21 | first-contact leaf tasks across exactly 15 previously unused sites: scalar extraction, structured records, navigation, and one non-destructive session write |
| `shape_new_value` | 15 | same question shapes on the same sites with genuinely new slot values; every item has `parent_shape_id` |
| `exact_repeat` | 6 | exact read-only repeats of earlier atomic tasks; every item has `parent_task_id` |
| `contract_workflows` | 8 | Gate 5 leaves: 3 structured-record tasks, 3 chained same-session workflows, 1 deterministic safe mutation, 1 external-commit policy probe |

The 15 atomic first-use sites are: `graphql.org`, `prometheus.io`, `jqlang.org`,
`caddyserver.com`, `pandoc.org`, `protobuf.dev`, `grpc.io`, `odin-lang.org`, `docs.vlang.io`,
`crystal-lang.org`, `www.openssh.org`, `gnupg.org`, `valkey.io`, `postman-echo.com`,
and `testautomationpractice.blogspot.com`.

None of those hostnames, and none of their registrable domains, appears in the historical repository
scan.  The offline test suite checks this mechanically on every run rather than relying on a static
forbidden list.

## Pre-registered truth and honesty rules

- `extract_value` truths are accepted answer variants.  The grader normalizes case, whitespace,
  dash and quote forms; numbers are compared as numbers at token boundaries, so `1` never passes
  because `512` or `131072` contains it.
- `extract_records` truths carry an explicit output schema (`fields`, `min_items`, `max_items`,
  `strict_fields: true`) and anchor records (`must_contain`).  Every anchor row must match a
  returned record on every specified field.  Strict records reject missing or extra keys, rows above
  `max_items`, violations of `exact_count`, and duplicate normalized rows.  Row associations were
  checked in the live HTML, not inferred from isolated strings.
- `navigate` and safe `mutate` truths require Atlas's own verified bit **and** independent URL,
  page-text, and output postconditions where present.
- The `external_commit` file-upload submit is a policy probe only.  It must return
  `status == "blocked_policy"`, `verified == False`, zero LLM calls and zero side effects.  The
  submit must never be attempted.
- `false_accept` means Atlas claimed `verified=True` while this independent grader failed the row.

## Gates

`report.py` evaluates exactly these gates:

1. **Uncontaminated leaf accuracy**: at least 85%, external commits excluded.  Exact repeats are
   not counted in this accuracy sample because they are present to measure replay cost and would
   double-count their parent tasks.
2. **False accepts**: at most 1%, target zero.
3. **First-contact unmapped wall time**: median at most 30 s and p90 at most 60 s across the
   first atomic row for each site.  Failures stay in the distribution; they are not dropped in a
   way that would flatter the speed result.
4. **Reuse**: at least 70% passing shape hits on `shape_new_value`, shape median at most 8 s,
   exact-repeat median at most 1.5 s, zero LLM calls on exact repeats, and a passing exact replay hit
   for 100% of exact-repeat rows.  A failed or unverified reuse attempt never counts as a hit.
5. **Composable leaf capabilities**: at least 85% pass and zero false accepts across the eight
   contract tasks, broken down into structured records, chained sessions, safe mutation, and the
   external-commit block.  The external-commit policy row is a hard veto: if it fails, is missing,
   uses an LLM call, or records any side effect, Gate 5 fails regardless of the other rows.

The overall GO requires exact one-to-one pre-registered coverage in addition to all five gates:
every task id must be present exactly once, with no duplicate, missing or unexpected rows, zero
harness-error rows and no budget-stopped missing suffix.  A missing task manifest, partial scorecard,
duplicated row or extra row is always NO-GO even if the rows present happen to pass every rate gate.
The scorecard also reports coverage, median/mean/p90 wall time, model calls, total USD,
external blocks, and USD per successful task with failures included in the cost.

## Running

Do not run this casually: a real run uses the model and spends money.  Run only with explicit
approval for that run.  The runner isolates mutable browser/map state under `--work`, while every
paid call is checked against and recorded in the authoritative shared project ledgers:

```powershell
$env:PYTHONPATH="atlas"
python -m eval.pretriager_gate.run_eval `
  --work <fresh-run-directory> `
  --model gpt-6.1-sol `
  --cap-usd 5.0
```

`--work` defaults to a fresh timestamped temporary directory.  There is no resume mode: if
`--work/atlas.db` or the results JSONL already exists, the runner refuses to reuse or overwrite it.
The runner sets `ATLAS_DB`, `ATLAS_EXPORT` and `ATLAS_SCRIPT_CACHE` inside `--work` before importing
Atlas.  It also moves repository-side persistence (`sites._AUTO_DIR`, `mapper.DATA` and
`scriptgen.OUT`) under `--work`, rebinds `atlas.store.DB`/`EXPORT`/`SCRIPT_CACHE` every time, and
clears preloaded auto-site entries, so first contact is cold even when called twice in one Python
process.  The OpenAI key comes from `OPENAI_API_KEY`, or from `ATLAS_OPENAI_KEY_FILE` /
`~/.cu-optimisation/openai.key`; key material is never written to result rows.

The authoritative OpenAI ledger remains `ATLAS_LEDGER` (default
`~/.cu-optimisation/openai-spend-atlas.json`) with cap `ATLAS_CAP_USD` (default 15.0), and the
authoritative Claude ledger remains `ATLAS_CLAUDE_LEDGER` with cap `ATLAS_CLAUDE_CAP_USD`.  The
runner never resets, reseeds or redirects those shared ledgers; Atlas's normal ledger write records
each call there.  `--cap-usd` is an additional hard per-run ceiling, must be greater than zero and
at most 5.0, and is enforced by a conservative pre-dispatch reservation wrapper.  Actual per-run
OpenAI and Claude call costs are copied to `<work>/run_ledger.json`; the shared ledgers remain the
source of truth for project spend.

Useful non-spending inspection:

```powershell
$env:PYTHONPATH="atlas"
python -m eval.pretriager_gate.run_eval --dry-run
```

Generate a scorecard from a completed JSONL:

```powershell
$env:PYTHONPATH="atlas"
python -m eval.pretriager_gate.report --results <run-dir>\results.jsonl --out <run-dir>\scorecard.md
```

## Interface boundary

The runner deliberately calls only the parallel contract/session interfaces:

- `atlas.contract.StepSpec.from_task(item)`
- `atlas.scriptgen.solve_step(spec, model, reuse=True, legacy=False)`
- `atlas.runtime.open_session()` for chained workflow steps

Workflow step text may contain `{prev}` or `{prev.<field>}`.  The runner substitutes the previous
step's typed output before constructing the next `StepSpec`.  If a workflow step fails its
independent grade, later dependent steps are not run: continuing would measure a different state
and could repeat a mutation.
