# Compass v1 Progress

Integration branch: `compass/v1` (Draft PR [#291](https://github.com/advcode118/atlas-computer-use/pull/291), branched from `080e9b1e`: `v10-freeze` + `v11-freeze` without #191 + PR #198 + PR #205 + PR #288 `pagedoc`/`typed_in` hardening).

## Milestones

- [x] **M0: Audit verification & branch setup** — Verified clean fast-forward lineage from `main` -> `v10-freeze` -> `v11-freeze` (without #191) -> PR #198 (`080e9b1e`); baseline pilot tests 80/80 green.
- [x] **M1: Pre-register & hash `blind_v1` (baseline)** — 20 sites × 10 tasks = 200 tasks hashed before any Compass v1 code.
- [x] **M2–M3: Unified Compass v1 engine, SQLite store, Browser Use wrapper, MCP server & README** — Pip-installable `compass-browser 1.0.0`, single cold solver + evidence auditor, zero stored answers, PR #205 model-free MCP (stdio + HTTP), PR #288 `pagedoc` & `typed_in` hardening.
- [x] **M4: Offline tests, lint & dev smoke checks** — Offline suite + ruff clean; live non-blind PyPI smoke verified cold, sibling (`0.09s`, `$0`), reworded (`2.90s`), exact (`0.13s`, `$0`), and stock Browser Use fallback.
- [x] **M5a: `blind_v1` baseline diagnostic (retired)** — Stopped early at 182/800 rows (`$1.88` incl. conservative cancelled reserves). Retired after +4 wrong on `s07_nuget` prereleases and 2.33× speedup (<3× bar).
- [x] **M5b: Fresh pre-registered `blind_v2` paired benchmark (×2 replicates)** — 20 unseen public read-only sites (17 real-world + 3 practice catalogs; 9 live-changing; zero overlap with `blind_v1`, `v10–v12`, `pypi.org`, or sealed `heldout4`), hashed in `benchmarks/blind_v2/MANIFEST.sha256`. **All 6 proof bars passed** (summary in `benchmarks/blind_v2/results/paired_20261216_165703.summary.json`):
  - Overall (385 paired non-outage tasks/arm + 15 transparent `man.openbsd.org` outage rows): Compass **385/385 (100%, 0 wrong, 0 unsure)** vs Browser Use **381/385** (4 verbose Markdown rows on `fed_h10`); **3.23×** faster overall (`2.65s` vs `8.55s`), **3.56×** cheaper (`$0.89` vs `$3.14`).
  - Cold first task per site: Compass **39/39** (`12.15s` mean, `18.12s` p90, `$0.52`, incl. 3 fallbacks that succeeded and learned) vs Browser Use **39/39** (`8.51s` mean, `11.49s` p90, `$0.31`).
  - Learned + Sibling: Compass **346/346 (100%, 0 wrong)**, **`1.58s` mean / `3.50s` p90**, **`5.42×` faster** than Browser Use (`8.56s` mean / `12.39s` p90), **`7.64×` cheaper** (`$0.38` vs `$2.83`), **`97.69%` reuse**.
  - Sibling-only phase: Compass **190/190 (100%, 0 wrong)**, **`2.14s` mean / `3.75s` p90**, **`4.14×` faster**, **`99.47%` sibling reuse** (bar: ≥60%).
  - 17 real-world sites only (excluding 3 practice sites): **325/325 (0 wrong)**, **5.39×** learned+sibling speedup (`1.60s` vs `8.63s`), **99.38%** sibling reuse.
- [x] **M6: Independent adversarial review passes (Claude Opus 5.5) & hardening** — Fixed all Round 1 findings (C1–C4, H1–H9, M1–M5), all Round 2 merge-readiness blockers (Blockers 1–9 + polish), and all Round 3 final sign-off blockers:
  - Defaulted int rejection when task mentions competing numbers/ordinals (B5),
  - Clause-scoped booking/reserve/send/sign-up safety patterns blocking real actions without blocking read-only questions (`"Harry Potter book 1"`, `"sign up fee"`, `"NASA send 2 rovers"`),
  - Separated interactive `web.refused` from passive `web.blocked` in `pageweb.py` / `progrun.py` / `engine.py` and added a context-level route guard on the shared warm `BrowserContext` so background page POSTs & scroll feeds succeed while caught `NeedsApproval` and `<form target=_blank>` popup POSTs abort with 0 server POSTs and never reach Browser Use (B6),
  - Bare-number payment & adverb-clause safety checks plus cost-question exemptions (`"How much does it cost to book a room?"`) and ordinals 11–20 / `"last"` checks,
  - Comma-formatted numbers, UTF-8 byte->char AST offsets, class docstrings, bare strings, `\f`/`\u2028`, and double-space scrubbing (B8).
  *(Transparency note: `blind_v2` 385/385 & 5.42× numbers were measured at `68b4e352` prior to the hardening passes.)*

- [x] **M7: Fresh pre-registered `blind_v3` on the released code (×2 replicates)** — 20 new sites, two question types per site, 5 JavaScript-rendered sites. **4 of 6 bars passed; both 3x speed bars failed.** This supersedes `blind_v2`'s 5.42x as the number to quote.
  - Overall (399 graded pairs, 1 left out because the live truth could not be fetched; Compass timed out there): Compass **397/399 (2 wrong)** vs Browser Use **397/399 (2 wrong)**; `9.36s` vs `11.16s` mean, `21.78s` vs `16.35s` p90, `$3.30` vs `$4.37`.
  - Learned + sibling: `8.04s` vs `11.36s` mean (**1.41x**, bar 3x). Sibling only: `6.54s` vs `11.85s` (**1.83x**, bar 3x), **85%** reuse (bar 60%).
  - When a saved route was followed (268 lookups): `2.33s` vs `11.30s` mean (**4.85x**). When one had to be learned (131): `23.8s` vs `10.9s`.
  - Failures: Compass `v3_02_luarocks_learn_2` in both replicates is **ours** (the saved route ignored "non-scm" and replayed `cvs-4`; a qualifier missing from the route's parameters). Browser Use `v3_03_clojars_sib_1` in both replicates gave a prerelease; the wording did not say stable, so it is a close call. `v3_20_anaconda_learn_1` r2 is **external** for grading (truth fetch failed), but Compass also ran out of time.
  - Where the time goes: 20 runs fell back to Browser Use after a failed learn (45 to 93 s each), mostly `jpl`, `eol`, `melpa`, `opam`, `stackage`. That is the next speed fix.

## Log

### 2026-12-16 — `blind_v2` complete + Opus 5.5 adversarial hardening complete
- Finalized `blind_v2` (`800` rows, `all_bars_passed: true`, `$6.108832 / $100.00` total project spend).
- Ran independent adversarial review by Claude Opus 5.5 aimed at forcing a wrong verified answer. Fixed every finding:
  - **C1**: Program hash included in `skill_id` (zero skill collisions/overwrites).
  - **C2**: Normalized `start_url` pinned on skills and checked on template & zero-param replay.
  - **C3**: `run.needs_approval` immediately returns `approval_required` on all paths without calling Browser Use.
  - **C4**: `skill_uses_params` requires every param key to be accessed; salted sibling answer fingerprint rejects identical non-boolean answers; numeric params checked on page.
  - **H1–H3**: Router rejects omitted default string params missing from new task; multi-word template rejects swallowed qualifiers/years; `_answers_roughly_match` requires normalized equality or token-bounded prose wrap (no prefix truncation).
  - **H4–H6**: Token-bounded grounding excluding URLs, word-bag restricted to pure alphabetic names without digits/negation, numeric & 1-char grounding enforced, recursive empty-answer rejection.
  - **H7**: Aliases no longer read live page titles; comments/`PARAM_HINTS` scrubbed of answer values; salted answer hash; shallow entry URLs only; MCP `connector.py` traces no longer persist answers.
  - **H8**: Expanded commit-intent & URL host/path safety checks (including double-encoded paths, Stripe/Shopify checkouts, bids/donations/bookings).
  - **H9**: Wired Starlette inner lifespan for `mcp 2.3.0` HTTP `/mcp` mode (verified HTTP 200 via `TestClient`).
  - **M1–M5**: Isolated prefetch cache from `web.opened` evidence; invalid `unwrap_key` fails cleanly; Browser Use refusal phrases detected; `CompassAgent` passes `commit_approved`, closes DB, and bypasses cleanly on `output_model_schema`/`sensitive_data`.
- All 49 offline tests + ruff clean; post-hardening live check on `pypi.org` verified.
