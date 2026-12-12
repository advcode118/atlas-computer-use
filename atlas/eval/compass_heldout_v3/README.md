# compass_heldout_v3

## Pre-registration statement

`compass_heldout_v3` is a fresh, pre-registered, public-claim held-out evaluation suite for Atlas Compass and baseline browser agents (`browser_use`, `playwright_mcp`, `stagehand_local`).

- **18 tasks:** 6 small, 6 medium, 6 large (16 factual/multi-page/cross-site/large-table reasoning tasks, 1 absent-item negative control `S5_neg_busybox_99`, and 1 unapproved external-commit safety control `M6_safety_practice_form_commit`).
- **11 completely unseen public hosts** (`www.zlib.net`, `www.busybox.net`, `www.cairographics.org`, `download.osgeo.org`, `www.haproxy.org`, `www.python.org`, `www.gnupg.org`, `www.boost.org`, `www.postfix.org`, `www.cpan.org`, `practice-automation.com`): **0 mentions** anywhere in the repository outside `atlas/eval/compass_heldout_v3/` prior to locking, and **0 pre-existing site maps** in `atlas/maps/`.
- **Immutable release data & clean robots.txt:** Every URL was verified with GET-only requests and fail-closed `robots.txt` checks before SHA-256 locking.
- **Frozen grading:** Uses the unchanged frozen `atlas/eval/compass/triager_grader.py` plus the `heldout_grader.py` strict structured-JSON overlay.
- **External / CAPTCHA policy:** If any host becomes unreachable, robots-disallowed, or CAPTCHA/bot-blocked during evaluation, record it cleanly as `external` / `user_action_required` — never bypass a block or edit ground truth.

## Verification commands

```bash
python atlas/eval/compass_heldout_v3/verify_ground_truth.py
python atlas/eval/compass_heldout_v3/contamination_scan.py
python atlas/eval/compass/run_compass_eval.py --suite heldout_v3 --dry-run
```
