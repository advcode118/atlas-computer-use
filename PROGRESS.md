# Compass v1 Progress

Integration branch: `compass/v1` (Draft PR [#291](https://github.com/advcode118/atlas-computer-use/pull/291), branched from `080e9b1e`: `v10-freeze` + `v11-freeze` without #191 + PR #198 + PR #205 + PR #288 `pagedoc`/`typed_in` hardening).

## Milestones

- [x] **M0: Audit verification & branch setup** — Verified clean fast-forward lineage from `main` -> `v10-freeze` -> `v11-freeze` (without #191) -> PR #198 (`080e9b1e`); baseline pilot tests 80/80 green.
- [x] **M1: Pre-register & hash `blind_v1` (baseline)** — 20 sites × 10 tasks = 200 tasks hashed before any Compass v1 code.
- [x] **M2–M3: Unified Compass v1 engine, SQLite store, Browser Use wrapper, MCP server & README** — Pip-installable `compass-browser 1.0.0`, single cold solver + evidence auditor, zero stored answers, PR #205 model-free MCP (stdio + HTTP), PR #288 `pagedoc` & `typed_in` hardening.
- [x] **M4: Offline tests, lint & dev smoke checks** — 44 passed / 1 skipped offline + ruff clean; live non-blind PyPI smoke #2: cold `12.25s`, sibling **`0.09s` ($0)**, reworded `3.41s`, next reworded sibling **`0.14s` ($0)**.
- [x] **M5a: `blind_v1` baseline diagnostic (retired)** — Stopped early at 182/800 rows (`$1.88` incl. conservative cancelled reserves). 10/11 sites scored 100% (0 wrong, 98.6% reuse), but `s07_nuget` had +4 wrong (prereleases returned for "latest version") and learned+sibling speedup was `2.33×` (<3× bar due to 2.8s router call on every sibling). Permanently retired `blind_v1` as dev/baseline evidence.
- [ ] **M5b: Fresh pre-registered `blind_v2` paired benchmark (×2 replicates)** — 20 completely unseen real-world public sites (zero overlap with `blind_v1`, `v10–v12`, `pypi.org`, or sealed `heldout4`), SHA-256 hashed before running.
- [ ] **M6: Independent adversarial review pass & final shipping report** — One different-model review aimed at forcing a wrong verified answer, final fixes, final PR update & report.

## Log

### 2026-12-16 — `blind_v1` diagnostic -> general upgrades -> `blind_v2`
- `blind_v1` interim baseline (retired): Compass `77/82` (5 wrong, all `s07_nuget` prereleases) vs Browser Use `81/82` (1 wrong, also `s07_nuget` prerelease); learned+sibling reuse `98.61%` (sibling-only `100%`), speedup `2.33×` (`3.75s` vs `8.73s`).
- Root causes fixed generally (zero site-specific hacks):
  1. Added zero-LLM deterministic parameterised task-template fast-path (`compass/store.py`, `compass/engine.py`) with automatic reworded-phrasing learning, keeping full live execution and strict verification.
  2. Fixed `_unwrap_single_answer` regex (`Newtonsoft.Json` previously triggered `\bjson\b`).
  3. Added general primary/default stable-version guidance and Turn-1 `solve()` guidance to `SOLVER_SYSTEM` and `AUDIT_SYSTEM`.
- Verified on non-blind `pypi.org`: sibling dropped from `3.50s` -> **`0.09s` ($0)**; cold dropped `25.35s` -> **`12.25s`**.
- Next: freeze `benchmarks/blind_v2/MANIFEST.sha256` and run full 20-site × 10-task × 2-replicate paired `blind_v2` untouched.
