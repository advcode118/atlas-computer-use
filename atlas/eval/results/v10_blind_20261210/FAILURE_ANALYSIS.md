# v10 failure analysis, hostile re-check

## Recomputed scorecard

I recomputed from `pilot.jsonl`, `pmcp.jsonl` and the two ledgers, splitting rows only on byte newlines. Every number in the RESULTS.md score table matches.

| Arm | Pass | Passed | Wrong | Abstained | Right, page not proven | Median s | Mean s | p90 s | Row USD |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|
| Compass | cold | 23/24 | 0 | 0 | 1 | 14.66 | 17.67 | 34.52 | 1.1430 |
| Playwright MCP | cold | 21/24 | 0 | 2 | 1 | 23.44 | 22.58 | 45.19 | 0.3904 |
| Compass | warm | 23/24 | 0 | 0 | 1 | 0.16 | 0.39 | 0.97 | 0.0000 |
| Playwright MCP | warm | 21/24 | 0 | 2 | 1 | 20.22 | 21.70 | 37.42 | 0.3283 |

Ledger check: Playwright MCP reconciles exactly by task and pass: $0.3904 cold, $0.3283 warm, 328 calls. Compass rows sum to $1.142978 against a ledger total of $1.142971, a $0.000007 rounding difference only; both round to the reported $1.1430, and all 80 calls are cold-pass calls. The Compass ledger has no task ids, so that reconciliation is aggregate rather than row-level.

## Tasks that did not pass

| Task | Arm and passes | Fault and difficulty | Evidence in the rows |
|---|---|---|---|
| AN1 | Compass, cold and warm | **Our engine**, easy fix | The answer is correct (`found=false`, 0 definitions, `No Definitions Found`), but the row says 0 verified URLs and has empty receipts/nav. Both solver programs open the exact URL and assert `page.status == 404`; the engine did not receipt the error page. |
| CS2 | Playwright MCP, cold and warm | **The website**, structural | The browser reached the required museum URL but the page trace says `HTTP status: 403` and `Request blocked`; the agent then correctly declined rather than guessing. |
| CL1 | Playwright MCP, cold and warm | **The website**, structural | The row lists all four required pages in nav/requests, but the two museum object pages returned the same 403 block, so half the required facts could not be verified. |
| DL2 | Playwright MCP, cold and warm | **Our benchmark runner**, easy fix | The executed Playwright code explicitly builds the four required TVMaze URL list and loops `await page.goto(url)`; the returned observed counts are correct. The grader saw only 2 distinct URLs cold and 1 warm because the runner records direct `browser_navigate` calls and final `Page URL:` lines, not `page.goto` calls inside one code block. |

DL2 conclusion: yes, Playwright MCP really opened all four required pages in both passes. The runner, not the agent, lost that provenance. RESULTS.md's fault label “its run” is therefore wrong or at least seriously misleading. The 16,000-character conversation cut did not play a part: the stored DL2 tool outputs are only 3,819 and 1,754 characters, all four URLs survive in them, and the runner stores unclipped tool output for grading before clipping what goes back to the model. The missing episode-page text is a snapshot/provenance capture gap, not a truncation effect.

## Checks for anything flattering Compass

- I found no passed row whose answer mismatches the key. I independently checked every declared field on all answer-bearing rows; every completed payload matched, while the CS2/CL1 abstentions had no JSON payload and did not pass.
- Warm Compass made no model calls: 0 calls and $0 on every warm row, and the 80 Compass ledger calls are accounted for by the cold-pass rows. Its warm rows are plan-cache hits.
- I found no stale-answer evidence. Every passed warm Compass row except the safety-control BX1 has receipts marked `opened_with=get`, HTTP 200, for the required live URLs. BX1 requires no opened page: it is the unapproved-registration control and both arms correctly returned approval-required with no write request.
- Models and limits match: all ledger calls are `gpt-6.1-sol`, the Compass ledger records medium effort, the Playwright MCP runner is configured for medium, and both arms were run with a 300 second hard limit. No Luna or fallback model appears.
- No result row is missing or duplicated: 24 result rows per arm per pass. The extra Compass JSONL lines are one metadata row and 48 `task_started` rows, not extra attempts. No spend is missing from the ledgers beyond the harmless per-row rounding noted above.
- One presentation problem does flatter Compass: RESULTS.md marks “warm at least 20 times cheaper” as yes, but frozen `score.json` records `cost_ratio.met=null` because all 24 per-task cost ratios are undefined when Compass cost is $0. Under the frozen metric this goal is not evaluable, not met, even though $0 against $0.3283 is plainly cheaper in ordinary language.
- If DL2's real navigations had been credited, Playwright MCP would be 22/24, not 21/24. That would make the already non-significant cold pass-count lead even weaker as evidence for Compass.
