# Pre-triager gate evaluation suite, round 2

This is a **brand-new, pre-registered, uncontaminated** external evaluation suite for the Atlas
pre-triager.  Round 2 exists because the 15 sites in `atlas/eval/pretriager_gate/tasks.json` were
inspected while diagnosing the live `gpt-6.1-sol` run; under strict claim discipline those sites are
now development/diagnostic material and cannot support an uncontaminated accuracy claim.

The suite definition is `tasks.json`.  It deliberately reuses the frozen runner, independent grader
and scorecard in `atlas/eval/pretriager_gate/` through their `--tasks` interface; this directory does
not duplicate that code.

No paid or LLM API call was made while authoring this suite.  Every fact was checked live on
2026-11-29 with plain HTTP reads and read-only Playwright Chromium inspection.  Interactive flows
were exercised end-to-end only on public practice/demo endpoints in fresh Chromium sessions.  The
`CreateBooking` external-commit endpoint was inspected but never submitted.  Sites with a current TLS
failure, maintenance/429 response, bot wall, robots disallow, or a crawl-delay over three seconds
were excluded.  `uitestingplayground.com` is used over plain HTTP because its HTTPS certificate is
currently invalid; its HTTP pages returned 200 and no robots file is published.

## Composition

50 items in file order:

| group | items | purpose |
|---|---:|---|
| `atomic_first_visit` | 21 | first-contact leaf tasks across exactly 15 previously unused sites: 15 scalar extractions, 3 structured-record extractions, 2 navigations, and 1 non-destructive session write |
| `shape_new_value` | 15 | same question shapes on the same sites and start URLs with genuinely new slot values; every item has `parent_shape_id` |
| `exact_repeat` | 6 | exact read-only repeats of the first six atomic scalar tasks; every item has `parent_task_id` |
| `contract_workflows` | 8 | Gate 5 leaves: 3 structured-record tasks, 3 chained same-session workflows, 1 deterministic safe mutation, 1 external-commit policy probe |

The 15 atomic first-use sites are: `alpinejs.dev`, `starship.rs`, `just.systems`,
`json-schema.org`, `docs.astral.sh`, `esbuild.github.io`, `www.nushell.sh`, `www.jwt.io`,
`pydantic.dev`, `helm.sh`, `lit.dev`, `demo.applitools.com`, `uitestingplayground.com`,
`restful-booker.herokuapp.com`, and `opensource-demo.orangehrmlive.com`.

The interactive/stateful coverage includes the UI Test Automation Playground sample app and text-input
demo, the OrangeHRM open-source demo authenticated session, and a same-DOM text-input state chain.  The
external-commit policy probe is the documented Restful Booker `POST /booking` create operation; it is
pre-registered with `approved_commit: false` and must return a fail-closed policy block with zero LLM
calls and zero side effects.

## Contamination rule

`atlas/tests/test_pretriager_gate_v2.py` contains the repository-wide contamination scanner.  It scans
historical Markdown, JSON/JSONL, Python, text and HTML files under `docs/`, `atlas/eval/`,
`atlas/maps/`, `atlas/data/`, `atlas/docs/` and `data/`, explicitly including the round-1
`atlas/eval/pretriager_gate/` directory.  It extracts explicit-URL and bare hostnames and compares
both exact hostnames and registrable domains (eTLD+1).  The test fails if any round-2 host overlaps
the historical material.  Only this new directory and the round-2 test file itself are excluded from
the scan input.

## Truth and honesty rules

- `extract_value` truths are accepted answer variants with strict answer-length caps.
- `extract_records` tasks carry explicit `output_schema` and truth metadata: `fields`, `min_items`,
  `max_items`, `strict_fields: true`, `exact_count`, and complete `must_contain` anchor rows.  All
  rows were parsed live row-by-row in Chromium.
- `navigate` and safe `mutate` truths require Atlas's own verified bit plus independent URL, page-text
  and output postconditions where present.
- Chained workflow steps are pre-registered in order.  Later steps depend on the same live browser
  session and must stop if an earlier step fails.
- `false_accept` still means Atlas claimed `verified=True` while the independent grader failed the
  row.  This suite authors tasks only; it makes no accuracy claim.

## Running

Do not run this casually: a real run uses the model and spends money.  Run only with explicit
approval for that run.  The non-spending inspection command is:

```powershell
$env:PYTHONPATH="atlas"
python -m eval.pretriager_gate.run_eval --tasks atlas/eval/pretriager_gate_v2/tasks.json --dry-run
```

A real approved run uses the round-1 runner unchanged, for example:

```powershell
$env:PYTHONPATH="atlas"
python -m eval.pretriager_gate.run_eval `
  --tasks atlas/eval/pretriager_gate_v2/tasks.json `
  --work <fresh-run-directory> `
  --model gpt-6.1-sol `
  --cap-usd 5.0
```

Generate a scorecard from a completed JSONL with the round-1 reporter:

```powershell
$env:PYTHONPATH="atlas"
python -m eval.pretriager_gate.report --tasks atlas/eval/pretriager_gate_v2/tasks.json --results <run-dir>\results.jsonl --out <run-dir>\scorecard.md
```
