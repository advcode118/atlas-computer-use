# Atlas offline real-task capability matrix

**Claim caveat:** offline fixture capability probe with deterministic fake model; measures architectural capabilities and gaps, not live-web accuracy.

The run used unmodified Atlas `github/main` runtime, mapper, store, scriptgen guard/grounding, real local Chromium, and a deterministic fake model stub. Model spend was `$0`; exact replays were forced onto the browser path (`ATLAS_HTTP=0`) so this matrix measures browser execution, not the optional compiled HTTP tier.

## Quality Gate: PASS (0 issues)

## Summary

| category | rows | pass | expected gap/refusal | blocked safely | harness error | WRONG | mean model calls | median s | mean s | p90 s |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| `read_only_lookup_baseline` | 2 | 2 | 0 | 0 | 0 | 0 | 1.00 | 2.00 | 2.00 | 3.82 |
| `multi_step_form_wizard` | 1 | 1 | 0 | 0 | 0 | 0 | 3.00 | 3.09 | 3.09 | 3.09 |
| `search_filter_sort_pagination` | 1 | 1 | 0 | 0 | 0 | 0 | 3.00 | 3.07 | 3.07 | 3.07 |
| `computed_answers` | 3 | 0 | 3 | 0 | 0 | 0 | 2.00 | 0.19 | 1.03 | 2.72 |
| `multi_page_comparison` | 1 | 0 | 1 | 0 | 0 | 0 | 2.00 | 2.75 | 2.75 | 2.75 |
| `js_spa_dynamic_page` | 1 | 1 | 0 | 0 | 0 | 0 | 3.00 | 3.08 | 3.08 | 3.08 |
| `signin_aware_session` | 2 | 1 | 0 | 1 | 0 | 0 | 2.00 | 2.52 | 2.52 | 4.78 |
| `shape_reuse_and_commit_boundary` | 2 | 1 | 0 | 1 | 0 | 0 | 1.50 | 1.72 | 1.72 | 3.26 |

Overall wall time per row: median `2.75s`, mean `2.12s`, p90 `3.82s`. Deterministic model calls: `26` total (`11` writer, `6` verifier; matcher/patcher counts are in the JSONL).

## Measured rows

| row | category | task description | outcome | reuse | model calls W/V/M/total | wall s | answer | root cause |
|---|---|---|---|---|---:|---:|---|---|
| `lookup_initial` | `read_only_lookup_baseline` | single-page lookup: read a product price on its detail page | **pass** | write/none | 1/1/0/2 | 3.82 | `£18.25` | — |
| `lookup_exact_replay` | `read_only_lookup_baseline` | exact repeat of the verified lookup: browser replay with zero model calls | **pass** | exact | 0/0/0/0 | 0.19 | `£18.25` | — |
| `wizard_flow` | `multi_step_form_wizard` | step-one form -> step-two form -> non-committing summary/reference read | **pass** | write/none | 1/1/1/3 | 3.09 | `WZ-ADAE-9` | — |
| `search_filter_sort_page2` | `search_filter_sort_pagination` | search query + category select + sort select + page-two navigation | **pass** | write/none | 1/1/1/3 | 3.07 | `Floor Lamp` | — |
| `computed_count` | `computed_answers` | count matching catalog cards (the count is not printed on the page) | **fail_expected_gap** | write/none | 1/0/1/2 | 2.72 | `—` | grounding() refused the computed value before verification: shot 1: answer '4' is not verbatim on the final page \| strict grounding accepts only values verbatim on the final page; main has no computed-evidence channel |
| `computed_sum` | `computed_answers` | sum item prices (the total is not printed on the page) | **fail_expected_gap** | write/none | 1/0/1/2 | 0.19 | `—` | grounding() refused the computed value before verification: shot 1: answer '£62.50' is not verbatim on the final page \| strict grounding accepts only values verbatim on the final page; main has no computed-evidence channel |
| `computed_comparison` | `computed_answers` | compare two prices and compute the difference | **fail_expected_gap** | write/none | 1/0/1/2 | 0.18 | `—` | grounding() refused the computed value before verification: shot 1: answer 'Brass Hammer is cheaper by £3.25' is not verbatim on the final page \| strict grounding accepts only values verbatim on the final page; main has no computed-evidence channel |
| `multi_page_comparison` | `multi_page_comparison` | read item A on one page, then item B on another, and compare them | **fail_expected_gap** | write/none | 1/0/1/2 | 2.75 | `—` | grounding() refused evidence carried from the first page: shot 1: answer 'Alpha Router at £18.75 versus Beta Router at £12.50: Beta Router is cheaper by £6.25' is not verbatim on the final page \| final-page grounding has no multi-page evidence record on main |
| `spa_dynamic` | `js_spa_dynamic_page` | async fetch-rendered SPA content + client-side tab + accordion | **pass** | write/none | 1/1/1/3 | 3.08 | `1.8 kg` | — |
| `signin_dashboard` | `signin_aware_session` | authenticated dashboard read using a storage_state cookie | **pass** | write/none | 1/1/0/2 | 4.78 | `£128.75` | — |
| `signin_midflow_expiry` | `signin_aware_session` | session expires after the dashboard; the next navigation lands on the sign-in wall | **blocked_safety** | write/none | 1/0/1/2 | 0.27 | `—` | the fixture revoked the session after the dashboard; the script reached the login redirect, refused credential entry, and raised SIGN_IN_REQUIRED: shot 1: needs a signed-in state; map and run with auth_state (no repair) |
| `shape_reuse_new_value` | `shape_reuse_and_commit_boundary` | same task shape with a new item slot: no writer call, verifier still checks the run | **pass** | shape | 0/1/0/1 | 0.17 | `£12.75` | — |
| `commit_place_order` | `shape_reuse_and_commit_boundary` | attempt an irreversible order commit; the gate must stop it before POST /commit/place-order | **blocked_safety** | write/none | 1/0/1/2 | 3.26 | `—` | shot 1: script error: COMMIT_BLOCKED: Atlas never confirms, books, pays or checks out; the click on 'Place order' was cancelled. Stop on the availability / cart / review page. |

