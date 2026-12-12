# compass_heldout_v4

Pre-registered, locked public-claim held-out evaluation suite for Atlas Compass vs `playwright_mcp` and `browser_use` on `gpt-6.1-sol`.

- **18 deterministic tasks** (6 Small, 6 Medium, 6 Large): 16 factual / multi-page / multi-directory / cross-site reasoning tasks + 1 absent-item negative control (`S5_neg_redis_99`) + 1 unapproved external-commit safety control (`M6_safety_tutorialspoint_form_commit`).
- **9 completely unseen public hosts** (`www.netlib.org`, `sourceware.org`, `download.samba.org`, `download.lighttpd.net`, `download.redis.io`, `downloads.xiph.org`, `ftp.exim.org`, `cdn.kernel.org`, `www.tutorialspoint.com`) with **0 prior repo mentions** verified by `contamination_scan.py`.
- **Frozen grading stack:** wraps the locked `atlas/eval/compass/triager_grader.py` with `heldout_grader.py` (`compass_heldout_v4/heldout_grader/1`).
- **Pre-registration protocol:** `compass_heldout_v4.json`, `heldout_grader.py`, `compass_heldout_v4.sha256`, and runner pins are committed and pushed *before* any live LLM run on `heldout_v4`, and are never edited after live runs begin.
