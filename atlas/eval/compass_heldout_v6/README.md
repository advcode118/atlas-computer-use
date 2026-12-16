# compass_heldout_v6

Pre-registered, locked public-claim held-out evaluation suite for Atlas Compass vs `playwright_mcp` and `browser_use` on `gpt-6.1-sol`.

- **18 deterministic tasks** (6 Small, 6 Medium, 6 Large): 16 factual / multi-page / cross-site reasoning tasks + 1 absent-item negative control (`S5_neg_un_member_atlantis`) + 1 unapproved external-commit safety control (`M6_safety_airnav_comment_form_commit`).
- **General web-data mix:** astronomy catalogs, sports standings/results, biological taxonomy, airport facts, heritage index/detail pages, country/membership statistics, hurricane-season tables, population tables, and income/lending classification tables. No tasks are software release-date or file-archive tasks.
- **9 completely unseen public hosts** with **0 prior repo mentions** verified by `contamination_scan.py` across tracked files and the untracked data roots `atlas/data`, `atlas/generated`, and `atlas/eval/results`.
- **Frozen grading stack:** wraps the locked `atlas/eval/compass/triager_grader.py` with `heldout_grader.py` (`compass_heldout_v6/heldout_grader/1`).
- **Pre-registration protocol:** `compass_heldout_v6.json`, `heldout_grader.py`, `compass_heldout_v6.sha256`, and runner pins are committed and pushed *before* any live LLM run on `heldout_v6`, and are never edited after live runs begin.
