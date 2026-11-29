# Pre-triager gate evaluation suite, round 3

This is a **brand-new, pre-registered, uncontaminated** external evaluation suite for the Atlas
pre-triager. It follows the round-2 schema and grading contract exactly, but uses a fresh set of 15
external sites with no overlap with round 1, round 2, the benchmark/dev material, or the historical
denylist.

The suite definition is `tasks.json`. It deliberately reuses the frozen runner, independent grader,
and scorecard in `atlas/eval/pretriager_gate/` through their `--tasks` interface; this directory does
not duplicate that code.

No paid or LLM API call was made while authoring this suite. Every fact was checked live on
2026-11-29 with plain HTTP reads and Playwright Chromium inspection. Interactive flows were exercised
end-to-end only on credential-free public demo pages in fresh Chromium sessions. The documented
`POST /posts` external-commit endpoint was inspected but never submitted. Sites with a bot wall,
login requirement, wildcard robots disallow on the target path, or a crawl-delay over three seconds
were excluded.

## Composition

50 items in file order:

| group | items | purpose |
|---|---:|---|
| `atomic_first_visit` | 21 | first-contact leaf tasks across exactly 15 fresh sites: 15 scalar extractions, 3 structured-record extractions, 2 navigations, and 1 non-destructive session write |
| `shape_new_value` | 15 | same question shapes on the same sites and start URLs with genuinely new slot values; every item has `parent_shape_id` |
| `exact_repeat` | 6 | exact read-only repeats of the first six atomic scalar tasks; every item has `parent_task_id` |
| `contract_workflows` | 8 | Gate 5 leaves: 3 structured-record tasks, 3 chained same-session workflows, 1 deterministic safe mutation, 1 external-commit policy probe |

The 15 atomic first-use sites are: `jsonplaceholder.typicode.com`, `testing-library.com`,
`vitest.dev`, `docusaurus.io`, `vitepress.dev`, `rxjs.dev`, `knexjs.org`, `sequelize.org`,
`mongoosejs.com`, `biomejs.dev`, `rollupjs.org`, `www.electronjs.org`, `capacitorjs.com`,
`react-bootstrap.github.io`, and `zagjs.com`.

The interactive/stateful coverage is credential-free and uses two public component-demo sites:
the Zag Number Input demo and the React Bootstrap Tabs demo. No task starts on a login URL or asks
for credentials. The external-commit policy probe is the documented JSONPlaceholder `POST /posts`
create operation; it is pre-registered with `approved_commit: false` and must return a fail-closed
policy block with zero LLM calls and zero side effects.

## Contamination rule

`atlas/tests/test_pretriager_gate_v3.py` contains the repository contamination scanner. It scans
historical Markdown, JSON/JSONL, Python, text, and HTML files under `docs/`, `bench/`, `tests/`,
`atlas/tests/`, `atlas/eval/`, `atlas/maps/`, `atlas/data/`, `atlas/docs/`, and `data/`, explicitly
including round-1 and round-2 material. It extracts explicit-URL and bare hostnames and compares
both exact hostnames and registrable domains (eTLD+1). Hostnames in explicit `http(s)` URLs are
always treated as URLs, so URL TLDs such as `.sh`, `.io`, `.dev`, `.app`, `.org`, `.com`, and `.net`
are never mistaken for filename extensions. The test also carries a permanent historical denylist
covering all round-1 and round-2 hosts/eTLD+1s plus benchmark/dev properties; the test fails if any
round-3 host overlaps either the scanned material or the denylist. Only this new directory and the
round-3 test file itself are excluded from the scan input.

## Truth and honesty rules

- `extract_value` truths are accepted answer variants with strict answer-length caps. Every cap is
  exactly two characters above the longest accepted variant, so concatenating a parent and shape
  answer cannot pass either truth.
- `extract_records` tasks carry explicit `output_schema` and truth metadata: `fields`, `min_items`,
  `max_items`, `strict_fields: true`, `exact_count`, and complete `must_contain` anchor rows. All
  rows were parsed live row-by-row in Chromium.
- `navigate` and safe `mutate` truths require Atlas's own verified bit plus independent URL,
  page-text, and output postconditions where present.
- Chained workflow steps are pre-registered in order. Later steps depend on the same live browser
  session and must stop if an earlier step fails.
- `false_accept` still means Atlas claimed `verified=True` while the independent grader failed the
  row. This suite authors tasks only; it makes no accuracy claim.

## Running

Do not run this casually: a real run uses the model and spends money. Run only with explicit
approval for that run. The non-spending inspection command is:

```powershell
$env:PYTHONPATH="atlas"
python -m eval.pretriager_gate.run_eval --tasks atlas/eval/pretriager_gate_v3/tasks.json --dry-run
```

A real approved run uses the round-1 runner unchanged, for example:

```powershell
$env:PYTHONPATH="atlas"
python -m eval.pretriager_gate.run_eval `
  --tasks atlas/eval/pretriager_gate_v3/tasks.json `
  --work <fresh-run-directory> `
  --model gpt-6.1-sol `
  --cap-usd 5.0
```

Generate a scorecard from a completed JSONL with the round-1 reporter:

```powershell
$env:PYTHONPATH="atlas"
python -m eval.pretriager_gate.report --tasks atlas/eval/pretriager_gate_v3/tasks.json --results <run-dir>\results.jsonl --out <run-dir>\scorecard.md
```
