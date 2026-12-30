# Reuse set 2: faster and more reuse, but not counted as a pass

Registered in `PREREG_reuse2.md`; run once on 29 Dec 2026 in the order old, new, new, old. Old is `main` at `4a9fea04`, new is `a6563efd` (tag `reuse2-run`). 60 tasks on 12 unseen form sites, no site left out. Set 1 for the same question failed (`RESULTS_reuse1.md`).

| Both runs | Old | New |
|---|---|---|
| Right / wrong of 120 | 119 / 1 | 119 / 1 |
| Repeats that used saved steps in the first call, of 96 | 37 | **49** |
| Repeats finished in one tool call, of 96 | 39 | **51** |
| Average time of a repeat | 8.57 s | **7.81 s** |
| Average cost of a repeat | $0.00700 | **$0.00614** |
| Wrong answers Compass itself gave on repeats | 5 | **2** |

1. As many right, no more wrong: **yes**.
2. No answer wrong because of steps done ahead or a value in the wrong box: **only by the letter**. Every final answer was free of that. But Compass itself twice gave one that was wrong, and the model put it right on its own:
   - `q06_divider_05`, once in old and once in new: `verified` 0.366. The output voltage of 5 had gone into the box for resistance 2, the last one left. Asked was the resistance, 100.
   - `q02_slope_05`, once in new: `likely` 3, the slope. Asked was the y intercept, 6.
3. More repeats use saved steps: **yes**, 49 against 37.
4. Faster and cheaper, with the interval of the time below zero: **yes**, by 0.77 s (95% interval 0.28 to 1.27 s) and $0.00086 (0.00030 to 0.00148).

`grade()` only looks at the model's last answer, so it does not see 2. A tool that calls 0.366 `verified` has failed at what the condition was there for, so this is **not counted as a pass** and nothing was merged on it. The old version did this more often: besides the 0.366 it showed 13.333 for 5, 10 for 100 and twice 240 for 15 as the saved steps' answer.

The one wrong final answer is the same task in both (`q04_binomial_02`, 0.159 for 0.158): the page shows 0.1585, the exact value is 0.158496.

**What was still missed.** Of the 47 repeats that did not use saved steps, 15 were on two sites that send the form to themselves (`q04_binomial`, `q12_calendar`), which is never done ahead; the calendar's route could not have been used ahead anyway, since "14", "July" and "1789" were kept as fixed words beside the date. The others mostly named or wrote a value in a way that was not understood: "(2,1)", "r1 150", "18 percent" for "18%", "850 voters", "miles per hour".
