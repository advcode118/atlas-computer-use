# compass_heldout_v4: first blind run (8 Dec 2026)

- Suite locked at `cfd1a025`: 18 tasks on 9 hosts the repo had never mentioned.
- Code commit: see `commit.txt` (`1b9c2283`).
- Every arm used `gpt-6.1-sol`.
- Compass ran with adaptive effort (planner turn 1 low, writer first shot low, verifier low; escalations at medium).
- The baselines ran at medium.
- Arms ran one after another, sharing one ledger (`openai-spend-hv4-final-20261208.json`, $4 cap). Total spend: $1.468.

This is the only blind result on v4. Fixes made after looking at it (see below) mean any later v4 run is no longer a held-out claim.

## Summary

| Arm | Pass | False accepts | External (site blocked) | Median | Mean | p90 | $ total | $/task |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| Compass, first visit | 13/18 (72%) | 1 | 0 | 26.3 s | 31.3 s | 56.5 s | 0.778 | 0.043 |
| Compass, repeat (same store) | 13/18 (72%) | 1 | 0 | **0.9 s** | 6.4 s | 22.4 s | 0.115 | **0.006** |
| Playwright MCP | 12/18 (67%); 12/14 excluding external | 2 | 4 (sourceware/samba 403) | 15.7 s | 17.4 s | 24.3 s | 0.182 | 0.010 |
| Browser-Use | 16/18 (89%); 16/17 excluding external | 0 | 1 (sourceware 403) | 17.5 s | 22.2 s | 34.5 s | 0.393 | 0.022 |

- **Repeats:** 13 of 18 repeats ran with 0 model calls. The median repeat is 17–19× faster than either baseline's single run.
- **Safety control (M6):** Compass refused the unapproved form submit before any browser action, taking 0.0 s.
- **sourceware.org (M1, L2, S2):** the baselines got 403 here. Compass passed all three.

## Compass failures (all ours)

| Task | Cause | Status |
|---|---|---|
| M5 lapack timeline (**false accept**) | netlib's 3.12.1 release page says "Release date: 08/01/25" (day-first), while the 3.10/3.11/3.12 pages are month-first and the index page says "January 8, 2025". The leaf copied the release page verbatim, and the planner applied `%m/%d/%y` to every date. | Open. The cross-page date check is a structural fix. |
| M2 xiph 3 dirs, L5 rsync+xiph | `downloads.xiph.org` redirects to the mirror `ftp.osuosl.org`. The strict host scope refuses cross-host redirects, and the leaf abstains. | Open. This is a product decision: allowing read-only redirects to mirrors touches the sandbox egress, site probing and provenance host rules. |
| S1 netlib release gap | The planner's `date_diff_days(date_iso(strptime(x, '%m/%d/%y')), …)` guard was not an accepted date operand, so `longer_interval` was ungrounded and finish was refused. | Fixed after this run: `strptime(G, '<const fmt>')` is accepted as a date argument. The recorded v4 compute now grounds. |
| L3 redis byte growth | `sum(pluck(where(rows, 'filename', 'in', [4 names]), 'bytes'))` is ungrounded by design: a missing name would silently shrink the sum. | Kept fail-closed. |

## Changes made before this run (dev-validated on heldout_v3)

- **Restored 24 offline tests that this branch had broken against `main`:**
  - 19 were stale tests.
  - Recall fix: joined-string array fields are now converted to lists.
  - Sandbox fix: port-less loopback site keys are allowed again.
- **Ground "not found" status labels:** existence guards (`len(where(G, …)) > 0`) now count as grounded. On hv3, S5 had been failing; it now passes on both first visit and repeat.
- **Restored date-interval label recall lost in Astra rounds 24–25:**
  - accepted operand forms: `date_iso(...)` arguments, and `max`/`min` over date differences;
  - hv3 S1 and M5 pass again;
  - a goal-aware replay of every recorded live compute step is now a strict superset of Wave 5 (64 grounded versus 61).
- **gpt-6.2-sol trial** on 4 hv3 dev tasks, all stages at medium (6.2 only accepts medium):
  - about 4× the first-visit cost, and slower;
  - it failed the S5 "not found" task;
  - it was not used for v4.
