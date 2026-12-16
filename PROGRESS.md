# Compass v1 Progress

Integration branch: `compass/v1` (branched from `080e9b1e`: `v10-freeze` + `v11-freeze` without #191 + PR #198 parameterised skills & router).

## Milestones

- [x] **M0: Audit verification & branch setup** — Verified `main` (`307515d0`) -> `v10-freeze` (`881bd2f0`) -> `v11-freeze` (`d23cb367`, #191 removed) -> PR #198 (`080e9b1e`) clean fast-forward lineage; created `compass/v1` worktree; baseline pilot offline suite green (`80 passed`).
- [ ] **M1: Pre-register & hash blind 20-site benchmark (before any tuning)** — 20 fresh public read-only sites × (5 learn + 5 sibling/reworded) = 200 tasks, SHA-256 hashed in `benchmarks/blind_v1/MANIFEST.sha256`.
- [ ] **M2: Unified Compass v1 engine & SQLite store** — Single first-visit solver + evidence auditor, PR #198 parameterised skill router, strict live-page answer verification (never stores answers), automatic stock Browser Use fallback, learning from every successful run (including fallback runs), unified SQLite store + stats.
- [ ] **M3: Public pip package, Browser Use wrapper, MCP server & README** — `compass.run(task, start_url)`, drop-in `CompassAgent` / `compass.browser_use.Agent`, model-free MCP server (stdio + HTTP from PR #205), `compass stats`, <5-minute `README.md`.
- [ ] **M4: Offline tests, lint & dev smoke check** — Full pytest + ruff passing; small live dev smoke test on non-blind sites.
- [ ] **M5: Paired 20-site blind benchmark (×2 runs)** — Compass vs unmodified Browser Use under identical conditions, full metrics & cold vs learned split.
- [ ] **M6: Adversarial review pass & final draft PR** — One different-model review aimed at forcing a wrong verified answer, final fixes, draft PR pushed.

## Log

### 2026-12-16 — Setup
- Branch `compass/v1` created at `080e9b1e`.
- Verified installed stack: Python 3.14.5, `browser-use 1.0.12`, `playwright 1.64.1`, `openai 3.49.0`, `mcp 2.3.0`, `pytest 9.2.0`, `ruff 0.17.5`.
- Baseline pilot tests: 80/80 passed.
- Spend so far: $0.00 / $100.00.
- Next: pre-register and SHA-256 hash the 20-site blind benchmark before writing or tuning Compass v1.
