# Reuse set 3: failed

Registered in `PREREG_reuse3.md`; run once on 30 Dec 2026 in the order old, new, new, old. Old is `main` at `4a9fea04`, new is `7e5dd40b` (tag `reuse3-run`). 60 tasks on 12 unseen form sites, no site left out. Set 1 for the same question failed (`RESULTS_reuse1.md`); set 2 was not counted as a pass (`RESULTS_reuse2.md`).

| Both runs | Old | New |
|---|---|---|
| Right / wrong of 120 | 120 / 0 | 120 / 0 |
| Wrong answers Compass itself gave | 4 | **0** |
| Repeats that used saved steps in the first call, of 96 | 32 | 39 |
| Repeats done in one tool call, of 96 | 34 (35%) | 37 (39%) |
| Average time of a repeat | 7.94 s | **8.53 s** |
| Average cost of a repeat | $0.00681 | $0.00694 |

1. As many right, no more wrong: **yes**.
2. None of Compass's own answers in new is wrong: **yes**. `compare.py` lists one, `s06_kinetic_03`, "1.6 kJ" for 1600 J, which is right; the same one is listed in old and not counted there either. The four of old: 38.90 (the area) for a side of 35, 5 kJ for a mass of 32 kg, and twice the volume of a cone for its slant length.
3. More repeats use saved steps: **yes**, 39 against 32.
4. Faster and cheaper: **no**. Repeats were 0.60 s **slower** (95% interval 0.06 to 1.13 s) and cost $0.00013 more (interval includes zero).

All four had to hold, so this is a **failure**.

**Why.** 21 of the 57 repeats in new that used no saved steps in the first call were on the three sites that send the form to themselves, where nothing is done ahead. Most others were worded in yet another way ("bigger root", "og" and "fg", "legs 8 and 15"). Rules for how a value may be written gained 12 of 96 repeats on set 2 and 7 of 96 here, and the time went down, down and up over the three sets. This line of rules is ended here. What held up is the part that keeps Compass from answering another question.
