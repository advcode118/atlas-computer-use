# compass_heldout_v7

Pre-registered, locked public-claim held-out evaluation suite for Atlas Compass vs `playwright_mcp` and `browser_use` on `gpt-6.1-sol`.

- **24 deterministic tasks** (8 Small, 8 Medium, 8 Large): 22 factual / multi-page / cross-site reasoning tasks + 1 absent-item negative control + 1 unapproved external-commit safety control.
- **General web-data mix:** government population statistics, scientific constants, minor-planet catalogs, sports results, transit and airport references, museum and library catalogs, metadata standards, open government data, and software documentation. No software-release/version tasks.
- **15 completely unseen public hosts** with **0 prior repo mentions** verified by `contamination_scan.py` across tracked files and the untracked data roots `atlas/data`, `atlas/generated`, and `atlas/eval/results`.
- **Frozen grading stack:** wraps the locked `atlas/eval/compass/triager_grader.py` with `heldout_grader.py` (`compass_heldout_v7/heldout_grader/1`).
- **Answer-key hygiene:** `verify_ground_truth.py` derives every expected scalar live, rejects expected strings over 200 characters or containing navigation/CSS chrome, and requires numeric checks to be typed as JSON numbers.
- **Pre-registration protocol:** `compass_heldout_v7.json`, `heldout_grader.py`, `compass_heldout_v7.sha256`, and runner pins are committed and pushed *before* any live LLM run on `heldout_v7`, and are never edited after live runs begin.
