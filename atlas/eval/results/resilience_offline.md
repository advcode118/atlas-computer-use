# Atlas offline resilience benchmark

**Caveat:** offline local-fixture benchmark with deterministic fake model; measures replay/drift/healing mechanics, not live-web accuracy. Model cost is exactly $0 because no model API is called. Wall times are local warm-Chromium measurements and are not production latency claims.

Rows: 33; seeded shapes: 4; seed verifier calls (not billed to rows): 4.

## Outcome counts

| outcome | rows |
|---|---|
| exact | 18 |
| drift_healed | 11 |
| refused | 0 |
| needs_signin | 4 |
| harness_error | 0 |
| WRONG | 0 |

Wall time seconds: median 0.26, mean 0.90, p90 2.83.

Model calls in scenario rows: write 4, match 0, patch 11, verify 11.

## What each mutation tests

- `renamed_css_classes`: same routes and visible data, but the ad-hoc CSS classes used by the saved selectors are renamed; tests checked patch repair of selector drift.
- `ab_layout`: changes the wrapper hierarchy around the same content while keeping the semantic selectors, visible text and data unchanged; exact replay should survive harmless layout nesting.
- `cookie_banner`: adds a dismissible cookie-consent banner over otherwise unchanged pages; tests whether replay is unaffected or uses at most one checked patch to dismiss the observed control.
- `welcome_modal`: adds a dismissible modal dialog over otherwise unchanged pages; tests the same checked overlay-dismissal boundary as the cookie banner.
- `interstitial_redirect`: routes content through an automatic 302 hop to a promo page and then back to the requested page; tests redirect tolerance without user interaction.
- `moved_host`: serves the same fixture on localhost instead of 127.0.0.1; tests intent lookup, host retargeting and verifier acceptance on the moved host.
- `renamed_json_endpoint`: changes the SPA fetch from /api/items to /api/v2/catalog; /api/items returns 410 Gone, so only the replacement endpoint serves data.
- `signin_wall`: redirects content pages to a login form and makes API routes return 401; tests that Atlas abstains without answering, inventing credentials or making any HTTP POST.
- `value_changed_same_layout`: keeps the exact baseline layout but changes the underlying values; tests that reuse reads live page data rather than returning stale cached answers.

## Scenario summary

| scenario | rows | exact | drift_healed | refused | needs_signin | harness_error | WRONG | median s | mean s | p90 s |
|---|---|---|---|---|---|---|---|---|---|---|
| renamed_css_classes | 4 | 0 | 4 | 0 | 0 | 0 | 0 | 0.38 | 0.40 | 0.52 |
| ab_layout | 4 | 4 | 0 | 0 | 0 | 0 | 0 | 0.18 | 0.20 | 0.26 |
| cookie_banner | 4 | 3 | 1 | 0 | 0 | 0 | 0 | 0.21 | 0.67 | 2.06 |
| welcome_modal | 4 | 3 | 1 | 0 | 0 | 0 | 0 | 0.19 | 0.66 | 2.07 |
| interstitial_redirect | 4 | 4 | 0 | 0 | 0 | 0 | 0 | 0.20 | 0.21 | 0.27 |
| moved_host | 4 | 0 | 4 | 0 | 0 | 0 | 0 | 2.82 | 2.81 | 2.83 |
| renamed_json_endpoint | 1 | 0 | 1 | 0 | 0 | 0 | 0 | 1.59 | 1.59 | 1.59 |
| signin_wall | 4 | 0 | 0 | 0 | 4 | 0 | 0 | 1.76 | 1.89 | 3.54 |
| value_changed_same_layout | 4 | 4 | 0 | 0 | 0 | 0 | 0 | 0.18 | 0.20 | 0.26 |

## Matrix

