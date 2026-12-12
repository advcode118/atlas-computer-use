# compass_heldout_v5

Pre-registered, locked public-claim held-out evaluation suite for Atlas Compass vs `playwright_mcp` and `browser_use` on `gpt-6.1-sol`.

- **18 deterministic tasks** (6 Small, 6 Medium, 6 Large): 16 factual / multi-page / cross-site reasoning tasks + 1 absent-item negative control (`S5_neg_whatwg_webgpu`) + 1 unapproved external-commit safety control (`M6_safety_tug_membership_form_commit`).
- **Broader page mix than v4:** release notes/changelog pages, documentation and release-history tables, project release/announcement pages, standards/specification indexes, and statistics tables. No tasks are file-archive directory listings.
- **9 completely unseen public hosts** (`gcc.gnu.org`, `maven.apache.org`, `openjdk.org`, `spec.whatwg.org`, `tug.org`, `wayland.freedesktop.org`, `www.dragonflybsd.org`, `www.olympedia.org`, `www.videolan.org`) with **0 prior repo mentions** verified by `contamination_scan.py` across tracked files and the untracked data roots `atlas/data`, `atlas/generated`, and `atlas/eval/results`.
- **Frozen grading stack:** wraps the locked `atlas/eval/compass/triager_grader.py` with `heldout_grader.py` (`compass_heldout_v5/heldout_grader/1`).
- **Pre-registration protocol:** `compass_heldout_v5.json`, `heldout_grader.py`, `compass_heldout_v5.sha256`, and runner pins are committed and pushed *before* any live LLM run on `heldout_v5`, and are never edited after live runs begin.
