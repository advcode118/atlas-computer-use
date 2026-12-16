# Compass v1 Progress

Integration branch: `compass/v1` (branched from `080e9b1e`: `v10-freeze` + `v11-freeze` without #191 + PR #198 parameterised skills & router).

## Milestones

- [x] **M0: Audit verification & branch setup** — Verified `main` (`307515d0`) -> `v10-freeze` (`881bd2f0`) -> `v11-freeze` (`d23cb367`, #191 removed) -> PR #198 (`080e9b1e`) clean fast-forward lineage; created `compass/v1` worktree; baseline pilot offline suite green (`80 passed`).
- [x] **M1: Pre-register & hash blind 20-site benchmark (before any tuning)** — 20 fresh public read-only sites (10 live-changing + 10 docs/registries, zero overlap with v10–v12, `heldout4` untouched) × (5 learn + 5 sibling/reworded) = 200 tasks verified live and SHA-256 hashed in `benchmarks/blind_v1/MANIFEST.sha256` (`tasks.json` `52899b11...`, `oracle.py` `d838a28d...`).
- [x] **M2: Unified Compass v1 engine & SQLite store** — Single first-visit solver + lightweight cold evidence auditor, PR #198 parameterised skill router with `select_keys`/`unwrap_key`, strict live-page answer verification (never stores answers; one-way fingerprint + target-entity checks), automatic stock Browser Use fallback, learning from every successful run (including fallback runs), unified SQLite store + stats.
- [x] **M3: Public pip package, Browser Use wrapper, MCP server & README** — Editable pip package (`compass-browser 1.0.0`), `compass.run(task, start_url)`, drop-in `CompassAgent` / `compass.browser_use.Agent`, model-free MCP server (`compass-mcp`, stdio + HTTP from PR #205), `compass stats`, <5-minute `README.md`.
- [ ] **M4: Offline tests, lint & dev smoke check** — Offline tests (`32 passed` across `tests/test_compass_v1.py` + `atlas/tests/test_compass_connector.py` + `80 passed` pilot baseline) and `ruff check` all green. **Blocked on live dev smoke test:** local `~/.cu-optimisation/openai.key` returned HTTP 401 `expired_secret_key`; requesting fresh OpenAI API key via `request_secret`.
- [ ] **M5: Paired 20-site blind benchmark (×2 runs)** — Runner (`benchmarks/blind_v1/run_paired.py`) ready and manifest-verified; waiting on fresh OpenAI API key.
- [ ] **M6: Adversarial review pass & final draft PR** — One different-model review aimed at forcing a wrong verified answer, final fixes, final report.

## Log

### 2026-12-16 — M0–M3 complete, M4 offline green, live key blocker flagged
- Pre-registered and SHA-256 hashed `benchmarks/blind_v1/tasks.json` (200 tasks, 20 fresh sites, 200/200 live oracle checks passing) BEFORE writing Compass v1 code.
- Ported PR #205 connector (`memory_store.py`, `connector.py`, `connector_server.py`, 22/22 tests green).
- Built `compass/` top-level package (`__init__.py`, `engine.py`, `store.py`, `verify.py`, `browser_use.py`, `mcp_server.py`, `cli.py`, `spend.py`), `pyproject.toml`, `README.md`, `tests/test_compass_v1.py`, and `benchmarks/blind_v1/run_paired.py`.
- Installed cleanly via `pip install --no-deps --no-build-isolation -e .`.
- Offline tests: 10/10 Compass v1 + 22/22 connector + 80/80 pilot baseline green; `ruff check` 0 errors.
- Live dev smoke test hit HTTP 401 `expired_secret_key` on `~/.cu-optimisation/openai.key` ($0.00 spent). Requesting fresh OpenAI API key via `request_secret` before executing live dev smoke + full 20-site blind paired benchmark.
