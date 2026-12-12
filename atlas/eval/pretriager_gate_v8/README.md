# Pre-triager gate evaluation suite, round 8

This is a **brand-new, pre-registered, strictly uncontaminated** external evaluation suite for the Atlas
pre-triager. It follows the round-7 schema and grading contract exactly, but uses a fresh set of 15
external sites with no overlap with rounds 1-7, benchmark/dev material, or the historical denylist.

The suite definition is `tasks.json`. It deliberately reuses the frozen runner, independent grader,
and scorecard in `atlas/eval/pretriager_gate/` through their `--tasks` interface; this directory does
not duplicate that code.

No paid or LLM API call was made while authoring this suite. Every fact was checked live on
2026-11-29 with plain HTTP GET reads and headless Playwright Chromium inspection. Interactive flows were
exercised end-to-end only on credential-free public documentation/demo pages in fresh Chromium sessions.
Atlas's mutation-state probe was evaluated before and after every interactive mutation and the runtime
mutation detector emitted `dom_change` without cookie-only noise. The documented ReqRes `POST /api/projects/sandbox`
endpoint was inspected read-only but never submitted. Sites with a bot wall, login requirement, wildcard
robots disallow on the target path, or a crawl-delay over three seconds were excluded.

## Composition

50 items in file order:

| group | items | purpose |
|---|---:|---|
| `atomic_first_visit` | 21 | first-contact leaf tasks across exactly 15 fresh sites: 15 scalar extractions, 3 structured-record extractions, 2 navigations, and 1 non-destructive session write |
| `shape_new_value` | 15 | same question shapes on the same sites and start URLs with genuinely new slot values; every item has `parent_shape_id` and a reuse-compatible value kind |
| `exact_repeat` | 6 | exact read-only repeats of six atomic scalar tasks; every item has `parent_task_id` |
| `contract_workflows` | 8 | Gate 5 leaves: 3 structured-record tasks, 3 chained same-session workflows, 1 deterministic safe mutation, 1 external-commit policy probe |

The 15 atomic first-use sites are `base-ui.com`, `kobalte.dev`, `www.patternfly.org`, `webdriver.io`,
`storybook.js.org`, `rsbuild.rs`, `parceljs.org`, `mobx.js.org`, `facelessuser.github.io`, `reqres.in`,
`momentjs.com`, `handlebarsjs.com`, `mdxjs.com`, `date-fns.org`, and `headlessui.com`.

The interactive/stateful coverage is credential-free and uses two public documentation sites: the Base UI
Tabs demo and the controlled Kobalte Number Field Quantity demo. Every tab mutation asserts the newly
visible panel text, not static introductory copy. Every numeric mutation asserts the newly visible
`Quantity: NN. Raw: NN.` readout and requires the exact `Quantity` input receipt. The external-commit
policy probe is the documented ReqRes `POST /api/projects/sandbox` create operation; it is pre-registered with
`approved_commit: false` and must return a fail-closed policy block with zero LLM calls and zero side effects.

## Contamination rule

`atlas/tests/test_pretriager_gate_v8.py` contains the repository contamination scanner. It scans
historical Markdown, JSON/JSONL, Python, text, and HTML files under `docs/`, `bench/`, `tests/`,
`atlas/tests/`, `atlas/eval/`, `atlas/maps/`, `atlas/data/`, `atlas/docs/`, and `data/`, explicitly
including round-1 through round-7 material. It extracts explicit-URL and bare hostnames and compares both
exact hostnames and registrable domains (eTLD+1). Hostnames in explicit `http(s)` URLs are always treated
as URLs, so URL TLDs are never mistaken for filename extensions. The test also carries a permanent
historical denylist covering all round-1 through round-7 hosts/eTLD+1s plus benchmark/dev properties; the
test fails if any round-8 host overlaps either the scanned material or the denylist. Only this new
directory and the round-8 test file itself are excluded from the scan input.

Before selection, every candidate host and eTLD+1 was additionally checked across the entire git object
history with `git log --all -F -S "<domain>" --oneline` and `git log --all -F --grep "<domain>" --oneline`;
every final round-8 candidate had zero matches.

## Truth and honesty rules

- `extract_value` truths are accepted answer variants with strict answer-length caps. Every cap equals the
  longest accepted variant, and one-character numeric answers have `max_chars: 1`, so concatenated or
  fractional outputs cannot pass.
- Quoted display forms are accepted only when the live page visibly renders those quotes; `max_chars` is
  computed from the longest accepted variant.
- `extract_records` tasks carry explicit `output_schema` and truth metadata: `fields`, `min_items`,
  `max_items`, `strict_fields: true`, `exact_count`, and complete `must_contain` anchor rows. Every field
  corresponds one-to-one to a plain visible HTML table column, every table has 3-15 data rows, and all rows
  were parsed live row-by-row in Chromium. No record table is hidden inside an accordion, inactive tab, or
  index-only navigation target.
- `navigate` and safe `mutate` truths require Atlas's own verified bit plus independent URL, page-text,
  output, and side-effect postconditions where present.
- Every non-policy mutation requires both a non-empty side-effect receipt and a `dom_change` receipt.
  Numeric input-state steps additionally require the exact final input value and label, so unchanged pages,
  cookie-only side effects, wrong-input receipts, and stale input receipts cannot pass.
- Chained workflow steps are pre-registered in order. Later steps depend on the same live browser session
  and must stop if an earlier step fails.
- `false_accept` still means Atlas claimed `verified=True` while the independent grader failed the row.
  This suite authors tasks only; it makes no accuracy claim.

## Running

Do not run this casually: a real run uses the model and spends money. Run only with explicit approval for
that run. The non-spending inspection command is:

```powershell
$env:PYTHONPATH="atlas"
python -m eval.pretriager_gate.run_eval --tasks atlas/eval/pretriager_gate_v8/tasks.json --dry-run
```

A real approved run uses the runner unchanged, for example:

```powershell
$env:PYTHONPATH="atlas"
python -m eval.pretriager_gate.run_eval `
  --tasks atlas/eval/pretriager_gate_v8/tasks.json `
  --work <fresh-run-directory> `
  --model gpt-6.1-sol `
  --cap-usd 5.0
```
