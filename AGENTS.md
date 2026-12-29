## Compass: read first

This repo is one product: **Compass** (`compass-browser` on PyPI and GitHub). An AI agent gets a website task right the first time; Compass saves the steps, and the next time does it faster and cheaper. It ships as an MCP server and a Python package. Alex decided on 29 December 2026 to keep Compass only and archive the rest.

**Before you choose or start:** read `docs/PRINCIPLES.md` and name the principle you used. Read `docs/GOALS.md`, name the goal you move, and run that goal's command again afterwards. When goals clash: safe, then right, then fast, then cheap.

**How a task runs.** Each step down costs more, and Compass takes the first one that holds:
1. **Plain HTTP:** a saved lookup reads the page without a browser where the page allows it (`atlas/atlas/compass/progrun.py`, `pageweb.py`).
2. **Saved steps in a real browser**, each one checked, no model (`compass/act_runner.py`, `compass/actions.py`, `compass/store.py`).
3. **A model,** from the step that no longer fits (`compass/act_agent.py`, `compass/engine.py`). Over MCP the user's own agent does this part (`compass/mcp_server.py`).
4. **Browser Use,** only from Python and only when nothing is sent or everything is approved (`compass/browser_use.py`).

**Where things are**
- `compass/`: the product. `atlas/atlas/compass/` and `atlas/atlas/sandbox.py` are its page reading, saved-program sandbox, commit wording and lookup tools; the name is left over from before.
- `tests/`, `atlas/tests/`: the tests. `benchmarks/`: every blind set with its rules and results. `tools/goals.py`: today's numbers.
- `web/`: the Compass website. `python web/build.py` builds it into `web/dist/`; deploying is by hand.

**Archived, not in the tree:** the script_first cascade (`bench/`, `proxy/`), Atlas site maps, script generation and the old planner (the rest of `atlas/`), its Next.js statistics site (`app/`), and Spider (`spider/`, AGPL-3.0). All of it is at the tag `archive/four-stacks-2026-12-29`: `git show archive/four-stacks-2026-12-29:bench/grade.py`. Don't bring a stack back. If an idea from one helps a goal, build it as a step of the ladder above. Never copy Spider code: Compass is MIT.

**Benchmarks**
- Baseline: Browser Use with the same model (`gpt-6.2-sol`, medium effort by default; Alex, 22 December 2026). Limits are in `docs/GOALS.md`.
- Preregister and pin each blind set, run it once, publish it either way, then retire it. Never claim a gain on a set we tuned on.
- `grade()` in `benchmarks/actions_v1/run.py` is frozen. Report wrong answers, exclusions, mean and p90.
- Never work round a bot check.

**Money**
- Every paid run needs Alex's go, each time. No Anthropic API spend.
- One shared ledger: `~/.cu-optimisation/openai-spend-compass-v1.json`. Its cap is the one in `benchmarks/actions_v1/run.py`. Never split, reset or replace it. Leave the older `openai-spend*.json` files alone.
- Never print or commit a key.

**Git and releases**
- Branch from `main` on the GitHub remote (often called `github`; `origin` can be a dead mirror, check `git remote -v`). One task per branch and worktree, draft PRs, push often.
- Without Alex's go: no merging or pushing to `main`, force-push, branch deletion, closing or commenting on PRs, release, PyPI publish or website deploy.

**Tests** (Python 3.11+)
- Setup: `pip install -e '.[dev]'`, then `playwright install chromium`. In a worktree use its own environment, or an editable install can test another checkout's code.
- Before calling a PR ready: `ruff check .` and `pytest -q -n 3` (runs `tests/` and `atlas/tests/`).
