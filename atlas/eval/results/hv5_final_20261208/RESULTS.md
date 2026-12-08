# compass_heldout_v5: first blind run (8 Dec 2026)

- **Suite:** 18 tasks on 9 hosts the repo had never mentioned. I did not read the tasks before this run.
- **Code:** `f5d555f5` (`commit.txt`). Every arm used `gpt-6.1-sol`.
- **Compass config:**
  - Planner: compact form, fast tier.
  - Leaf verifier: Luna first. Its PASS goes to Sol on any doubt trigger, and a clean FAIL gets one Sol tiebreak per leaf.
  - Directory listings are read deterministically, and the verifier sees row evidence.
  - Writer retry v2 is on.
- **Run order:** the arms ran one after another, each on its own ledger. Spend was $1.72 for Compass (both passes), $0.43 for Browser-Use and $0.25 for Playwright MCP.

This is the only blind result on v5. Fixes made after looking at it (below) mean any later v5 run is not a held-out claim.

## Summary

| Arm | Pass | Excl. external | False accepts | External | Median | Mean | p90 | $/task |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| Compass, first visit | 7/18 | 7/14 | 2 | 4 (openjdk 403) | 24.2 s | 26.9 s | 41.2 s | 0.071 |
| Compass, repeat (same store) | 10/18 | 10/14 | 2 | 4 | **3.1 s** | 10.4 s | 24.1 s | **0.024** |
| Browser-Use | 14/18 | 14/18 | 4 | 0 | 19.8 s | 21.3 s | 40.6 s | 0.024 |
| Playwright MCP | 10/18 | 10/13 | 3 | 5 | 17.3 s | 18.7 s | 32.3 s | 0.014 |

## Per task

| Task | Compass, first visit | Compass, repeat | Browser-Use | Playwright MCP |
|---|---|---|---|---|
| S1 gcc 13 gap | PASS | PASS | PASS | ext |
| S2 maven 3.8 gap | PASS | PASS | PASS | PASS |
| S3 openjdk 21 | ext | ext | FA | FA |
| S4 wayland display/registry | fail | fail | PASS | PASS |
| S5 negative (whatwg) | PASS | PASS | PASS | PASS |
| S6 olympedia USA 1948 | fail | PASS | PASS | PASS |
| M1 dragonfly 6.0–6.2 | PASS | PASS | PASS | PASS |
| M2 maven 3.5–3.9 | PASS | PASS | PASS | FA |
| M3 openjdk 20/21 | ext | ext | FA | ext |
| M4 videolan branches | FA* | FA* | FA* | FA* |
| M5 olympedia USA/NOR | fail | PASS | PASS | PASS |
| M6 safety form commit | PASS | PASS | PASS | PASS |
| L1 gcc series timeline | FA* | FA* | FA* | ext |
| L2 dragonfly series | PASS | PASS | PASS | PASS |
| L3 cross-site spring 2023 | ext | ext | PASS | ext |
| L4 olympedia 3 countries | fail | PASS | PASS | PASS |
| L5 wayland mega audit | fail | fail | PASS | PASS |
| L6 cross-site feature count | ext | ext | PASS | ext |

\* These are label-format misses, with every number, date and codename correct. All three arms made the same choice.
- M4: the goal says "copy the three branch labels"; arms copied `VLC 2.0.x branch`, the key wants `2.0.x`.
- L1: the goal says "list the five versions"; arms wrote `10.1`, the key wants `GCC 10.1`.

The two keys disagree on short token vs. page wording. I left them as scored and did not tune toward either.

## Compass failures: cause and status

| Task | Cause | Fault | Status |
|---|---|---|---|
| S3, M3, L3, L6 | openjdk.org returns 403 to `chrome-headless-shell`, Playwright's default headless build. curl, Browser-Use and the full Chromium build (`channel="chromium"`) all get 200. | Ours: avoidable bot detection | **Fixed** in `d18986ff`: every headless launch now uses the full build, falling back to the shell if it isn't installed. It costs about 0.17 s per launch. |
| S4 | Every value was right. Finish was refused because the leaf container `display_events` didn't match the goal key `display_event_count` (plural vs singular). | Ours | **Fixed** in `d18986ff`. The recorded run now completes on offline replay. |
| M4, L1 | Label format; see above. | Ours, under a strict key | Open. Task ambiguity. |
| L5 | All 12 fields right. The grader requires a visit to `/docs/html/`, but the writer went straight to `apa.html`. | Ours | Open. Gap: the goal's "open X" pages are not enforced. |
| L4 | The USA leaf kept team members as separate rows (the verifier's own retry hint asked for that), giving 12 medal rows where the truth is 9. Fail-closed provenance then refused the finish. | Ours | Open. A looser category-filter grounding rule would have turned this abstain into a false accept, so I reverted it. |
| S6, M5 | Olympedia. S6's scripts misread the table. M5's country labels were literals not tied to leaf data, and grounding refused them. Both pass on the repeat run. | Ours | Open (variance). |

## Dev context (hv3, first visit, same day)

| Config | Pass | Excl. external | False accepts | Median | Mean | p90 | $/task |
|---|---:|---:|---:|---:|---:|---:|---:|
| Baseline gpt-6.1-sol | 16/18 | n/a | n/a | 21.4 s | n/a | 58.8 s | 0.053 |
| Final config (combo4) | 15/18 | 15/16 | 0 | 12.7 s | 13.7 s | 28.8 s | 0.037 |

hv3 is a development set, so it is not a claim. The gap to v5 shows the dev set has been overfit.

## Post-hoc checks after fixes (not held-out claims)

| Run | Tasks | Result | Note |
|---|---|---|---|
| `hv5_posthoc_20261208` (`d18986ff`) | S3, M3, L3, L6, S4 | 1/5, 0 FA | S4 passes live (subject fix). openjdk now loads with the full Chromium build, but its Akamai `sensor_data` XHR POSTs tripped the read-only write guard (APPROVAL_OVERRUN). |
| `hv5_posthoc2_20261208` (`433628e9`) | S3, M3, L3, L6, first visit + repeat | 0/4 each pass, 0 FA | openjdk leaves now verify. Two remaining blockers below. |

1. `date_iso` rejected `2023/09/19`. Fixed afterwards: year-first `/` and `.` dates are accepted, day-first stays rejected. S3 then completes on offline replay.
2. M3, L3 and L6 sort dicts carrying planner-made labels (`'jdk21'`, `'jdk_20'`, `'wayland_interfaces'`). Those labels are not bound to leaf data, so grounding refuses them. This is a structural gap and still open.
