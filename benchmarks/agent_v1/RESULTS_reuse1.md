# Reuse set 1: failed

Registered in `PREREG_reuse1.md`; run once on 29 Dec 2026 in the order old, new, new, old. Old is `main` at `30b581a2`, new is `7f518321` (tag `reuse1-run`). 60 tasks on 12 unseen sites, no site left out.

| Both runs | Old | New |
|---|---|---|
| Right / wrong of 120 | 119 / 1 | 120 / 0 |
| Repeats that used saved steps in the first call, of 96 | 25 | **22** |
| Average time of a repeat | 7.88 s | 7.39 s |
| Average cost of a repeat | $0.00600 | $0.00584 |

1. As many right, no more wrong: **yes**.
2. No wrong answer from steps done ahead: **yes**.
3. More repeats use saved steps: **no**, 22 against 25.
4. Faster and cheaper on average: **yes**, by 0.49 s (95% interval 0.04 to 1.00 s) and $0.00016 (interval includes zero). Since no more repeats used saved steps, the change cannot be credited with the time.

All four had to hold, so this is a **failure**. On the seen practice tasks the same code had gone from 15 to 29 of 40: the practice did not carry over.

The one wrong answer (old, `p10_elements_04`): 961.75 for a silver melting point of 961.78.

**Why, from the logs.** 32 of the 96 repeats were on the four lookup sites, where the first page has the answer and there are no steps to save. Of the rest, most missed because the client names and writes the values differently each time ("three years" for 3, "sd" for "standard deviation", "m2" for "square metres", "r1" for "first"). Two sites had causes of their own: a box that shows "7,500.00" for a typed "7500" was taken for a failed step, and a site whose consent window posts to an advert network was treated as one that sends something. The safety rule itself stopped only 8 of 192 recorded calls.