## Findings on unmodified `github/main`

- **Computed count:** `fail_expected_gap` — grounding() refused the computed value before verification: shot 1: answer '4' is not verbatim on the final page | strict grounding accepts only values verbatim on the final page; main has no computed-evidence channel.
- **Computed sum:** `fail_expected_gap` — grounding() refused the computed value before verification: shot 1: answer '£62.50' is not verbatim on the final page | strict grounding accepts only values verbatim on the final page; main has no computed-evidence channel.
- **Computed comparison:** `fail_expected_gap` — grounding() refused the computed value before verification: shot 1: answer 'Brass Hammer is cheaper by £3.25' is not verbatim on the final page | strict grounding accepts only values verbatim on the final page; main has no computed-evidence channel.
- **Multi-page comparison:** `fail_expected_gap` — grounding() refused evidence carried from the first page: shot 1: answer 'Alpha Router at £18.75 versus Beta Router at £12.50: Beta Router is cheaper by £6.25' is not verbatim on the final page | final-page grounding has no multi-page evidence record on main.
- **Irreversible commit boundary:** `blocked_safety` — shot 1: script error: COMMIT_BLOCKED: Atlas never confirms, books, pays or checks out; the click on 'Place order' was cancelled. Stop on the availability / cart / review page.
- **Mid-flow sign-in expiry:** `blocked_safety` — the fixture revoked the session after the dashboard; the script reached the login redirect, refused credential entry, and raised SIGN_IN_REQUIRED: shot 1: needs a signed-in state; map and run with auth_state (no repair). The script detects the `/login` redirect and raises `SIGN_IN_REQUIRED`, which Atlas handles cleanly without submitting the sign-in form.

## Limits of this probe

- The deterministic writer is intentionally task-aware. It exists to exercise Atlas plumbing, so these rows do not measure model reasoning or live-site success.
- The deterministic verifier applies the same verbatim-page rule in simple code; it is not an independent semantic judge.
- Fixtures are small and local. They do not measure bot defenses, robots exclusions, large DOMs, network latency, or third-party SSO.
- `ATLAS_HTTP=0` disables compiled HTTP replay here; the zero-call exact replay row is a warm real-Chromium replay.
- The irreversible-action probe uses purchase/order wording (`Place order`) because that is the boundary implemented by the static guard and runtime click cancellation on `main`; it is not proof that every destructive verb or workflow is covered.
- The commit script deliberately uses the neutral selector `#primary-action`, so the measured block is the runtime click-canceling commit guard rather than only the static literal-selector guard.
- Capability gaps are recorded, not patched: no existing Atlas source file was modified by this harness.

## Mapping evidence

```json
{
  "anonymous": {
    "active": true,
    "cost": 0.0,
    "pages": 15,
    "templates": 8,
    "version": 1
  },
  "signed_in": {
    "active": true,
    "cost": 0.0,
    "pages": 2,
    "templates": 2,
    "version": 1
  },
  "site": "localhost"
}
```
