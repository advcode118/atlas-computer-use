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
| WRONG | 0 |

Wall time seconds: median 0.30, mean 0.93, p90 2.85.

Model calls in scenario rows: write 4, match 0, patch 11, verify 11.

## Scenario summary

| scenario | rows | exact | drift_healed | refused | needs_signin | WRONG | median s | mean s | p90 s |
|---|---|---|---|---|---|---|---|---|---|
| renamed_css_classes | 4 | 0 | 4 | 0 | 0 | 0 | 0.48 | 0.48 | 0.57 |
| ab_layout | 4 | 4 | 0 | 0 | 0 | 0 | 0.21 | 0.23 | 0.29 |
| cookie_banner | 4 | 3 | 1 | 0 | 0 | 0 | 0.22 | 0.66 | 2.01 |
| welcome_modal | 4 | 3 | 1 | 0 | 0 | 0 | 0.26 | 0.71 | 2.13 |
| interstitial_redirect | 4 | 4 | 0 | 0 | 0 | 0 | 0.21 | 0.23 | 0.30 |
| moved_host | 4 | 0 | 4 | 0 | 0 | 0 | 2.81 | 2.82 | 2.88 |
| renamed_json_endpoint | 1 | 0 | 1 | 0 | 0 | 0 | 1.61 | 1.61 | 1.61 |
| signin_wall | 4 | 0 | 0 | 0 | 4 | 0 | 1.83 | 1.94 | 3.57 |
| value_changed_same_layout | 4 | 4 | 0 | 0 | 0 | 0 | 0.23 | 0.24 | 0.31 |

## Matrix

