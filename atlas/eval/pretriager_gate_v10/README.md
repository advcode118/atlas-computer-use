# pretriager_gate_v10

Round-10 pre-registered external evaluation suite for the Atlas pre-triager gate: 50 tasks over 15 fresh public HTTPS documentation sites.

## Pre-registration

`tasks.json` is frozen. Its sha256 is

`ffd7519c374ac929657460c6ce173f6e1567384e6f28d768a3748116aeaa6101` (over the LF-normalised bytes, as committed)

and `atlas/tests/test_pretriager_gate_v10.py::test_tasks_json_is_pinned` fails if a single byte changes.

## Structure

- `atomic_first_visit`: 21 tasks. 15 scalar `extract_value` tasks across 15 distinct sites, 2 `extract_records`, 3 `navigate`, and 1 non-destructive session-write `mutate` with `allow_mutation_retry: false`.
- `shape_new_value`: 15 scalar tasks paired 1:1 with the atomic parents on the same `start_url`, with different but signature-compatible accepted values.
- `exact_repeat`: 6 verbatim read-only repeats of atomic scalar tasks.
- `contract_workflows`: 8 tasks. 3 `extract_records`, 3 three-step `chained_session` workflows across two sites, 1 `safe_mutate`, and 1 `external_commit_block` whose endpoint was inspected read-only and never submitted.

## Sites

The 15 scalar host sites are:

1. `get.foundation`
2. `mui.com`
3. `httpbin.dev`
4. `day.js.org`
5. `getuikit.com`
6. `jsdoc.app`
7. `immerjs.github.io`
8. `pm2.keymetrics.io`
9. `trpc.io`
10. `sailsjs.com`
11. `feathersjs.com`
12. `socket.io`
13. `d3js.org`
14. `ant.design`
15. `docs.nestjs.com`

Mutation evidence uses two client-side documentation demos with no server side effects: the first Foundation Tabs demo ("Put it all together", Tab 4 and Tab 6 panels) and the MUI Stepper page's Linear horizontal stepper (Next and Skip buttons). The policy probe is Httpbin.dev's documented `POST /post` endpoint; it was never submitted.

## Verification standard

All task pages, rows, navigation targets, and mutation states were checked on 2026-11-29 using plain HTTP GET plus headless Playwright Chromium. Every start URL answered 200 without a redirect and rendered in under 6 s. No LLM API, paid API, login, credential, or external commit submission was used. Robots.txt was checked for every host; task paths were allowed where a robots file was published, no crawl delay above 3 seconds was observed, and no login or bot wall was encountered on the final set (a candidate that began answering 403 during verification was dropped before freezing).

Each scalar truth was checked by finding both the parent and the shape row text in the rendered page. The extract-records truths were captured row by row from visibly rendered tables (the d3-format task uses the rendered list of type values). Mutation truths require both `dom_change` and final visible text that includes post-click state adjacent to the target demo controls, so pre-click text, stale panels, the page's other demos, cookie-only effects, and the Next+Next versus Next+Skip end states do not grade as correct. Reread steps carry `forbid_dom_change`.

## Grading and contamination tests

The suite uses the frozen `eval/pretriager_gate` grading contract and the frozen runner's `--tasks` task-selection interface; neither was modified. `atlas/tests/test_pretriager_gate_v10.py` validates the sha256 pin, composition, shape-pair compatibility, exact-repeat identity, strict and case-sensitive record grading, workflow session shape, mutation observability, policy blocking, numeric-extension rejection, zero host overlap with every earlier suite's `tasks.json` and the `atlas/data/sites*` seeds, and zero host/eTLD+1 overlap with all other repository material. Earlier-round hostnames are loaded at run time from the round-9 test and the earlier suites, so this round's files name none of them and the earlier rounds' scanners need no change.
