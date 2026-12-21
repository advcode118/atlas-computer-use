<!-- BEGIN:nextjs-agent-rules -->

## This is NOT the Next.js you know

This version has breaking changes — APIs, conventions, and file structure may all differ from your training data. Read the relevant guide in `node_modules/next/dist/docs/` (resolved from this file's directory; in monorepos the `next` package may not be visible from the repo root) before writing any code. Heed deprecation notices.

This block is written and re-added by `next dev` — verify at `node_modules/next/dist/server/lib/generate-agent-files.js`. Removing it from a diff only re-creates the uncommitted change; committing it with your work keeps the tree clean.

<!-- END:nextjs-agent-rules -->

## Compass: read first

Compass (`compass-browser` on GitHub releases) lets AI agents do tasks and look things up on websites, saves the steps that worked, and repeats them with little or no model use. It ships as an MCP server and a Python package.

Before changing anything, read `README.md`. Before benchmark work, also read `benchmarks/actions_v1/HANDOFF.md` (its dated updates at the top are the newest), `benchmarks/actions_v1/RESULTS.md` and `SPEND.md`.

**Where things are**
- `compass/`: the product. It also uses `atlas/atlas/compass/`.
- `benchmarks/`: the blind sets and their results. `web/`: the Compass website. `app/`: the separate Next.js stats site.
- `bench/`, `proxy/`, `NOTES.md` and most of `docs/`: the earlier `script_first` and cascade work. It is history, not the product direction.

**Benchmarks**
- Baseline: Browser Use with the same model, `gpt-6.1-sol`.
- Bars: accuracy within 5% of Browser Use; first visits at most 1.25x its time and 1.2x its cost; repeats at least 3x faster and 3x cheaper.
- Preregister and pin each blind set before its run, run it once, and publish the result either way. It is then retired: never tune on it and then claim it. A new claim needs a new set on unused sites.
- `grade()` in `benchmarks/actions_v1/run.py` and `bench/grade.py` are frozen.
- Never work around bot checks. Exclude a blocked site for both tools and say so.
- Report wrong answers and exclusions openly, with mean and p90 times.

**Spend**
- OpenAI cap: $100 in total, on the one shared ledger `~/.cu-optimisation/openai-spend-compass-v1.json`. `SPEND.md` has the running total. Never split, reset or replace the ledger, and leave the older ones alone.
- Every paid run needs Alex's explicit go. No Anthropic API spend.
- Never print or commit the OpenAI key.

**Git and releases**
- Branch from `main`, one task per branch and worktree, draft PRs, push often. The GitHub remote may be called `github`; check with `git remote -v`.
- Without Alex's go: no merging or pushing to `main`, no force-push, no deleting branches, no closing or commenting on PRs, and no GitHub release, PyPI publish or website deploy.

**Tests** (Python 3.11+, `node` on PATH)
- Setup: `pip install -e '.[dev,mcp]' -r atlas/requirements-postgres.txt`, then `playwright install chromium`.
- Compass only: `pytest -q tests/test_compass*.py` with `PYTHONPATH` set to the repo root and `atlas/`.
- Before calling a PR ready, run what CI runs: `ruff check .`, `pytest -q bench/test_harness.py tests`, and `python -m pytest -q tests` from `atlas/`.
- `test_blind_v1_manifest_integrity` can fail on Windows because of line endings; it passes on CI.
