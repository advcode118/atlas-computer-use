# Reuse set 4: failed

Registered in `PREREG_reuse4.md`; run once on 30 Dec 2026 in the order old, new, new, old. Old is `main` at `4a9fea04`, new is the code of `1c8ef3b7` (run at the tag `reuse4-run`, same `compass/`). 60 tasks on 12 unseen sites, no site left out. Cost $1.19. Sets 1 and 3 for the same goal failed and set 2 was not counted as a pass (branch `compass/reuse-more`).

| Both runs | Old | New |
|---|---|---|
| Right / wrong of 120 | 120 / 0 | **118 / 2** |
| Wrong answers Compass itself gave | 5 | 5 |
| Repeats answered by a saved route in the first call, of 96 | 16 | 31 |
| Repeats done in one tool call, of 96 | 77 (80%) | 80 (83%) |
| Average time of a repeat | 5.97 s | 5.93 s |
| Average cost of a repeat | $0.00428 | **$0.00479** |

On the six sites where every first visit took steps (all forms), of 48 repeats:

| | Old | New |
|---|---|---|
| Done in one call | 31 (65%) | 32 (67%) |
| Answered by a saved route | 16 | 31 |
| Time | 6.71 s | 6.97 s |
| Cost | $0.00498 | $0.00602 |

1. As many right, no more wrong: **no**. Twice "177" for 176.67.
2. None of Compass's own answers in new is wrong: **no**. 38 for 37.78 (twice), 177 for 176.67 (twice), and 238 for a question about half of it.
3. More repeats answered by a saved route: **yes**, 31 against 16.
4. Faster and cheaper: **no**. Time -0.04 s (95% interval -0.38 to +0.28 s), cost +$0.0005 (-0.0002 to +0.0013).

**Why the wrong answers.** The converter rounds unless a box is cleared. The first task ("77 degrees Fahrenheit") was learned with the box as it was; the repeats asked for two decimals. Old gave 177 once too, but as `likely` with a note, and the agent did the task afresh. New called it `verified`, because the agent had picked the route itself, and the agent passed it on. That is a fault of this change. 38 for 37.78 happens in old as well: the agent worked out the decimals by itself.

**Why no faster.** The agent does pick the right route: on the form sites 31 of 36 ordinary repeats were answered by it, and it never picked one for a look-alike. But old needed one call for 29 of those 36 already, mostly because the saved steps are done ahead and the agent reads the page. A repeat in one call costs two turns of the model (about 2.7 s) and one visit to the site (about 3.2 s) whichever way the answer comes. On the six look-up sites the agent opened the right page at once, and there was nothing to save.

**Why dearer.** The list changes when a route is saved, and the provider then charges for the instructions anew: about $0.010 for that repeat instead of $0.0023.

The practice runs (seen sites, forms) had 24 of 24 ordinary repeats in one call; no old version ran beside them, so they had said nothing about a gain.

`compass/route-menu` is not merged.
