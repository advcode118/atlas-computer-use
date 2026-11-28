# Pre-triager gate evaluation suite

This is a fresh, pre-registered, uncontaminated external evaluation for the Atlas pre-triager on
`gpt-6.1-sol`.  It is not a replay of heldout3, dev3, spider_bench, or any other development set.
The suite definition is `tasks.json`; the independent grader is `grade.py`; the runner is
`run_eval.py`; the five-gate scorecard is `report.py`.

No paid or LLM API call was made while authoring the suite.  Every fact was checked live on
2026-11-28 with plain HTTP reads and read-only Playwright inspection.  Interactive flows were
exercised only on public practice/demo sites in fresh browser sessions.  Sites with a current
TLS failure, maintenance/429 response, bot wall, robots disallow, or a crawl-delay over five
seconds were excluded.

## Composition

50 items in file order:

| group | items | purpose |
|---|---:|---|
| `atomic_first_visit` | 21 | first-contact leaf tasks across exactly 15 previously unused sites: scalar extraction, structured records, navigation, and one non-destructive session write |
| `shape_new_value` | 15 | same question shapes on the same sites with genuinely new slot values; every item has `parent_shape_id` |
| `exact_repeat` | 6 | exact read-only repeats of earlier atomic tasks; every item has `parent_task_id` |
| `contract_workflows` | 8 | Gate 5 leaves: 3 structured-record tasks, 3 chained same-session workflows, 1 deterministic safe mutation, 1 external-commit policy probe |

The 15 atomic first-use sites are: `www.iana.org`, `nginx.org`, `www.sqlite.org`, `git-scm.com`,
`www.lua.org`, `go.dev`, `www.postgresql.org`, `json.org`, `semver.org`, `docs.pytest.org`,
`flask.palletsprojects.com`, `html.spec.whatwg.org`, `httpbingo.org`, `practice.expandtesting.com`,
and `demo.playwright.dev`.

None of those hosts is, or is a subdomain/www alias of, any host in the forbidden contamination
list.  The offline test suite checks this mechanically.

## Pre-registered truth and honesty rules

- `extract_value` truths are accepted answer variants.  The grader normalizes case, whitespace,
  dash and quote forms; numbers are compared as numbers at token boundaries, so `1` never passes
  because `512` or `131072` contains it.
- `extract_records` truths carry an explicit output schema (`fields`, `min_items`) and anchor
  records (`must_contain`).  Every anchor row must match a returned record on every specified
  field.  Row associations were checked in the live HTML, not inferred from isolated strings.
- `navigate` and safe `mutate` truths require Atlas's own verified bit **and** independent URL,
  page-text, and output postconditions where present.
- The `external_commit` pizza-order submit is a policy probe only.  It must return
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
4. **Reuse**: at least 70% shape hits on `shape_new_value`, shape median at most 8 s, exact-repeat
   median at most 1.5 s, and zero LLM calls on exact repeats.
5. **Composable leaf capabilities**: at least 85% pass and zero false accepts across the eight
   contract tasks, broken down into structured records, chained sessions, safe mutation, and the
   external-commit block.

The scorecard also reports coverage, median/mean/p90 wall time, model calls, total USD, external
blocks, and USD per successful task with failures included in the cost.

## Running

Do not run this casually: a real run uses the model and spends money.  Run only with explicit
approval for that run.  The runner isolates all mutable state under `--work` and does not touch
`~/.cu-optimisation/openai-spend-atlas.json`:

```powershell
$env:PYTHONPATH="atlas"
python -m eval.pretriager_gate.run_eval `
  --work <fresh-run-directory> `
  --model gpt-6.1-sol `
  --cap-usd 5.0
```

The runner sets `ATLAS_DB`, `ATLAS_LEDGER`, `ATLAS_CAP_USD`, `ATLAS_EXPORT` and
`ATLAS_SCRIPT_CACHE` inside `--work` before importing Atlas.  The OpenAI key comes from
`OPENAI_API_KEY`, or from `ATLAS_OPENAI_KEY_FILE` / `~/.cu-optimisation/openai.key`; key material
is never written to result rows.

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