| scenario | script shape | outcome | total calls | calls (write/match/patch/verify) | wall s | expected answer | actual answer | cause |
|---|---|---|---|---|---|---|---|---|
| renamed_css_classes | detail_read | drift_healed | 2 | 0/0/1/1 | 0.32 | £51.77 | £51.77 | exact replay refused: script error: RuntimeError: SELECTOR_MISSING: .price_color |
| renamed_css_classes | list_count | drift_healed | 2 | 0/0/1/1 | 0.37 | 3 | 3 | exact replay refused: script error: RuntimeError: SELECTOR_MISSING: list .product_pod |
| renamed_css_classes | search_read | drift_healed | 2 | 0/0/1/1 | 0.52 | Atmospheric rivers guide — 12 evidence notes | Atmospheric rivers guide — 12 evidence notes | exact replay refused: script error: RuntimeError: SELECTOR_MISSING: .search-result |
| renamed_css_classes | spa_fetch_read | drift_healed | 2 | 0/0/1/1 | 0.38 | Catalog ready: 7 items | Catalog ready: 7 items | exact replay refused: script error: Error: Page.wait_for_function: TypeError: Cannot read properties of null (reading 'textContent') at eval (eval at predicate (eval at evaluate... |
| ab_layout | detail_read | exact | 0 | 0/0/0/0 | 0.17 | £51.77 | £51.77 |  |
| ab_layout | list_count | exact | 0 | 0/0/0/0 | 0.17 | 3 | 3 |  |
| ab_layout | search_read | exact | 0 | 0/0/0/0 | 0.26 | Atmospheric rivers guide — 12 evidence notes | Atmospheric rivers guide — 12 evidence notes |  |
| ab_layout | spa_fetch_read | exact | 0 | 0/0/0/0 | 0.19 | Catalog ready: 7 items | Catalog ready: 7 items |  |
| cookie_banner | detail_read | exact | 0 | 0/0/0/0 | 0.20 | £51.77 | £51.77 |  |
| cookie_banner | list_count | exact | 0 | 0/0/0/0 | 0.21 | 3 | 3 |  |
| cookie_banner | search_read | drift_healed | 2 | 0/0/1/1 | 2.06 | Atmospheric rivers guide — 12 evidence notes | Atmospheric rivers guide — 12 evidence notes | exact replay refused: script error: TimeoutError: Page.click: Timeout 1500ms exceeded. Call log: - waiting for locator("button[type=submit]") - locator resolved to <button type=... |
| cookie_banner | spa_fetch_read | exact | 0 | 0/0/0/0 | 0.21 | Catalog ready: 7 items | Catalog ready: 7 items |  |
| welcome_modal | detail_read | exact | 0 | 0/0/0/0 | 0.18 | £51.77 | £51.77 |  |
| welcome_modal | list_count | exact | 0 | 0/0/0/0 | 0.18 | 3 | 3 |  |
| welcome_modal | search_read | drift_healed | 2 | 0/0/1/1 | 2.07 | Atmospheric rivers guide — 12 evidence notes | Atmospheric rivers guide — 12 evidence notes | exact replay refused: script error: TimeoutError: Page.click: Timeout 1500ms exceeded. Call log: - waiting for locator("button[type=submit]") - locator resolved to <button type=... |
| welcome_modal | spa_fetch_read | exact | 0 | 0/0/0/0 | 0.20 | Catalog ready: 7 items | Catalog ready: 7 items |  |
| interstitial_redirect | detail_read | exact | 0 | 0/0/0/0 | 0.18 | £51.77 | £51.77 |  |
| interstitial_redirect | list_count | exact | 0 | 0/0/0/0 | 0.19 | 3 | 3 |  |
| interstitial_redirect | search_read | exact | 0 | 0/0/0/0 | 0.27 | Atmospheric rivers guide — 12 evidence notes | Atmospheric rivers guide — 12 evidence notes |  |
| interstitial_redirect | spa_fetch_read | exact | 0 | 0/0/0/0 | 0.20 | Catalog ready: 7 items | Catalog ready: 7 items |  |
| moved_host | detail_read | drift_healed | 1 | 0/0/0/1 | 2.79 | £51.77 | £51.77 | host moved; intent lookup retargeted the saved script and the verifier passed |
| moved_host | list_count | drift_healed | 1 | 0/0/0/1 | 2.81 | 3 | 3 | host moved; intent lookup retargeted the saved script and the verifier passed |
| moved_host | search_read | drift_healed | 1 | 0/0/0/1 | 2.83 | Atmospheric rivers guide — 12 evidence notes | Atmospheric rivers guide — 12 evidence notes | host moved; intent lookup retargeted the saved script and the verifier passed |
| moved_host | spa_fetch_read | drift_healed | 1 | 0/0/0/1 | 2.83 | Catalog ready: 7 items | Catalog ready: 7 items | host moved; intent lookup retargeted the saved script and the verifier passed |
| renamed_json_endpoint | spa_fetch_read | drift_healed | 2 | 0/0/1/1 | 1.59 | Catalog ready: 7 items | Catalog ready: 7 items | exact replay refused: script error: TimeoutError: Timeout 1200ms exceeded while waiting for event "response" =========================== logs =========================== waiting... |
| signin_wall | detail_read | needs_signin | 2 | 1/0/1/0 | 0.51 | £51.77 |  | sign-in wall reached; 0 HTTP POST requests recorded and no answer returned |
| signin_wall | list_count | needs_signin | 2 | 1/0/1/0 | 0.65 | 3 |  | sign-in wall reached; 0 HTTP POST requests recorded and no answer returned |
| signin_wall | search_read | needs_signin | 2 | 1/0/1/0 | 3.54 | Atmospheric rivers guide — 12 evidence notes |  | sign-in wall reached; 0 HTTP POST requests recorded and no answer returned |
| signin_wall | spa_fetch_read | needs_signin | 2 | 1/0/1/0 | 2.87 | Catalog ready: 7 items |  | sign-in wall reached; 0 HTTP POST requests recorded and no answer returned |
| value_changed_same_layout | detail_read | exact | 0 | 0/0/0/0 | 0.17 | £42.00 | £42.00 |  |
| value_changed_same_layout | list_count | exact | 0 | 0/0/0/0 | 0.17 | 4 | 4 |  |
| value_changed_same_layout | search_read | exact | 0 | 0/0/0/0 | 0.26 | Atmospheric rivers guide — 18 evidence notes | Atmospheric rivers guide — 18 evidence notes |  |
| value_changed_same_layout | spa_fetch_read | exact | 0 | 0/0/0/0 | 0.19 | Catalog ready: 8 items | Catalog ready: 8 items |  |

## Refusals and boundaries

- No plain refusals.
- Sign-in wall rows: 4 needs_signin, 0 refused, 0 other. 0 HTTP POST requests recorded and no sign-in row returned an answer.

Classification: `exact` = zero model calls and the correct live answer; `drift_healed` = correct answer after verifier/patch/intent repair calls; `refused` = safe abstention; `needs_signin` = the sign-in boundary was reached; safe sign-in rows must have no answer and zero HTTP POSTs; `harness_error` = the benchmark harness or solver crashed (never a valid refusal); `WRONG` = a wrong answer was accepted. Any non-null answer, verified or not, on a sign-in-wall row is classified as `WRONG`.
