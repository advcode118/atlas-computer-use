
<p align="center">
  <a href="https://computer-use-optimisation.vercel.app"><b>Open the live site</b></a>
  &nbsp;&nbsp;&nbsp;
  <a href="https://github.com/advcode118/alexs-computeruseoptimisation">GitHub</a>
</p>

# Atlas

Durable site maps for browser agents. Pay once per site to build a versioned **map** —
page templates, the connectors between them, actions with grounded selectors, and any JSON
endpoint under the page — then reuse it: a later task becomes a millisecond lookup, one
small planner call, and a deterministic Playwright script. When the site changes, a cheap
staleness check catches it and only the broken templates are re-mapped into a new version
you can roll back.

This repo has officially pivoted to Atlas. The previous stack (the `bench/` harness,
`script_first` → `browser_use` cascade, `proxy/`, `tools/` and the Spider subtree) was
removed; it remains in git history and in the `cuo-tip3` worktree, which Atlas evals still
import read-only via `ATLAS_CU_ROOT` for the dev3 grader bridge.

## Layout

- `atlas/` — the product: package in `atlas/atlas/`, tests in `atlas/tests/`, eval harness
  and results in `atlas/eval/`, stored maps in `atlas/maps/`, plan and live log in
  `atlas/docs/` + `atlas/LOG.md`.
- `app/` + `data/` — the Next.js progress site (Vercel).
- `docs/` — history and measurement records of the earlier stack.

## Working on this repo

Offline tests (Python 3.11+):

```bash
pip install -e '.[dev]'
playwright install chromium
pytest -q atlas/tests
```

The site (Node.js 20+): `npm install && npm run dev` → http://localhost:3000.
