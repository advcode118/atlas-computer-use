<!-- BEGIN:nextjs-agent-rules -->

## This is NOT the Next.js you know

This version has breaking changes — APIs, conventions, and file structure may all differ from your training data. Read the relevant guide in `node_modules/next/dist/docs/` (resolved from this file's directory; in monorepos the `next` package may not be visible from the repo root) before writing any code. Heed deprecation notices.

This block is written and re-added by `next dev` — verify at `node_modules/next/dist/server/lib/generate-agent-files.js`. Removing it from a diff only re-creates the uncommitted change; committing it with your work keeps the tree clean.

<!-- END:nextjs-agent-rules -->

## Computer-use project: read first

Every agent working here reads `docs/HISTORY.md`, `docs/TEST_RESULTS.md` (the current scoreboard) and `NOTES.md` before changing anything. The slim cascade stack (frozen grader, cascade arm, extdev control; PRs #84–#89) is merged, so `main` is the tip: branch from `main` and open PRs against it. The `t3/*` branches and PRs #45–#83 are older and contained; do not stack on them (`docs/PR_DISPOSITION.md` records each one).

- **Product direction:** a cascade. script_first (one script, at most one grounded repair, a precision-first self-check) hands off to browser_use when the self-check is not a confident PASS. See `docs/CASCADE.md` for the selectable arm, timing and offline precision. Baselines: browser_use, playwright_mcp, stagehand. Specialists, segments, observe-first, the proxy arms and the old `loop/` browser loop were deleted; find them in git history, not in the tree. `proxy/` keeps only the script parser, settling and ignore counting that `bench/` imports.
- **Model:** `gpt-6.2-sol` at medium effort is the default for Compass and its benchmark, both arms (Alex, 22 December 2026). The older `bench/` harness still defaults to `gpt-6.1-sol`. `gpt-6-luna` is allowed only as an explicit comparison or as the fallback stage.
- **Spend:** Alex approved a fresh **$15** OpenAI budget, tracked on a new ledger `~/.cu-optimisation/openai-spend-20261117.json` ($15 project cap, $5 per-run cap, enforced in `bench/openai_spend.py`). The old ledgers (`openai-spend*.json`, $20 cap, conservatively $14.58 spent per `docs/PR_INTEGRATION_20261116/budget.md`) are closed: do not write to them and do not count them against the new budget. Resolve the open reservation (`32f86e…`, $0.012660) from the provider dashboard before the first paid run. No live probe without Alex's explicit go for that run. Claude API probes: `claude-sonnet-5-5` only, $50 total cap, last recorded total $26.022488.
- **Grading:** the post-run grade is `bench/grade.py`, frozen behind a sha256 pin test. Do not edit it without a new pin and a full offline re-grade (`python tools/regrade.py`). script_first's live run must never read task markers (`tests/test_script_cache.py::test_the_live_run_never_reads_the_answer_key`). Report mean and p90 wall time, not only the median.
- **Claim sets:** heldout3 is retired as a claim set (inspected during development). Any accuracy claim needs a fresh pre-registered external set.
- Never merge into or push to `main`, never force-push, never delete branches, never close or comment on PRs without the user's go. One task per branch and worktree, draft PRs on GitHub, push often.
- Offline tests: Python 3.11+, `pip install -e '.[dev]'`, `playwright install chromium`, `node` on PATH; `pytest -q bench/test_harness.py tests`.

## Compass long runs: measure real progress

Optimise the user's end-to-end workload, not the cheapest benchmark or the largest speedup on a subset. For speed work, preserve correctness and safety first, then reduce wall time. Track both engineering time and API spend. These development rules do not change release criteria or grant permission to run live.

### Pick the work before optimising

- **Define success once.** Record the starting SHA, goal, minimum worthwhile gain, time limit and budget. Freeze a reusable mixed development panel, grader and job weights before comparing branches. Include ordinary navigation, search, forms, dynamic pages, first visits and repeats. Count a batch as one job, not dozens of independent wins. If the user targets a narrower workload, name it explicitly.
- **Profile the baseline.** Measure where time goes, including browser startup, page loads, model calls, verification and recovery. Record how often the proposed change could help and what fraction of total wall time it could remove. If it can save at most 5% overall, don't spend the session chasing a 2x overall gain there.
- **Plan for feedback.** Reserve budget for independent validation and a final comparison. Use the rest for small, representative checks throughout development. Ask for approval early when the next decision depends on live behaviour. A budget is a ceiling, not a spending target.

### Iterate on evidence

1. State what should improve and what result would change direction. Use focused local tests and saved traces to reproduce failures, test controls and reject broken ideas quickly. Replay stops being evidence at the first unsupported observation. Re-grading historical rows does not test new code.
2. For a meaningful change, compare the candidate with the best supported version on a small, preselected mix of affected jobs and ordinary controls. Use the real browser, model and fallback path when they affect the decision. Don't wait for a finalist, pay for every edit, or spend hours refining a proxy while waiting for approval.
3. Match tasks, model, effort, workers, timeouts, browser warmth and initial state. Alternate run order for timing. Isolate stores between arms; each arm learns its own routes before repeats. An identical saved-route test can isolate a mechanism, but cannot prove end-to-end speed.
4. **Check activation and the whole panel first.** If the path rarely runs, the mixed result is flat, or a regression erases the gain, investigate immediately. Fix the regression or move to a larger bottleneck. Never replace a disappointing panel with easier sites, larger batches or a favourable subset. Keep specialised results separate, even on real websites.
5. Compare back to the original baseline at milestones. Log `SHA pair | hypothesis | panel hash/config | activation | paired outcomes and timing | elapsed time and spend | evidence | decision`. Resume from the best supported SHA. Review the strategy when evidence contradicts it, not after an arbitrary number of edits. Stop at the agreed limits or when the next decision needs approval.

### Decide what counts

- Report all jobs first: paired gains and losses, wrong answers, abstentions, interruptions and exclusions; mean and p90 wall time, calls and cost per verified success. Separate first visits from repeats. Also compare jobs both arms completed correctly so a fast failure cannot masquerade as a speedup. Investigate new wrong answers, lost successes and extra fallbacks before promotion. Never weaken verification or skip required work.
- For saved `actions_v1` runs, `python -m benchmarks.actions_v1.dev.branch_check BASE_DIR CANDIDATE_DIR` screens matched Compass rows. Exit 0 means no flags, not a win. Check provenance separately. Use an unchanged competitor's old result for development context only.
- Treat noisy or isolated gains as inconclusive. Check surprising wins for site selection, warm-up bias, shortcuts and missing work. Confirm on independent domains and task families. Keep validation separate from tuning; retire inspected sets. Only a fresh, preregistered paired run on frozen code supports a general performance claim.
- **Respect the live-run approval and spend rules above.** Even model-free live replays need approval. Specify the decision, arms, expected spend, hard limit and stop condition. Check the runner's ledger, reservations and in-flight headroom; a task-start cap alone is insufficient. Stop on invalid setup, missing accounting, unexpected zero calls on a model-dependent arm or exhausted budget. No automatic paid retries or ledger resets.