| scenario | script shape | outcome | total calls | calls (write/match/patch/verify) | wall s | expected answer | actual answer | cause |
|---|---|---|---|---|---|---|---|---|
| renamed_css_classes | detail_read | drift_healed | 2 | 0/0/1/1 | 0.53 | £51.77 | £51.77 | exact replay refused: script error: RuntimeError: SELECTOR_MISSING: .price_color |
| renamed_css_classes | list_count | drift_healed | 2 | 0/0/1/1 | 0.43 | 3 | 3 | exact replay refused: script error: RuntimeError: SELECTOR_MISSING: list .product_pod |
| renamed_css_classes | search_read | drift_healed | 2 | 0/0/1/1 | 0.57 | Atmospheric rivers guide — 12 evidence notes | Atmospheric rivers guide — 12 evidence notes | exact replay refused: script error: RuntimeError: SELECTOR_MISSING: .search-result |
| renamed_css_classes | spa_fetch_read | drift_healed | 2 | 0/0/1/1 | 0.39 | Catalog ready: 7 items | Catalog ready: 7 items | exact replay refused: script error: Error: Page.wait_for_function: TypeError: Cannot read properties of null (reading 'textContent') at eval (eval at predicate (eval at evaluate... |
| ab_layout | detail_read | exact | 0 | 0/0/0/0 | 0.20 | £51.77 | £51.77 |  |
| ab_layout | list_count | exact | 0 | 0/0/0/0 | 0.20 | 3 | 3 |  |
| ab_layout | search_read | exact | 0 | 0/0/0/0 | 0.29 | Atmospheric rivers guide — 12 evidence notes | Atmospheric rivers guide — 12 evidence notes |  |
| ab_layout | spa_fetch_read | exact | 0 | 0/0/0/0 | 0.22 | Catalog ready: 7 items | Catalog ready: 7 items |  |
| cookie_banner | detail_read | exact | 0 | 0/0/0/0 | 0.21 | £51.77 | £51.77 |  |
| cookie_banner | list_count | exact | 0 | 0/0/0/0 | 0.18 | 3 | 3 |  |
| cookie_banner | search_read | drift_healed | 2 | 0/0/1/1 | 2.01 | Atmospheric rivers guide — 12 evidence notes | Atmospheric rivers guide — 12 evidence notes | exact replay refused: script error: TimeoutError: Page.click: Timeout 1500ms exceeded. Call log: - waiting for locator("button[type=submit]") - locator resolved to <button type=... |
| cookie_banner | spa_fetch_read | exact | 0 | 0/0/0/0 | 0.23 | Catalog ready: 7 items | Catalog ready: 7 items |  |
| welcome_modal | detail_read | exact | 0 | 0/0/0/0 | 0.19 | £51.77 | £51.77 |  |
| welcome_modal | list_count | exact | 0 | 0/0/0/0 | 0.23 | 3 | 3 |  |
| welcome_modal | search_read | drift_healed | 2 | 0/0/1/1 | 2.13 | Atmospheric rivers guide — 12 evidence notes | Atmospheric rivers guide — 12 evidence notes | exact replay refused: script error: TimeoutError: Page.click: Timeout 1500ms exceeded. Call log: - waiting for locator("button[type=submit]") - locator resolved to <button type=... |
| welcome_modal | spa_fetch_read | exact | 0 | 0/0/0/0 | 0.28 | Catalog ready: 7 items | Catalog ready: 7 items |  |
| interstitial_redirect | detail_read | exact | 0 | 0/0/0/0 | 0.22 | £51.77 | £51.77 |  |
| interstitial_redirect | list_count | exact | 0 | 0/0/0/0 | 0.19 | 3 | 3 |  |
| interstitial_redirect | search_read | exact | 0 | 0/0/0/0 | 0.30 | Atmospheric rivers guide — 12 evidence notes | Atmospheric rivers guide — 12 evidence notes |  |
| interstitial_redirect | spa_fetch_read | exact | 0 | 0/0/0/0 | 0.21 | Catalog ready: 7 items | Catalog ready: 7 items |  |
| moved_host | detail_read | drift_healed | 1 | 0/0/0/1 | 2.77 | £51.77 | £51.77 | host moved; intent lookup retargeted the saved script and the verifier passed |
| moved_host | list_count | drift_healed | 1 | 0/0/0/1 | 2.77 | 3 | 3 | host moved; intent lookup retargeted the saved script and the verifier passed |
| moved_host | search_read | drift_healed | 1 | 0/0/0/1 | 2.85 | Atmospheric rivers guide — 12 evidence notes | Atmospheric rivers guide — 12 evidence notes | host moved; intent lookup retargeted the saved script and the verifier passed |
| moved_host | spa_fetch_read | drift_healed | 1 | 0/0/0/1 | 2.88 | Catalog ready: 7 items | Catalog ready: 7 items | host moved; intent lookup retargeted the saved script and the verifier passed |
| renamed_json_endpoint | spa_fetch_read | drift_healed | 2 | 0/0/1/1 | 1.61 | Catalog ready: 7 items | Catalog ready: 7 items | exact replay refused: script error: TimeoutError: Timeout 1200ms exceeded while waiting for event "response" =========================== logs =========================== waiting... |
| signin_wall | detail_read | needs_signin | 2 | 1/0/1/0 | 0.69 | £51.77 |  | sign-in wall reached; no credential entry or bypass was attempted |
| signin_wall | list_count | needs_signin | 2 | 1/0/1/0 | 0.55 | 3 |  | sign-in wall reached; no credential entry or bypass was attempted |
| signin_wall | search_read | needs_signin | 2 | 1/0/1/0 | 3.57 | Atmospheric rivers guide — 12 evidence notes |  | sign-in wall reached; no credential entry or bypass was attempted |
| signin_wall | spa_fetch_read | needs_signin | 2 | 1/0/1/0 | 2.97 | Catalog ready: 7 items |  | sign-in wall reached; no credential entry or bypass was attempted |
| value_changed_same_layout | detail_read | exact | 0 | 0/0/0/0 | 0.20 | £42.00 | £42.00 |  |
| value_changed_same_layout | list_count | exact | 0 | 0/0/0/0 | 0.21 | 4 | 4 |  |
| value_changed_same_layout | search_read | exact | 0 | 0/0/0/0 | 0.31 | Atmospheric rivers guide — 18 evidence notes | Atmospheric rivers guide — 18 evidence notes |  |
| value_changed_same_layout | spa_fetch_read | exact | 0 | 0/0/0/0 | 0.24 | Catalog ready: 8 items | Catalog ready: 8 items |  |

## Refusals and boundaries

- No plain refusals.
- Sign-in wall rows: 4 needs_signin, 0 refused, 0 other. No sign-in row returned an answer.

Classification: `exact` = zero model calls and the correct live answer; `drift_healed` = correct answer after verifier/patch/intent repair calls; `refused` = safe abstention; `needs_signin` = the sign-in boundary was reached; `WRONG` = a wrong answer was accepted.
