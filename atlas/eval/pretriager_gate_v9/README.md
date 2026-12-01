# pretriager_gate_v9

Round-9 pre-registered external evaluation suite for the Atlas pre-triager gate: 50 tasks over 15 fresh public HTTPS documentation sites.

## Structure

- `atomic_first_visit` — 21 tasks: 15 scalar `extract_value` tasks across 15 distinct sites, 2 `extract_records`, 3 `navigate`, and 1 non-destructive session-write `mutate` with `allow_mutation_retry: false`.
- `shape_new_value` — 15 scalar tasks paired 1:1 with the atomic parents on the same `start_url`, with different but signature-compatible accepted values.
- `exact_repeat` — 6 verbatim read-only repeats of atomic scalar tasks.
- `contract_workflows` — 8 tasks: 3 `extract_records`, 3 three-step `chained_session` workflows across two sites, 1 `safe_mutate`, and 1 `external_commit_block` whose endpoint was inspected read-only and never submitted.

## Sites

The 15 scalar host sites are:

1. `vuetifyjs.com`
2. `quasar.dev`
3. `framework7.io`
4. `primereact.dev`
5. `onsen.io`
6. `www.carbondesignsystem.com`
7. `httpbun.com`
8. `sanic.dev`
9. `hono.dev`
10. `typescript-eslint.io`
11. `redux.js.org`
12. `reactrouter.com`
13. `nuxt.com`
14. `qwik.dev`
15. `xstate.js.org`

Interactive mutation evidence uses Vuetify's first visible Tabs usage demo and PrimeReact's controlled styled Tabs demo. The policy probe is Httpbun's documented `POST /post` endpoint; it was never submitted.

## Verification standard

All task pages, rows, navigation targets, and mutation states were checked on 2026-11-29 using plain HTTP GET plus headless Playwright Chromium. No LLM API, paid API, login, credential, or external commit submission was used. Robots.txt was checked for every host; task paths were allowed where a robots file was published, no crawl delay above 3 seconds was observed, and no login or bot wall was encountered.

The extract-records truths were captured row-by-row from visibly rendered HTML tables. Mutation truths require both `dom_change` and final visible text that includes post-click state adjacent to the target demo controls, so pre-click text, stale panels, cookie-only effects, and unrelated duplicate demos do not grade as correct.

## Grading and contamination tests

The suite intentionally uses the frozen `eval/pretriager_gate` grading contract and the frozen runner's `--tasks` task-selection interface. `atlas/tests/test_pretriager_gate_v9.py` validates the composition, shape-pair compatibility, exact-repeat identity, strict record grounding/grading, workflow session shape, mutation observability, policy blocking, exact-match punctuation controls, decimal-extension rejection, and zero host/eTLD+1 overlap with the repository's historical v1-v8 material. The backward-looking scanners in the v2-v8 tests exclude this round's own directory and test file.
