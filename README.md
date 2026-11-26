<p align="center">
  <a href="https://computer-use-optimisation.vercel.app"><b>Open the live site</b></a>
  &nbsp;&nbsp;&nbsp;
  <a href="https://github.com/advcode118/atlas-computer-use">GitHub</a>
</p>

# Atlas

Atlas learns reusable, verified browser scripts for websites. On first contact it builds a versioned **site map**:
page templates, links between them, stable selectors, forms and JSON endpoints. A model then writes a Playwright
script grounded in that map — but no answer is accepted merely because the model wrote it. The script passes a
static guard, runs in a browser, passes code grounding checks, and is checked by a separate verifier call against
the final page. Once verified, Atlas reuses it:

- an **exact repeat** normally replays with zero model calls;
- a **same-shape task** reuses the parameterised script with new slot values, then re-verifies the new result;
- suitable read-only exact repeats can be compiled to **HTTP replay** (one GET and an HTML parse) with browser
  canaries;
- browser scripts run in a warm worker instead of paying Chromium start-up every time;
- DOM/network drift is checked, small script breakage can be patch-healed, and broken page templates can be
  re-mapped into a new rollbackable version.

What's next: see [plan/LAUNCH.md](plan/LAUNCH.md).

The original deterministic planner/DSL path is still present as the legacy `gen` arm, but it is no longer the
product: the 19 Nov review showed that deterministic generation covered only about a quarter of realistic dev3
tasks. The current path is model-written, map-grounded, verified and reused.

This repository pivoted to Atlas on 22 Nov 2026. The earlier `bench/` / `proxy/` / `script_first` cascade stack was
removed; it remains in git history and in the read-only `cuo-tip3` worktree used by the dev3 grader bridge.
`docs/` and `NOTES.md` are historical records of that stack.

## Layout

- `atlas/atlas/` — the Python package: automapping, script generation and verification, reuse storage, warm
  browser execution, HTTP replay, drift and staleness healing, CLI.
- `atlas/tests/` — offline pytest suite.
- `atlas/eval/` — evaluation harnesses, task sets and result artifacts; `atlas/eval/results/` is the raw evidence
  behind the scoreboard.
- `atlas/docs/PLAN.md` — current architecture and operating constraints.
- `atlas/docs/RESULTS.md` — canonical Atlas scoreboard and claim caveats.
- `atlas/LOG.md` — append-only development log.
- `atlas/maps/`, `atlas/generated/`, `atlas/data/` — exported maps, generated scripts and local runtime data
  (some runtime state is gitignored).
- `app/` + root `data/` — the Next.js progress dashboard deployed to Vercel.
- `docs/`, `NOTES.md` — historical pre-Atlas provenance, kept for audit rather than current guidance.

## Quickstart

Requires Python 3.11+ and Node.js 20+.

```bash
pip install -e '.[dev]'
playwright install chromium

# Zero-model mapping of a public demo site (crawls politely; no model spend)
python -m atlas map books.toscrape.com --no-model --recrawl
python -m atlas show books.toscrape.com
python -m atlas lookup books.toscrape.com "price of a book"

# Main path: model-written, verified script. This is a paid OpenAI run.
python -m atlas solve books.toscrape.com "In Mystery, what does 'Sharp Objects' cost?"

# Staleness, versions and rollback. --simulate rewrites matching HTML tokens for a selector-level demo.
# --heal can make paid re-mapping calls.
python -m atlas stale books.toscrape.com --simulate "product_pod=product-card" --heal
python -m atlas versions books.toscrape.com
python -m atlas rollback books.toscrape.com 1
python -m atlas spend
```

After installation the same CLI is also exposed as `atlas` (for example, `atlas solve ...`). `python -m atlas gen`
is the legacy deterministic-DSL command, not the recommended solving path. `map --no-model` is for anonymous maps;
combining it with a signed-in `--state` is rejected as unsupported.

Offline checks:

```bash
ruff check .
pytest -q atlas/tests
python data/build_rows.py --check
```

Dashboard:

```bash
npm install
npm run dev          # http://localhost:3000
npx tsc --noEmit
npm run build
```

## Current status and limitations

- **Prototype, not a production service.** Storage is local SQLite by default (optional Postgres), and there is no
  multi-tenant control plane, production auth, queueing, or hardened deployment story.
- **The AST guard is policy lint, not an operating-system sandbox.** It rejects many unsafe patterns before
  execution, but generated scripts are still Python running with local Playwright privileges. Do not run untrusted
  tasks or scripts assuming strong isolation.
- **No uncontaminated external Sol benchmark exists yet.** dev3, books and Wikipedia were used during development;
  new15 was an Opus breadth check, not a default-model accuracy claim. Treat the numbers in
  `atlas/docs/RESULTS.md` as prototype evidence with their caveats.
- **Bot walls and robots rules are respected, not bypassed.** If a site challenges headless Chromium, is down, or
  disallows a needed path, Atlas records that condition and abstains or degrades coverage.
- **HTTP replay is narrow by design.** It is compiled only for suitable read-only exact repeats and is checked by
  browser canaries; forms, writes and signed-in runs stay in the browser.
- **Signed-in maps need care.** Login-state support exists, but signed-in maps can contain personal samples and are
  exported privately. Sharing them across users is not solved.
- **Licensing is unfinished.** The vendored AGPL Spider subtree was removed, but Atlas itself still needs an
  explicit repository `LICENSE` decision before shipping.
