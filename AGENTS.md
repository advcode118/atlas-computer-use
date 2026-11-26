<!-- BEGIN:nextjs-agent-rules -->

## This is NOT the Next.js you know

This version has breaking changes — APIs, conventions, and file structure may all differ from your training data. Read the relevant guide in `node_modules/next/dist/docs/` (resolved from this file's directory; in monorepos the `next` package may not be visible from the repo root) before writing any code. Heed deprecation notices.

This block is written and re-added by `next dev` — verify at `node_modules/next/dist/server/lib/generate-agent-files.js`. Removing it from a diff only re-creates the uncommitted change; committing it with your work keeps the tree clean.

<!-- END:nextjs-agent-rules -->

## Atlas project: read first

**22 Nov 2026 — Atlas pivot.** Atlas (`atlas/`) is the product. The pre-Atlas stack — `bench/`, the root `tests/`, `proxy/`, `tools/`, `site/` and the vendored `spider/` subtree — was removed on 22 Nov 2026. It survives only in git history and in the sibling `cuo-tip3` worktree, which Atlas dev3 evals import read-only through `ATLAS_CU_ROOT`. Do not recreate or depend on that stack except through that read-only eval bridge.

Canonical documents, in order:

1. `atlas/docs/PLAN.md` — current architecture and operating constraints.
2. `atlas/docs/RESULTS.md` — current Atlas scoreboard and claim caveats.
3. `atlas/LOG.md` — append-only development log and decision chronology.

`docs/` and `NOTES.md` are historical pre-Atlas records. They are useful provenance, not current product documentation.

### Current architecture

Atlas is a reuse system for browser tasks. Module names in this subsection live in `atlas/atlas/`:

1. **First-contact automap** — `automap.py` notices a task on an unmapped site, probes it, crawls it with `crawl.py` (robots-aware DOM/network capture and read-only GET-form probes), clusters pages with `cluster.py`, labels usable page kinds by code with `nollm_map.py` (or model labels through `mapper.py` / `agents.py` for an explicit model-backed map), verifies selectors on held-out pages with `verify.py`, and stores a versioned map.
2. **Model-written verified scripts** — `scriptgen.py` is the main solving path. A model writes one Playwright `run(page, params)` script grounded in the map. A static AST guard rejects unsafe or off-site code before execution; execution checks grounding in code; a separate verifier call must quote the answer from the final page; failed writes are repaired with observations, up to three writes. Unverified answers are withheld.
3. **Exact and shape reuse** — `store.py` indexes verified scripts by exact task and by parameterised task shape. Exact repeats normally run with zero model calls. Shape reuse fills slots by pattern, intent lookup, or a small match call, then still passes the code checks and verifier when a new value is involved. Re-maps invalidate map-versioned scripts; live-verified moved-host entries are explicitly versionless.
4. **Fast execution** — `worker.py` keeps a warm Chromium worker (fresh browser context per script), while `compiled.py` can compile suitable read-only exact repeats into HTTP replay: one GET plus an HTML parse, with the same reuse checks and a browser canary. Action-heavy or signed-in scripts stay on the browser path.
5. **Drift detection and healing** — `drift.py` stores entry-page fingerprints, supports intent lookup/retargeting, and permits one checked patch repair for a refused replay. `stale.py` checks selectors, DOM fingerprints and JSON endpoint shapes per template (`fresh | drift | broken`) and can re-map only broken templates into a new candidate version. `store.py` keeps immutable versions and rollback.

The older deterministic planner/DSL path (`runtime.py`, `codegen.py`, CLI `gen`) is retained only as a legacy/reference arm. It is not the current product pitch.

### Models, spend, and live runs

- Default model: **`gpt-6.1-sol` at medium effort** for mapping, writing, matching, verification and repair unless a run explicitly says otherwise. `gpt-6-luna` is for explicit cheap-baseline comparisons, not the default.
- OpenAI calls go through `atlas/atlas/llm.py`. The default key file is `~/.cu-optimisation/openai.key`; the hard-capped ledger is `~/.cu-optimisation/openai-spend-atlas.json` (`ATLAS_LEDGER`, default cap `$15`, `ATLAS_CAP_USD`). The ledger checks worst-case cost before a call and writes actual spend after it.
- Claude models run through the local Claude CLI as `claude-opus` or `claude-sonnet` only. Their separate ledger is `~/.cu-optimisation/claude-spend-atlas.json` (`ATLAS_CLAUDE_LEDGER`, default cap `$8`, `ATLAS_CLAUDE_CAP_USD`). Claude spend never counts as OpenAI spend or vice versa.
- **No paid run, live benchmark, or model probe without the user's explicit go for that run.** Offline tests are always fine. Never reset, reprice, or edit a ledger to make room.
- Inspect spend with `python -m atlas spend` (or the installed `atlas spend` entry point).

### Claim discipline

- dev3, books.toscrape.com and Wikipedia are development/tuning sets. new15 was a one-run Opus breadth check on sites chosen for breadth; it is not a headline accuracy result for the default model.
- Any headline accuracy claim requires a fresh, uncontaminated, pre-registered external set run on the default model and current code.
- Report median, mean and p90 wall time. Report false accepts, external rows, coverage and model-call counts beside pass rates. A wrong answer is worse than an abstention.
- Bot challenges, robots.txt disallow rules, downtime and sign-in walls are respected and recorded as external/blocked; they are not bypassed.

### Git and PR safety

- Never merge into or push to `main`; never force-push; never delete branches; never close or comment on PRs without the user's explicit go.
- One task per branch and worktree. Branch from the current default branch unless the user or orchestrator gives a more specific base. Open draft PRs on GitHub and push the working branch often when a remote exists.

### Offline verification

Python 3.11+ and Node.js 20+ are expected. Run these after changes, choosing the subset relevant to the change:

```bash
pip install -e '.[dev]'
playwright install chromium
ruff check .
pytest -q atlas/tests
python data/build_rows.py --check
npx tsc --noEmit
npm run build
```

`playwright install chromium` and `pip install -e '.[dev]'` are setup commands; they do not need to be rerun every time. Do not claim a check passes without running it.

## Design System
Read DESIGN.md before visual or UI work: it defines the fonts, colors, spacing, and
aesthetic direction. Ask the user before departing from it. When reviewing or QA-ing
UI, flag code that doesn't match DESIGN.md.
