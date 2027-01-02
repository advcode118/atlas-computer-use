# Compass actions: blind results

Each set was pre-registered (tasks, expected answers, grader, bars) and pinned by SHA-256 before its first run, run once per arm (Compass first, then Browser Use 1.0.12 with the same model, `gpt-6.1-sol` up to set 22 and `gpt-6.2-sol` in sets 23 to 27), and published whichever way it went. A set is retired after its run; fixes are tested on the next set, never by rerunning one. Results per run are in `results/` (`rows.jsonl`, `report.txt`, one trace per Compass run in `traces/`), and `results/blind*_compare.json` holds the bars, replay check failures and every task Compass did not get right, regraded with the frozen grader in `run.py`.

Bars: (1) at least as accurate as Browser Use, (2) first visit within 1.25x of its time, (3) repeats at least 3x faster, (4) cheaper overall and repeats at least 3x cheaper. Ratios are Browser Use over Compass (higher is better for Compass).

**Two things favour Compass in every set** (added 23 December 2026 after an independent audit). It ran the model at low effort, Browser Use at its default, medium; set 1's preregistration says so, this page did not. And Compass keeps its browser open between tasks while Browser Use started one for each: 1.8 to 2.2 s to start and close on this computer. Taking 2 s off, repeats of sets 19, 20, 21 and 23 together go from 2.7x to 2.4x.

**The marking program refuses some right answers, mostly Browser Use's**, because they are long or write a date or a number another way. The tables per set are as marked. [`read_by_hand.json`](results/read_by_hand.json) lists the 100 answers marked wrong that are right when read, and one that is a refusal. With those, sets 1 to 18 are Compass 1,046 right and 10 wrong, Browser Use 1,040 right and 2 wrong; sets 19, 20, 21, 23, 24, 25, 26 and 27 are Compass 451 right and 12 wrong, Browser Use 474 right and 0 wrong, of 477.

**Costs in sets 1 to 10 are somewhat too low for both tools.** OpenAI charges 25% extra for text it writes to its prompt cache, and the ledger did not count that until set 11. From later runs, the effect is about +20% on a Compass model call and +13% on a Browser Use one.

**The spend record slowed both tools down in the later sets** (found 25 December 2026). It was one file, read and written twice for each model call, and it had grown to 27,000 calls: 0.25 s a call by set 25. Browser Use makes more calls, so it lost more by it: without it, the time ratios of the later sets would be slightly lower than shown. It takes 0.006 s a call from set 26 on.

The main result for 1.2.0 is [set 19](#set-19-every-bar-passed-two-wrong-answers-on-repeats); 1.2.0 also has a fix for its two wrong answers, made after the run. The main result for 1.1.2 is [set 11](#set-11-the-main-result-for-112). Sets 1 to 9 describe 1.1.1.

| Set | Pairs | Compass right / wrong | Browser Use right / wrong / unsure | First visit speed | Repeat speed | Repeat cost | Total cost | What the traces showed |
|---|---:|---:|---:|---:|---:|---:|---:|---|
| [1](PREREGISTRATION.md) | 56 | 56 / 0 | 56 / 0 / 0 | 1.59x | 2.06x | 2.53x | 2.21x | 2 replicates; template bugs (encoded addresses, host names, list answers) slowed repeats |
| [2](PREREGISTRATION_v2.md) | 20 | 20 / 0 | 18 / 0 / 2 | 1.71x | 2.41x | 2.81x | 2.34x | Browser Use's browser could not open the http site twice; product ids in addresses, a password shown on the page |
| [3](PREREGISTRATION_v3.md) | 16 | 14 / 2 | 16 / 0 / 0 | 2.04x | 4.44x | 9.83x | 4.22x | 2 wrong: a cart route replayed for another shirt though the name steered no step (fixed: every value must steer a step) |
| [4](PREREGISTRATION_v4.md) | 12 | 12 / 0 | 12 / 0 / 0 | 1.38x | 1.47x | 1.61x | 1.33x | no wrong answers; slugs in addresses, values inside identifiers, same-named search results |
| [5](PREREGISTRATION_v5.md) | 12 | 12 / 0 | 12 / 0 / 0 | 0.89x | 2.03x | 4.76x | 2.51x | no wrong answers; a shop that never stops adding prefetch links, product cards whose text grows |
| [6](PREREGISTRATION_v6.md) | 12 | 12 / 0 | 12 / 0 / 0 | 1.23x | 1.65x | 2.86x | 1.92x | no wrong answers; a filter that listens for key presses, buttons whose message depends on the button |
| [7](PREREGISTRATION_v7.md) | 22 | 22 / 0 | 22 / 0 / 0 | 0.65x | 0.61x | 0.82x | 0.79x | first set with the new actions. Slower and dearer: on one shop (4 tasks) Compass could not see an "Add to cart" built from a plain `<div>` nor tick a checkbox covered by its label, ran out of turns and handed over to Browser Use, about 100 s each. On the other 18 tasks: 12.2 s against 17.8 s, $0.15 against $0.25. Both causes fixed after this run |
| [8](PREREGISTRATION_v8.md) | 19 | 15 / 0 (4 unsure) | 19 / 0 / 0 | 0.48x | 1.16x | 2.25x | 1.38x | **failed the release rule.** On the coffee shop (4 tasks) the drinks are drawings with a click handler and no hand cursor, so Compass could not see them and gave up; it did not hand over to Browser Use because it took the page's Google Analytics ping for something sent. The other 15 tasks: 15 right, 6.7 s against 15.9 s. Both causes fixed after this run |
| [9](PREREGISTRATION_v9.md) | 20 | 20 / 0 | 20 / 0 / 0 | 0.67x | 0.80x | 0.94x | 0.76x | an extra set, after set 8 failed the release rule; passes it. On one shop (4 tasks) "Add to basket" is a link with no address, which Compass did not list, so it handed over to Browser Use after about 75 s. The other 16 tasks: 10.6 s against 20.2 s. Fixed after this run: such links are listed, and a run that gets nowhere for 3 turns hands over then |

Across all nine (189 pairs): Compass 183 of 189 right (2 wrong, 4 unsure), Browser Use 187 of 189 (2 unsure). Mean 14.6 s against 18.5 s, p90 24.8 s against 25.9 s, $1.74 against $2.57. First visits (48): 19.1 s against 19.0 s. Repeats (141): 13.1 s against 18.3 s; the 60 that ran on saved steps with no model call: 4.0 s against 17.4 s. On 14 tasks Compass gave up or handed over to Browser Use: 76.6 s against 16.9 s. The fixes made after set 9 have not been measured on a blind set.

Across the first six: Compass 126 of 128 right (2 wrong, both in set 3), Browser Use 126 of 128 (2 unsure). Accuracy at least Browser Use's held on every set but set 3; first visits within 1.25x and a lower total cost held on every set. Repeats 3x faster held only on set 3; pooled, repeats were 2.1x faster and 2.9x cheaper. Exactly repeated tasks were 2.5 to 7.3 times faster; tasks of the same shape with other values on a site seen once were 1.2 to 3.7 times faster (under 2.5 on five of six sets), because each new site brought a case the saved steps did not yet cover and the run fell back to the model from that step.

## Set 31, on DeepSeek: 49 of 50 right against 47, but one answer was wrong and it cost more, so it failed

[Preregistered](PREREGISTRATION_v31.md). 50 tasks on 10 new sites, half ordinary and half hard, run once per arm on 2 January 2027 with `main` at `7bf4371f` (`results/deepseek31_*`). Both tools used `deepseek-ai/DeepSeek-V4.1-Flash-1214`, so this set is in none of the totals either.

| | Compass | Browser Use |
|---|---:|---:|
| Right / wrong / unsure, as graded | 49 / 1 / 0 | 46 / 4 / 0 |
| Right / wrong / unsure, read by hand | 49 / 1 / 0 | 47 / 3 / 0 |
| First visit (10), mean / median / p90 | 19.8 s / 17.1 s / 37.2 s, $0.115 | 27.7 s / 20.2 s / 34.0 s, $0.049 |
| Repeats (40), mean / median / p90 | 19.7 s / 11.4 s / 36.7 s, $0.321 | 29.7 s / 22.8 s / 65.1 s, $0.228 |
| - exact (10) | 15.4 s | 35.5 s |
| - same shape (10) | 21.7 s | 25.7 s |
| - reworded (10) | 16.5 s | 30.3 s |
| - casual (10) | 25.2 s | 27.3 s |
| All, mean / median / p90 | 19.7 s / 12.7 s / 37.2 s, $0.436 | 29.3 s / 21.9 s / 65.1 s, $0.277 |

| Bar | Result | |
|---|---|---|
| At least 95% as many right as Browser Use | 49 against 47 read by hand (104%) | met |
| First visit at most 1.25x its time and 1.2x its cost | 0.71x its time, **2.34x its cost** | **missed** (cost) |
| Repeats at least 3x faster | **1.51x** (95% range over the sites 1.06 to 2.45) | **missed** |
| Repeats at least 3x cheaper | **0.71x**, so 1.4x dearer | **missed** |
| Goal: no wrong answer in 50 | **1** | **missed** |

| | Compass right | Browser Use right | Compass, mean | Browser Use, mean | Compass, cost | Browser Use, cost |
|---|---:|---:|---:|---:|---:|---:|
| ordinary (25) | 25 | 25 | 9.8 s | 16.4 s | $0.117 | $0.068 |
| hard (25) | 24 | 22 | 29.6 s | 42.3 s | $0.319 | $0.209 |

- **The first of the four DeepSeek sets in which Compass has at least as many right as Browser Use.** Hard tasks: 24 of 25, after 14, 19 and 19. Two answers' difference in 50 is within chance, and the sites differ, so this shows no lead over Browser Use; what it does show is that the unanswered hard tasks of sets 28 to 30 did not come back on these sites.
- **No task was left without an answer**, after 10, 5 and 6 in the sets before.
- **The one wrong answer:** the language with the second-highest latitude (Grambank, reworded task). Compass gave the highest, Nhengatu at 1.05, for Cocama-Cocamilla at -4.50. A saved route had opened the right table. The short model call that reads the result then named the first of the ranking and not the second, and after a saved route nothing checks that call; on a first visit every answer is checked. Tried again afterwards it went wrong once in three times.
- **Eight of Compass's right answers are Browser Use's** (three on Railway Codes, four on the Paralympic medal tables, one on Django). On its own it has 41 of 50, against 38, 32 and 34.
- **Only 6 of 40 repeats ran with no model** (15%, goal 60%), all exact ones. 11 were done anew from the start and 15 needed the model to finish a saved route.
- **Most of the time and money is in three sites.** Getty (29% of the cost), National Historic Ships and the Paralympic tables saved no route on the first visit, so most of their repeats began anew. Browser Use was slow on Getty too.
- **Browser Use's three wrong answers** are one site (W3C): asked for the earliest date of a table, it gave the first row, which is the latest. The fourth was graded wrong for the length of its text and has the right date. All of Compass's answers were kept as graded.
- **No answer key had to be corrected.** The three W3C tables and the Grambank ranking were read again by hand.
- **Conditions:** 12 calls were timed before each arm; the longest took 0.8 s and 1.0 s. The author of the tasks was not fully blind: its session started in the project's folder.

## Set 30, on DeepSeek: 44 of 50 right against 50 and no wrong answer, so it failed again

[Preregistered](PREREGISTRATION_v30.md). 50 tasks on 10 new sites, half ordinary and half hard, run once per arm on 2 January 2027 with `main` at `b85d642d` (`results/deepseek30_*`). Both tools used `deepseek-ai/DeepSeek-V4.1-Flash-1214`, so this set is in none of the totals either. Between the preregistration and the run one line of the runner changed: its spending limit for DeepSeek, from $50 to the $75 approved on 2 January.

| | Compass | Browser Use |
|---|---:|---:|
| Right / wrong / unsure, as graded | 44 / 0 / 6 | 47 / 3 / 0 |
| Right / wrong / unsure, read by hand | 44 / 0 / 6 | 50 / 0 / 0 |
| First visit (10), mean / median / p90 | 13.0 s / 9.0 s / 42.5 s, $0.070 | 17.5 s / 12.3 s / 37.1 s, $0.050 |
| Repeats (40), mean / median / p90 | 12.0 s / 8.8 s / 25.9 s, $0.237 | 17.0 s / 13.7 s / 32.5 s, $0.231 |
| - exact (10) | 9.6 s | 14.3 s |
| - same shape (10) | 13.8 s | 18.5 s |
| - reworded (10) | 12.0 s | 21.3 s |
| - casual (10) | 12.4 s | 14.0 s |
| All, mean / median / p90 | 12.2 s / 8.8 s / 25.9 s, $0.307 | 17.1 s / 13.1 s / 32.5 s, $0.281 |

| Bar | Result | |
|---|---|---|
| At least 95% as many right as Browser Use | **44 against 50 read by hand (88%)** | **missed** |
| First visit at most 1.25x its time and 1.2x its cost | 0.74x its time, **1.38x its cost** | **missed** (cost) |
| Repeats at least 3x faster | **1.42x** (95% range over the sites 1.12 to 1.82) | **missed** |
| Repeats at least 3x cheaper | **0.97x**, so no cheaper | **missed** |

| | Compass right | Browser Use right | Compass, mean | Browser Use, mean | Compass, cost | Browser Use, cost |
|---|---:|---:|---:|---:|---:|---:|
| ordinary (25) | 25 | 25 | 8.8 s | 10.9 s | $0.083 | $0.061 |
| hard (25) | 19 | 25 | 15.5 s | 23.3 s | $0.224 | $0.220 |

- **No wrong answer in 50**, the first of the three DeepSeek sets without one (2 in set 28, 1 in set 29).
- **All six tasks without an answer ended at the rule of set 29 again:** Compass got stuck and, because "data was sent", did not hand the task over. What was sent were two shop searches (Olimex, four tasks), one search of an archive (NRHP) and the look-up of a place (PVWatts). The change made after set 29 (#472) lets plain searches through, but not these. Browser Use had all six right.
- **On Olimex Compass had the right sum each time** (98 + 100 = 198) and refused it itself: the page says "98 x 28 mm", and it did not accept one number out of such a line.
- **Six of Compass's right answers are Browser Use's** (all five on curling, one on OPM). On its own it has 38 of 50, against 32 in set 29 and 34 in set 28.
- **Only 7 of 40 repeats ran with no model** (18%, goal 60%), six of them exact ones. 15 were done anew from the start and 8 took over only part of a saved route.
- **Browser Use was faster here than in sets 28 and 29** (17 s against 34 s and 26 s on average), so Compass's lead shrank although it was faster itself too. The sites differ, so that says little about either tool.
- **Browser Use's 3 answers read as right** give the value that was asked for in a longer text than the grader allows. All of Compass's right answers are as short as the key. No answer key had to be corrected.

## Set 29, on DeepSeek: 44 of 50 right against 50, so it failed, though closer than set 28

[Preregistered](PREREGISTRATION_v29.md). 50 tasks on 10 new sites, half ordinary and half hard, run once per arm on 1 January 2027 with `main` at `6062ee34` (`results/deepseek29_*`). Both tools used `deepseek-ai/DeepSeek-V4.1-Flash-1214`, so this set is in none of the totals either.

| | Compass | Browser Use |
|---|---:|---:|
| Right / wrong / unsure, as graded | 44 / 1 / 5 | 29 / 21 / 0 |
| Right / wrong / unsure, read by hand | 44 / 1 / 5 | 50 / 0 / 0 |
| First visit (10), mean / median / p90 | 17.7 s / 13.5 s / 33.2 s, $0.122 | 22.0 s / 18.4 s / 32.0 s, $0.054 |
| Repeats (40), mean / median / p90 | 15.0 s / 8.6 s / 26.2 s, $0.350 | 27.3 s / 19.8 s / 49.5 s, $0.249 |
| - exact (10) | 10.5 s | 22.1 s |
| - same shape (10) | 17.4 s | 22.6 s |
| - reworded (10) | 16.6 s | 36.8 s |
| - casual (10) | 15.4 s | 27.9 s |
| All, mean / median / p90 | 15.5 s / 9.7 s / 33.2 s, $0.472 | 26.3 s / 19.6 s / 47.2 s, $0.303 |

| Bar | Result | |
|---|---|---|
| At least 95% as many right as Browser Use | **44 against 50 read by hand (88%)** | **missed** |
| First visit at most 1.25x its time and 1.2x its cost | 0.80x its time, **2.26x its cost** | **missed** (cost) |
| Repeats at least 3x faster | **1.82x** (95% range over the sites 1.21 to 3.19) | **missed** |
| Repeats at least 3x cheaper | **0.71x**, so dearer | **missed** |

| | Compass right | Browser Use right | Compass, mean | Browser Use, mean | Compass, cost | Browser Use, cost |
|---|---:|---:|---:|---:|---:|---:|
| ordinary (25) | 25 | 25 | 8.0 s | 19.9 s | $0.052 | $0.096 |
| hard (25) | 19 | 25 | 23.1 s | 32.6 s | $0.420 | $0.207 |

- **Ordinary tasks: all right, 2.5x as fast and at about half the cost. Hard tasks: 6 fewer right, and twice the cost.** Set 28 had 14 hard ones right. The sites differ, so that is an indication and no proof.
- **All five tasks without an answer are one site** (LEGISinfo, bills compared by date), and one rule of Compass's kept it from handing them over. After "data was sent" it does not start again elsewhere, so that nothing is done twice. What was sent here were the site's own search filters. Looking back, all ten unanswered tasks of set 28 ended at the same rule, where the stored traces show visitor counters and Cloudflare's check of the browser. Browser Use had these five right.
- **The one wrong answer:** 17 for 18 (ICD-10, two counts added up) on the exact repeat of a task it had right the first time; no route had been saved, so the model did it anew. The live WHO site lists 10 and 8. The goal is none in 50.
- **Twelve of Compass's right answers are Browser Use's**, after it got stuck or doubted itself (all five on Project Euler). On its own it has 32 of 50, against 34 in set 28.
- **Only 6 of 40 repeats ran with no model** (15%, goal 60%), five of them exact ones.
- **Browser Use's 21 answers read as right** give the value that was asked for in a text longer than the grader allows. One is finer than the key (4.36 for 4.4, which the page shows rounded). All of Compass's right answers were kept as graded. Three are long texts too, and one gives "140 x 98 cm" where the height alone was asked for; without that one it is 43.
- **No answer key had to be corrected.** Browser Use came to every one of the 50 on its own.
- **Conditions:** 12 calls were timed before each arm; the longest took 0.9 s and 0.7 s. The author of the tasks was not fully blind: its session started in the project's folder.

## Set 28, on DeepSeek: faster, but 38 of 50 right against 49, so it failed

[Preregistered](PREREGISTRATION_v28.md) with two amendments, both before any run. 50 tasks on 10 new sites, half ordinary and half hard, run once per arm on 31 December 2026 with `main` at `22c000d5` (`results/deepseek28_*`). Both tools used `deepseek-ai/DeepSeek-V4.1-Flash-1214` instead of an OpenAI model, so this set is in none of the totals and can't be compared with the sets before.

| | Compass | Browser Use |
|---|---:|---:|
| Right / wrong / unsure, as graded | 38 / 2 / 10 | 42 / 8 / 0 |
| Right / wrong / unsure, read by hand | 38 / 2 / 10 | 49 / 1 / 0 |
| First visit (10), mean / median / p90 | 24.5 s / 16.4 s / 43.1 s, $0.060 | 32.8 s / 32.0 s / 36.9 s, $0.047 |
| Repeats (40), mean / median / p90 | 18.8 s / 13.2 s / 47.4 s, $0.214 | 34.1 s / 28.8 s / 61.9 s, $0.202 |
| - exact (10) | 13.1 s | 41.8 s |
| - same shape (10) | 25.1 s | 32.3 s |
| - reworded (10) | 18.2 s | 29.4 s |
| - casual (10) | 18.9 s | 32.8 s |
| All, mean / median / p90 | 20.0 s / 13.3 s / 47.4 s, $0.274 | 33.8 s / 30.7 s / 57.8 s, $0.249 |

| Bar | Result | |
|---|---|---|
| At least 95% as many right as Browser Use | **38 against 49 read by hand (78%)** | **missed** |
| First visit at most 1.25x its time and 1.2x its cost | 0.75x its time, **1.27x its cost** | **missed** (cost) |
| Repeats at least 3x faster | **1.81x** (95% range over the sites 1.17 to 2.82) | **missed** |
| Repeats at least 3x cheaper | **0.94x**, so a little dearer | **missed** |

| | Compass right | Browser Use right | Compass, mean | Browser Use, mean |
|---|---:|---:|---:|---:|
| ordinary (25) | 24 | 24 | 11.9 s | 28.3 s |
| hard (25) | 14 | 25 | 28.1 s | 39.3 s |

- **Ordinary tasks: as many right, 2.4x as fast, at the same cost. Hard tasks: 11 fewer right.** All ten without an answer are two sites: Harvard Art Museums (filters, then the object with the earliest number) and nobelprize.org (two people compared). Each failed five times out of five: it ran out of turns, got stuck, or gave up.
- **Two wrong answers, both on tasks worded in a new way:** a percentage where a rating was asked for (tennis), and a table of 21 years where its last value was asked for (inflation). The goal is none in 50. Browser Use gave the same table for the same task, and it is counted as wrong for both.
- **Four of Compass's right answers are Browser Use's.** On the tennis site it got stuck and handed over. On its own it has 34 of 50.
- **Only 5 of 40 repeats ran with no model** (12%, goal 60%). Even of the ten exact ones only five did.
- **Browser Use's seven answers read as right** (k6_03, k6_04, k8_01, k8_04, k8_05, k9_04, k10_02) give the value that was asked for in a text longer than the grader allows. None of Compass's changed.
- **Why it is not cheaper here:** text the model has seen just before costs a fiftieth on DeepSeek. That was 90% of what Browser Use sent and 44% of what Compass sent in its main call. Also, about $0.043 of Compass's $0.274 was not measured: a stalled call that is asked twice is counted at the most it could cost. Without that all bars come out the same, except the cost of a first visit, which was not worked out apart.
- **Conditions:** the model's service was timed before each arm, and an arm began when none of 12 calls took over 4 s. It may still have been slower for one arm than for the other.
- **The author of the tasks was not fully blind**, as with the sets before: its session started in the project's folder.

## Set 27: repeats no faster than Browser Use, so it failed

[Preregistered](PREREGISTRATION_v27.md), 50 tasks on 10 new sites, half ordinary and half as hard as hard set 1, run once per arm with the product code of `ee7a1017` (`results/blind27_r1_*`). It measures the work done after set 26 and hard set 1 (#419, #421, #422). Compass reached its spending cap of $1.70 after 46 tasks, so those 46 are compared, as preregistered. The four it did not reach (j9_05, j10_03 to 05) are all hard ones, so they would hardly have helped it.

| | Compass | Browser Use |
|---|---:|---:|
| Right / wrong / unsure, as graded | 39 / 4 / 3 | 27 / 19 / 0 |
| Right / wrong / unsure, read by hand | 43 / 0 / 3 | 46 / 0 / 0 |
| First visit (10), mean / median / p90 | 28.9 s / 22.2 s / 46.5 s, $0.570 | 25.3 s / 21.8 s / 43.5 s, $0.518 |
| Repeats (36), mean / median / p90 | 21.2 s / 14.2 s / 49.0 s, $1.297 | 20.9 s / 16.0 s / 34.8 s, $1.935 |
| - exact (10) | 17.4 s | 24.0 s |
| - same shape (9) | 17.4 s | 21.2 s |
| - reworded (9) | 29.8 s | 18.8 s |
| - casual (8) | 20.5 s | 19.2 s |
| All, mean / median / p90 | 22.9 s / 15.4 s / 49.0 s, $1.867 | 21.9 s / 16.6 s / 35.1 s, $2.453 |

| Bar | Result | |
|---|---|---|
| At least 95% as many right as Browser Use | **43 against 46 read by hand (93%)** | **missed** |
| First visit at most 1.25x its time and 1.2x its cost | 1.14x its time, 1.10x its cost | passed |
| Repeats at least 3x faster | **0.99x** | **missed** |
| Repeats at least 3x cheaper | **1.5x** | **missed** |

| Repeats | Compass | Browser Use | |
|---|---:|---:|---|
| ordinary, exact (5) | 6.4 s | 12.9 s | 2.0x |
| ordinary, other values or words (15) | 10.2 s | 12.4 s | 1.2x |
| hard, exact (5) | 28.3 s | 35.2 s | 1.2x |
| hard, other values or words (11) | 39.5 s | 29.8 s | 0.75x |
| no call to the model (6) | 5.9 s | 13.5 s | 2.3x |
| 1 to 3 calls (16) | 11.7 s | 17.1 s | 1.5x |
| 4 or 5 calls (4) | 17.2 s | 20.0 s | 1.2x |
| 6 or more (10) | 47.0 s | 32.0 s | 0.7x |

- **The second number, without the time pages take to load:** repeats 19.9 s against 19.7 s, 0.99x.
- **As graded, bar 1 looks passed** (39 against 27). That is the marking program refusing long answers. Read by hand it is missed.
- **Four of the right answers are Browser Use's own.** On the rugby rankings Compass got stuck and handed over to it. The fifth task there had all three values and ran out of turns one click before the end.
- **No wrong answer.** The three without one all ran out of their 12 turns: a comparison of three dates, and twice a list where the value stands on the page of each item.
- **Only 6 of 36 repeats ran with no model**, all of them ordinary; of the 16 hard ones, 3 got by with one call. Where Compass has to work a task out, a turn takes it about as long as one of Browser Use.
- **One fault made by the last change (#422):** it looks for words like "cheapest" by their ending, and "interest" has it too. All three loan repeats with other values took a needless look at the page.
- **One task took 105 s:** the postage page lost its form and one wait for it took 47 s.
- **What was tuned on the seen sets did not carry over**, once more: there the same code was 2.2x (set 26) and about 1.5x (hard set 1).
- **The author of the tasks was not fully blind**, as with the sets before: its session started in the project's folder, with the project's instructions and an index of its notes in view. It opened no file of the repository.

## Hard set 1: 35 of 40 right against 40, and repeats 1.4x faster, so it failed

[Preregistered](PREREGISTRATION_hard1.md), 40 tasks on 8 new sites, run once per arm with the product code of `1769c229` (`results/hard1_r1_*`). Every task takes a person at least 6 actions, with several filters, more than one page, or a pick from a list by a rule. It is reported apart: it is not in the README's totals of the ordinary sets.

| | Compass | Browser Use |
|---|---:|---:|
| Right / wrong / unsure, as graded | 35 / 5 / 0 | 19 / 21 / 0 |
| Right / wrong / unsure, read by hand | 35 / 5 / 0 | 40 / 0 / 0 |
| First visit (8), mean / median / p90 | 24.3 s / 25.3 s / 33.2 s, $0.426 | 28.8 s / 23.3 s / 52.6 s, $0.384 |
| Repeats (32), mean / median / p90 | 17.0 s / 15.5 s / 29.4 s, $1.027 | 24.5 s / 21.9 s / 37.0 s, $1.610 |
| - exact (8) | 10.9 s | 26.0 s |
| - same shape (8) | 21.2 s | 27.1 s |
| - reworded (8) | 16.3 s | 21.7 s |
| - casual (8) | 19.8 s | 23.2 s |
| All, mean / median / p90 | 18.5 s / 17.2 s / 31.2 s, $1.453 | 25.4 s / 21.9 s / 42.6 s, $1.994 |

| Bar | Result | |
|---|---|---|
| At least 95% as many right as Browser Use | **35 against 40 read by hand (88%)** | **missed** |
| First visit at most 1.25x its time and 1.2x its cost | 0.84x its time, 1.11x its cost | passed |
| Repeats at least 3x faster | **1.44x** | **missed** |
| Repeats at least 3x cheaper | **1.6x** | **missed** |

| Repeats by calls to the model | Compass | Browser Use |
|---|---:|---:|
| none (6) | 8.9 s | 27.6 s |
| 1 to 3 (4) | 11.8 s | 22.0 s |
| 4 or 5 (13) | 16.4 s | 20.6 s |
| 6 or more (9) | 25.8 s | 29.3 s |

- **All five wrong answers are one kind of task.** Asked how many minutes longer the day is in one town than in another, Compass read both times correctly, gave the two and left the subtraction undone, marked as verified. An answer has to stand on a page as a line; one that has to be worked out has no place in Compass. On the other seven kinds it had 35 of 35 right.
- **No repeat with new values ran on saved steps alone.** Of the 24, 17 used pieces of the saved steps, 5 began again and 2 were repaired. These were 1.26x faster. Exact repeats were 2.4x faster.
- **Without the time pages take to load:** repeats 15.1 s against 22.5 s, 1.49x.
- **All 21 of Browser Use's answers marked wrong are right**; they are longer than the frozen grader allows.
- The author of the tasks was not fully blind, as the preregistration says.

## Set 26: repeats 1.8x faster, so it missed the speed bar and the cost bar

[Preregistered](PREREGISTRATION_v26.md), 60 tasks on 11 new sites, run once per arm with the product code of `44be9f68` (`results/blind26_r1_*`). It measures the work done after set 25 (#411 to #417). Both tools finished all 60.

| | Compass | Browser Use |
|---|---:|---:|
| Right / wrong / unsure, as graded | 58 / 1 / 1 | 58 / 2 / 0 |
| Right / wrong / unsure, read by hand | 58 / 1 / 1 | 60 / 0 / 0 |
| First visit (11), mean / p90 | 13.2 s / 18.9 s, $0.201 | 19.4 s / 28.2 s, $0.348 |
| Repeats (44), mean / p90 | 10.2 s / 14.5 s, $0.568 | 18.3 s / 25.2 s, $1.543 |
| - exact (11) | 4.8 s | 18.0 s |
| - same shape (11) | 10.2 s | 18.3 s |
| - reworded (11) | 16.0 s | 17.8 s |
| - casual (11) | 9.6 s | 19.2 s |
| Related tasks (5), mean | 7.9 s | 15.6 s |
| All, mean / p90 | 10.5 s / 16.7 s, $0.815 | 18.3 s / 25.7 s, $2.023 |

| Bar | Result | |
|---|---|---|
| At least 95% as many right as Browser Use | 58 against 60 read by hand (97%) | passed |
| First visit at most 1.25x its time and 1.2x its cost | 0.68x its time, 0.58x its cost | passed |
| Repeats at least 3x faster | **1.80x** | **missed** |
| Repeats at least 3x cheaper | **2.7x** | **missed** |

- **The second number, without the time pages take to load:** repeats 9.1 s against 17.0 s, 1.88x.
- **One task ran for 88 s and 21 calls and gave up.** It looked for a depth that Browser Use found on the same page. It counts; without it the ratio would be 2.17x, still a miss. By the median, repeats were 7.1 s against 16.8 s, 2.4x.
- **The wrong answer** came after saved steps, with the model reading the page: asked for a film's editor, Compass gave "First Assistant", a job title on the page and not a name.
- **Why repeats were slow:** the 13 that ran with no model took 4.7 s, 4.0x faster than Browser Use on the same tasks. The 6 with one call were 3.6x faster, the 25 with more calls 1.2x. Only 2 of the 33 repeats with a new value ran with no model at all.
- **The practice number was too good again.** On set 25, which had been seen, the same code was 2.6x. What was gained there did not carry over.
- **The author of the tasks was not fully blind**, as with set 25: its session started in the project's folder, with the project's instructions and an index of its notes in view. It opened no file of the repository.
- **Both of Browser Use's answers marked wrong are right**, in an answer longer than the frozen grader allows.

## Set 25: repeats 2.3x faster and one wrong answer, so it missed the speed bar

[Preregistered](PREREGISTRATION_v25.md), 60 tasks on 11 new sites, run once per arm with the product code of `0a1df03e` (`results/blind25_r1_*`). It measures the work done after set 24 (#405, #407). Both tools finished all 60.

| | Compass | Browser Use |
|---|---:|---:|
| Right / wrong / unsure, as graded | 58 / 2 / 0 | 44 / 16 / 0 |
| Right / wrong / unsure, read by hand | 59 / 1 / 0 | 60 / 0 / 0 |
| First visit (11), mean / p90 | 12.7 s / 20.1 s, $0.236 | 17.4 s / 25.9 s, $0.376 |
| Repeats (44), mean / p90 | 7.3 s / 12.2 s, $0.393 | 16.8 s / 24.0 s, $1.564 |
| - exact (11) | 3.4 s | 18.2 s |
| - same shape (11) | 10.5 s | 15.5 s |
| - reworded (11) | 7.9 s | 17.4 s |
| - casual (11) | 7.5 s | 16.0 s |
| Related tasks (5), mean | 13.0 s | 16.4 s |
| All, mean / p90 | 8.8 s / 15.0 s, $0.709 | 16.9 s / 24.2 s, $2.114 |

| Bar | Result | |
|---|---|---|
| At least 95% as many right as Browser Use | 59 against 60 read by hand (98%) | passed |
| First visit at most 1.25x its time and 1.2x its cost | 0.73x its time, 0.63x its cost | passed |
| Repeats at least 3x faster | **2.29x** | **missed** |
| Repeats at least 3x cheaper | 4.0x | passed |

- **The second number, without the time pages take to load:** repeats 6.6 s against 15.4 s, 2.33x. It does not explain the miss.
- **The wrong answer** was given with no model and no warning. The page lists every match of a football season, each with its own attendance. The steps were learned in one season, and in another the same place on the page held the match before the one asked about. No fix is part of this result.
- **Why repeats were slow:** the 14 that ran with no model took 3.2 s, 5.4x faster than Browser Use on the same tasks. The 9 with one call to the model were 3.3x faster, the 21 with more calls 1.5x. One of these took 49 s and 12 calls; it counts, and without it the ratio would be 2.6x.
- **The estimate before the run was too good.** On the sets used for development 78 of 105 repeats needed no model or only the short routing question, and the estimate was 3.5x. Here it was 20 of 44. As after set 23, what was gained on known sites mostly did not carry over to new ones.
- **The author of the tasks was not fully blind.** It opened no file of this repository, but its session started inside a checkout of it, so it had the project's instructions, an index of notes with some earlier results and recent commit titles in view.
- **All 16 of Browser Use's answers marked wrong are right**, most of them in an answer longer than the frozen grader allows. One of Compass's two is right as well (6.773 for 6.77).

## Set 24: three wrong answers and repeats 2.1x faster, so it failed

[Preregistered](PREREGISTRATION_v24.md), 60 tasks on 11 new sites, run once per arm at commit `6328e2d9` (`results/blind24_r1_*`). It measures the work done after set 23.

**Browser Use stopped at its spending cap after 42 tasks**, because it cost more per task here than expected. As the preregistration says, only the 42 tasks both tools finished are compared (9 of the 11 sites; the last two are missing). Compass did all 60: 57 right, 3 wrong.

| The 42 tasks both finished | Compass | Browser Use |
|---|---:|---:|
| Right / wrong / unsure, as graded | 39 / 3 / 0 | 26 / 16 / 0 |
| Right / wrong / unsure, read by hand | 39 / 3 / 0 | 42 / 0 / 0 |
| First visit (9), mean / p90 | 14.6 s / 22.7 s, $0.127 | 21.2 s / 29.8 s, $0.259 |
| Repeats (29), mean / p90 | 11.1 s / 21.2 s, $0.246 | 23.1 s / 32.7 s, $1.120 |
| - exact (8) | 9.4 s | 25.0 s |
| - same shape (8) | 13.4 s | 22.2 s |
| - reworded (7) | 10.3 s | 23.4 s |
| - casual (6) | 11.3 s | 21.5 s |
| Related tasks (4), mean | 9.9 s | 24.6 s |
| All, mean / p90 | 11.7 s / 20.9 s, $0.42 in total | 22.8 s / 29.8 s, $1.55 in total |

| Bar | Result | |
|---|---|---|
| At least 95% as many right as Browser Use | 39 against 42 read by hand (93%) | **missed** |
| First visit at most 1.25x its time and 1.2x its cost | 0.69x its time, 0.49x its cost | passed |
| Repeats at least 3x faster | **2.08x** | **missed** |
| Repeats at least 3x cheaper | 4.6x | passed |

- **The second number, without the time pages take to load:** repeats 9.8 s against 21.2 s, 2.16x. Loading pages is 1.3 s of a Compass repeat and 1.9 s of a Browser Use one, so it does not explain the miss.
- **The three wrong answers are one fault, and all three were called verified.** The steps were learned with a surname that finds one chess player. For other surnames the site lists several people, as "Cramling, Pia", and the repeat read the first of them. 1.2.0 has the same fault. The fix is not part of this result.
- **Why repeats were slow:** the 9 repeats that ran with no model took 4.6 s, 5.5x faster than Browser Use on the same tasks. The 20 that called the model took 14.0 s, 1.6x faster. In set 23 14 of 44 needed no model, so the share did not get better on new sites, although it did on the sets used for development.
- **Browser Use's 16 answers marked wrong are the grader's**: each holds the right value in an answer longer than the frozen grader allows.

## Set 23: 59 of 60 right, repeats 2.5x faster, so it missed the speed bar

[Preregistered](PREREGISTRATION_v23.md), 60 tasks on 11 new sites, run once per arm at commit `5718a8be` (`results/blind23_r1_*`, bars in `results/blind23_compare.json`). It measures the work done after set 21 and is the first set with `gpt-6.2-sol` for both tools. Nothing was left out.

| | Compass | Browser Use |
|---|---:|---:|
| Right / wrong / unsure, as graded (60) | 59 / 1 / 0 | 56 / 4 / 0 |
| Right / wrong / unsure, read by hand (60) | 59 / 1 / 0 | 60 / 0 / 0 |
| First visit (11), mean / p90 | 9.7 s / 14.8 s, $0.138 | 15.3 s / 23.2 s, $0.249 |
| Repeats (44), mean / p90 | 6.0 s / 9.9 s, $0.250 | 14.8 s / 22.7 s, $1.003 |
| - exact (11) | 4.0 s | 14.4 s |
| - same shape (11) | 7.0 s | 16.2 s |
| - reworded (11) | 6.4 s | 14.8 s |
| - casual (11) | 6.6 s | 14.0 s |
| Related tasks (5), mean | 6.7 s | 16.3 s |
| All, mean / p90 | 6.8 s / 12.4 s, $0.43 in total | 15.1 s / 23.7 s, $1.39 in total |

| Bar | Result | |
|---|---|---|
| At least 95% as many right as Browser Use | 59 against 60 read by hand (56 as graded) | passed |
| First visit at most 1.25x its time and 1.2x its cost | 0.63x its time, 0.55x its cost | passed |
| Repeats at least 3x faster | **2.47x** | **missed** |
| Repeats at least 3x cheaper | 4.0x | passed |

- **Why the speed bar was missed.** Browser Use took 15 s a task here, against 24 to 25 s in sets 20 and 21. The model and the sites both changed, so this set cannot say which of them made it faster. Compass's repeats took 6.0 s, against 6.6 s in set 21. The 14 repeats that ran with no model took 3.2 s, 4.4x faster than Browser Use on the same tasks; the 30 that called the model took 7.3 s, 2.1x faster.
- **The one wrong answer** was a related question: "search for Quercus robur and tell me the family listed for it" gave the seven families in the page's filter menu, from saved steps, because the menu has the heading "Family".
- **All 44 repeats were right**, reworded and casual ones included.
- **Browser Use's four wrong answers are the grader's**: its answers hold the right value but are longer than the frozen grader allows (200 characters for a number, 300 for a text). All four are right when read.

## Set 22: a check of look-alike rows, one wrong answer, so it failed

[Preregistered](PREREGISTRATION_v22.md), 30 tasks on 6 new sites, Compass only, run once at commit `11475725` (`results/blind22_r1_*`). Its one question was whether the fix after set 21 holds on other pages where every row looks alike. **It did not quite: 28 right, 1 wrong, 1 unsure.** The bar was no wrong answer. There is no Browser Use run beside it, so it says nothing about how the two compare.

| | Right | Mean time | Cost |
|---|---:|---:|---:|
| First visit (6) | 6 | 15.7 s | $0.073 |
| Exact repeat (6) | 5 | 2.5 s | $0 |
| Same shape (6) | 6 | 9.2 s | $0.080 |
| Reworded (6) | 6 | 6.7 s | $0.020 |
| Casual (6) | 5 | 25.2 s | $0.049 |

- **The wrong answer** was an exact repeat: "which team won the 1986 World Series" gave 1979's winner, from saved steps, with no warning. The saved line shape ("7 Game Series" and a team) fits a dozen rows. The rule from set 21, that such a line proves nothing by itself, was not applied to exact repeats. Fixed after the run: it now is, and the row is also known by the nearest line above it that the page has only once.
- **The unsure one** (76 s) could not open the site, which stopped answering during the run and was still unreachable from this machine afterwards.
- **Two reads of a result stalled for 20 s** each before being asked again. Of 551 such calls on record, 98% took under 6 s, so the limit for them is now 8 s.
- One route clicked "Tiger" for the Nurse Shark, whose only link stood in a closed menu. Its check caught that, and the model finished the task in 34 s. The closed menu is now looked at.

## Set 21: after the reuse work, repeats 3.7x faster, three wrong answers

[Preregistered](PREREGISTRATION_v21.md), 60 tasks on 11 new sites, run once per arm at commit `dbe422d1` (`results/blind21_r1_*`, bars in `results/blind21_compare.json`). It measures the work done after set 20, on sites that work had never seen. The 5 tasks on NutritionValue.org are left out by the preregistered rule: the site showed Compass a human check. **Browser Use got all 5 of them right.** That is a gap in Compass and not only the site's doing: see [the note under set 20](#the-ten-tasks-without-an-answer).

| | Compass | Browser Use |
|---|---:|---:|
| Right / wrong / unsure, as graded (55) | 52 / 3 / 0 | 50 / 5 / 0 |
| Right / wrong / unsure, read by hand (55) | 52 / 3 / 0 | 55 / 0 / 0 |
| First visit (10), mean / p90 | 19.8 s / 27.9 s, $0.151 | 26.0 s / 31.5 s, $0.230 |
| Repeats (40), mean / p90 | 6.6 s / 11.5 s, $0.125 | 24.2 s / 31.9 s, $0.913 |
| - exact (10) | 4.6 s | 25.6 s |
| - same shape (10) | 6.4 s | 27.0 s |
| - reworded (10) | 7.5 s | 24.2 s |
| - casual (10) | 7.7 s | 20.0 s |
| Related tasks (5), mean | 12.8 s | 24.1 s |
| All, mean / p90 | 9.5 s / 17.7 s, $0.33 in total | 24.5 s / 31.9 s, $1.25 in total |

| Bar | Result |
|---|---|
| At least 95% as many right | passed as graded (52 against 50); **missed when read by hand** (52 against 55, 94.5%) |
| First visits within 1.25x of its time | passed: 0.76x |
| First visits within 1.2x of its cost | passed: 0.66x |
| Repeats at least 3x faster | passed: 3.68x (set 20: 2.4x) |
| Repeats at least 3x cheaper | passed: 7.28x |

- **Three Compass answers were really wrong, all on one hotel page**, from saved steps, with no warning: it gave the price of the first room for three other rooms. The room was named in no step, only in the card the price stands in, and the saved reading ("a line that ends in /Per Night") fits every card. Fixed after the run: such an answer is now read from the card of what the task names, and a line that several things on the page have is no longer taken as proof.
- **Browser Use's 5 "wrong" answers are right.** The frozen grader refuses an answer to a number question of more than 200 characters, and these were longer.
- **The slow repeats** came from two sites: museum cards whose names start with "The", and a recipe page that runs all its nutrition facts together in one line. Both kinds are fixed after the run, in general terms.
- Sets 20 and 21 use different sites, so only their multiples of Browser Use can be compared.

## Set 20: a baseline, repeats 2.4x faster

[Preregistered](PREREGISTRATION_v20.md), 59 pairs on 10 new sites, run once per arm on `main` as it stood at `8af1de6c` (`results/blind20_r1_*`, bars in `results/blind20_compare.json`). It was run to find what is slow, before fixing it. Half of its repeats are worded differently from the first visit (set 19: 7 of 63), which is closer to real use and harder.

| | Compass | Browser Use |
|---|---:|---:|
| Right / wrong / unsure, as graded | 52 / 2 / 5 | 44 / 12 / 3 |
| Right / wrong / unsure, read by hand | 53 / 1 / 5 | 56 / 0 / 3 |
| First visit (11), mean / p90 | 14.5 s / 24.0 s, $0.191 | 23.9 s / 42.4 s, $0.258 |
| Repeats (44), mean / p90 | 10.9 s / 21.8 s, $0.398 | 25.9 s / 37.0 s, $1.030 |
| - exact (11) | 6.3 s | 24.9 s |
| - same shape (11) | 9.8 s | 26.7 s |
| - reworded (11) | 12.4 s | 27.0 s |
| - casual (11) | 15.2 s | 24.9 s |
| Related tasks (4), mean | 14.6 s | 20.9 s |
| All, mean / p90 | 11.9 s / 23.3 s, $0.67 in total | 25.2 s / 38.4 s, $1.34 in total |

**The bar "repeats at least 3x faster" failed** (2.4x). Repeats were 2.6x cheaper over all 59 pairs, and 3.04x cheaper by the preregistered rule, which leaves out the 8 pairs where a site refused one tool.

- **The frozen grader marked 13 right answers as wrong, 12 of them Browser Use's.** It does not know that "1 August 1940" is "1 Aug 1940", that "$2,165.94" is 2165.94, or that "sci-fi" is "scifi". One expected answer was also typed wrongly at freeze time ("Michel Bulgak" for "Michel Bulgakòv", which both tools gave). The rows are published as graded; the second line of the table is a reading by hand.
- **One Compass answer was really wrong:** the compound interest of year 6 for a sum over 10 years, from saved steps, with no warning. The answer had been learned by its place in a table instead of by the label above it.
- **Compass could not do GSMArena at all** (5 unsure): the site showed it a human check. Browser Use got through on all five. Compass does not work round such checks.
- Browser Use's 3 unsure answers are Companies House returning "502 Bad Gateway" to it.
- **Repeats.** 15 of the 44 needed no model call: 3.7 s. The other 29 took most of the time, for reasons that have little to do with the sites: links not found again because the text beside them had changed, blank pages shown to the model between two views, waits for tracking requests, and a model call to match each new wording.

### The ten tasks without an answer

In sets 20 and 21 two sites (GSMArena and NutritionValue.org, 5 tasks each) asked Compass whether it was a person, and Compass stopped. **Browser Use did all ten, with an ordinary browser setup**: Chrome's current headless mode (`--headless=new`), with images, fonts and WebSockets loading as usual. It used nothing that solves or gets round a check. So these ten are a real gap for Compass. Leaving them out, as the rule for set 21 does, flatters it.

What Compass does differently: it uses Playwright's older, smaller headless browser, and on pages it only reads it loads no images or fonts and opens no WebSockets, which is part of why it is fast. Loading images costs about 0.03 s a page and the current headless mode about 0.1 s, on ten ordinary sites (medians of three visits each), so these settings save less time than we thought. We have not tested which of these made the difference, and we do not try settings out against a site's check. Compass will still not disguise itself or answer a check.

## Set 19: every bar passed, two wrong answers on repeats

[Preregistered](PREREGISTRATION_v19.md), 90 pairs on 21 new sites, run once per arm at commit `eadeacad` (`results/blind19_r1_*`, bars in `results/blind19_compare.json`). Nothing is excluded: 21 first visits, 63 repeats and 6 related tasks. The bars are those of set 18, which were relaxed before that set was built: accuracy within 5% instead of "at least as many right and no more wrong", and a limit on first-visit cost instead of "cheaper in total".

| | Compass | Browser Use |
|---|---:|---:|
| Right / wrong / unsure | 88 / 2 / 0 | 90 / 0 / 0 |
| First visit (21), mean / p90 | 10.1 s / 13.1 s, $0.279 | 17.0 s / 22.4 s, $0.330 |
| Repeats (63), mean / p90 | 4.4 s / 9.2 s, $0.117 | 16.8 s / 21.3 s, $1.156 |
| Related tasks (6), mean / p90 | 10.6 s / 13.7 s | 17.9 s / 21.0 s |
| All, mean / p90 | 6.1 s / 12.3 s, $0.45 in total | 16.9 s / 22.2 s, $1.58 in total |

| Bar | Result |
|---|---|
| At least 95% as many right | passed: 88 against 90 (97.8%) |
| First visits within 1.25x of its time | passed: 0.59x |
| First visits within 1.2x of its cost | passed: 0.85x |
| Repeats at least 3x faster | passed: 3.83x |
| Repeats at least 3x cheaper | passed: 9.91x |

**Under the earlier accuracy bar this set would have failed** (two fewer right, two more wrong). It is the first of eight sets (12 to 19) to pass every bar of its day; sets 12 to 17 were held to the stricter accuracy bar.

- **Both wrong answers came from saved steps, with no model call and no warning.** State Symbols USA prints each label under its value ("California Gull", then "State Bird"). Compass learned the bird of Utah by its place in the list. The lists of Ohio and Texas start with other symbols, so the same place held "The Adena Pipe" and "Commemorative Air Force". This is a fault in Compass, not in the site or the task.
- **Repeats.** 46 of the 63 needed no model call: 2.6 s against 16.5 s, 6.3x faster (the two wrong ones are among them). The other 17 took 9.1 s against 17.3 s. All 21 exact repeats ran without the model and were right.
- **Repeats that called the model:** a name written another way round ("Mannock, Edward"), a list page or decade that differs per value (Cat Breeds List, Filmsite), an answer or button not found again on another page (Gemdat, the Baldur's Gate 3 wiki, Songfacts, opera-arias.com), and five of the reworded tasks on other sites, which the model matched or solved again.

## Set 18: every bar but one, repeats 2.6x faster

[Preregistered](PREREGISTRATION_v18.md), 94 pairs on 22 new sites, run once per arm at commit `5f354326` (`results/blind18_r1_*`, bars in `results/blind18_compare.json`). Nothing is excluded: 22 first visits, 66 repeats and 6 related tasks. **The bars were relaxed before this set was built:** accuracy within 5% instead of "at least as many right and no more wrong", and a limit on first-visit cost instead of "cheaper in total".

| | Compass | Browser Use |
|---|---:|---:|
| Right / wrong / unsure, as graded | 90 / 0 / 4 | 91 / 3 / 0 |
| First visit (22), mean / p90 | 12.9 s / 18.1 s, $0.397 | 19.0 s / 23.5 s, $0.398 |
| Repeats (66), mean / p90 | 6.5 s / 11.3 s, $0.237 | 16.9 s / 22.4 s, $1.153 |
| Related tasks (6), mean / p90 | 9.1 s / 10.5 s | 21.6 s / 25.1 s |
| All, mean / p90 | 8.2 s / 15.7 s, $0.68 in total | 17.7 s / 23.4 s, $1.67 in total |

| Bar | Result |
|---|---|
| At least 95% as many right | passed: 90 against 91 |
| First visits within 1.25x of its time | passed: 0.68x |
| First visits within 1.2x of its cost | passed: 1.00x |
| Repeats at least 3x faster | **failed:** 2.58x |
| Repeats at least 3x cheaper | passed: 4.87x |

Under the earlier accuracy bar this set would have failed too (one fewer right).

**Read by hand, one of Browser Use's three wrong answers was right.** It gave the triangle's area, 60, in 215 characters, and the frozen grader takes a number only from an answer of up to 200. The other two are wrong: an orbit of 305 years where the page says 309.88, and an edit distance of 6 where the tool says 5. By hand it is 90 right against 92, which passes the accuracy bar too.

- **The four without an answer** are all Paper Sizes. Compass opened the right page and tried to finish with an answer, but its own check refused it three times, about 30 s a task.
- **Why repeats missed 3x.** 47 of the 66 needed no model call: 4.3 s against 17.6 s, 4.1x faster. The other 19 took 12.1 s against 15.1 s. Paper Sizes alone accounts for the miss: the other 63 repeats are 3.15x faster. That figure is an explanation, not a result.
- **Other repeats that called the model:** the answer's place was not found again for another planet or country (Space Facts, Country Facts), the Bestiary writes names another way round ("LION, NEMEAN"), and two tables read on the first page without a step (Constellation Guide, 365Chess) are read by the model each time.

## Set 17: no wrong answers and cheaper, but repeats only 2.4x faster

[Preregistered](PREREGISTRATION_v17.md), 94 pairs on 22 new sites, at commit `4759129f` (`results/blind17_r1_*`, bars in `results/blind17_compare.json`). 5 pairs are excluded as `compare.py` applies the preregistered rule: All Acronyms (3) refused Browser Use; Rosetta Code (1) and Metal Archives (1) refused Compass. That leaves 89: 21 first visits, 63 repeats and 5 related tasks.

**The run was interrupted.** Compass finished all its tasks at 12:23. The PC then crashed (a Windows bugcheck, 0x133) while Browser Use had recorded 9. Those 9 rows are kept in `results/blind17_r1_browser_use_1219_122305` and not used: its browser was already timing out. Browser Use was run again in full from the same commit at 13:30. Compass was not run again. The two arms are therefore over an hour apart, not minutes as in other sets.

| | Compass | Browser Use |
|---|---:|---:|
| Right / wrong / unsure, as graded | 86 / 0 / 3 | 87 / 1 / 1 |
| First visit (21), mean / p90 | 14.7 s / 23.2 s | 16.1 s / 21.2 s |
| Repeats (63), mean / p90 | 6.8 s / 15.4 s | 16.6 s / 24.5 s |
| Related tasks (5), mean / p90 | 6.8 s / 7.5 s | 15.1 s / 15.1 s |
| All, mean / p90 | 8.7 s / 18.2 s, $0.88 in total | 16.4 s / 24.8 s, $1.68 in total |

| Bar | Result |
|---|---|
| At least as many right, no more wrong | **failed:** 86 and 0 against 87 and 1 |
| First visits within 1.25x of its time | passed: 0.92x |
| Repeats at least 3x faster | **failed:** 2.44x |
| Cheaper in total, repeats at least 3x cheaper | passed: 1.9x and 3.47x |

**Read by hand, Browser Use gave no wrong answer.** Its one "wrong" is the right life span written with a long dash, which the frozen grader does not take for a hyphen.

- **The three without an answer** are all Rosetta Code, which showed Compass "Just a moment..." on all 4 tasks. `compare.py` knew that as a human check on only one of the four. With all four excluded, as the rule means, it is 86 right and 0 wrong against 84 right, 1 wrong and 1 unsure, and repeats are 2.55x faster: the speed bar fails either way. Browser Use got through on Rosetta Code, so that exclusion favours Compass. With nothing excluded both have 89 of 94 right.
- **The slow repeats.** 41 of the 63 needed no model call. 7 of the 22 kinds of task needed the model again for other values: a link in a closed part of a menu (Stadium Guide, NationalAnthems.info), a card whose words run on ("Betta splendensSiamese Fighting Fish"), a suggestion that says the town after the code (Zip-Codes.com), a letter in a longer name ("M Index", Webmineral), and a currency code in the middle of a line (World Statesmen).
- **The slope calculator** was handed over to Browser Use on all 4 tasks. Compass read the right result, but its proof named the box by the words beside it, and the page text named it by an internal id.

All but the currency code are fixed after the run (tests in `tests/test_compass_actions.py`), and measured on the next set only. `compare.py` now also knows "Just a moment" and "verification page" as a human check, for both arms; the numbers above were made before that.

**Live pass after the fixes (tuning data, not a result).** Compass alone on the retired sets 14 to 17 at `9e6b16c3`, 405 tasks: 394 right, 0 wrong, 11 unsure. Set 17: 88 of 94; set 16: 89 of 94; set 15: 102 of 102; set 14: 115 of 115. Nine of the 11 are Cloudflare checks (Rosetta Code 4, UESP 5). The other two are Metal Archives, which gave a nearly empty page twice; a check is likely there too, but not confirmed. The later changes on `compass/leaner-pages` (`2e1e8193`) have passed the offline tests only.

## Set 16: repeats over 3x, but one wrong answer and one prompt that cost $1.36

[Preregistered](PREREGISTRATION_v16.md), 94 pairs on 22 new sites. Run once per arm at commit `32298a3c` (`results/blind16_r1_*`, bars in `results/blind16_compare.json`). The 5 pairs on UESP, the Elder Scrolls wiki, are excluded under the preregistered rule, because its search showed Compass a human check. That leaves 89: 21 first visits, 63 repeats and 5 related tasks.

| | Compass | Browser Use |
|---|---:|---:|
| Right / wrong / unsure, as graded | 88 / 1 / 0 | 89 / 0 / 0 |
| First visit (21), mean / p90 | 11.7 s / 17.1 s | 17.5 s / 22.3 s |
| Repeats (63), mean / p90 | 5.2 s / 9.9 s | 17.6 s / 25.3 s |
| Related tasks (5), mean / p90 | 9.7 s / 12.9 s | 18.6 s / 22.3 s |
| All, mean / p90 | 7.0 s / 13.1 s, $1.89 in total | 17.6 s / 25.7 s, $1.75 in total |

| Bar | Result |
|---|---|
| At least as many right, no more wrong | **failed:** 88 and 1 against 89 and 0 |
| First visits within 1.25x of its time | passed: 0.67x |
| Repeats at least 3x faster | passed: 3.35x |
| Cheaper in total, repeats at least 3x cheaper | **failed:** 0.93x and 0.85x |

**The exclusion favours Compass.** Browser Use answered all five UESP tasks; only Compass was stopped there. Counting them, it is 88 right, 1 wrong and 5 unsure for Compass against 94 right for Browser Use.

- **The wrong answer** is on First Nature. A page says "Order: Agaricales - Family: Amanitaceae" with only the family as a link. Compass remembered "the link in that line"; for the next mushroom the order is a link too, and it gave the order.
- **The cost** is one model call. Classic FM showed an advert in a frame whose name is the whole advert, and Compass wrote that name beside every element of the frame: 338,908 tokens, $1.35. Without that one task the total would have been 3.3x cheaper and repeats 12x cheaper.
- 48 of the 63 repeats needed no model call.

Both faults are fixed after the run (tests in `tests/test_compass_actions.py`), and measured on the next set only.

## Set 15: most right, but two wrong answers and repeats under 3x

[Preregistered](PREREGISTRATION_v15.md), 102 pairs on 24 new sites. Run once per arm at commit `d426eea4` (`results/blind15_r1_*`, bars in `results/blind15_compare.json`). 8 pairs are excluded under the preregistered rule: ScummVM's wiki (1), ChemSpider (4) and Merriam-Webster (3) refused Browser Use. That leaves 94: 22 first visits, 66 repeats and 6 related tasks.

| | Compass | Browser Use |
|---|---:|---:|
| Right / wrong / unsure, as graded | 92 / 2 / 0 | 91 / 3 / 0 |
| First visit (22), mean / p90 | 12.1 s / 17.0 s | 19.3 s / 25.5 s |
| Repeats (66), mean / p90 | 7.7 s / 12.3 s | 19.1 s / 25.0 s |
| Related tasks (6), mean / p90 | 8.3 s / 10.4 s | 35.4 s / 34.8 s |
| All, mean / p90 | 8.8 s / 14.0 s, $0.56 in total | 20.2 s / 26.0 s, $1.71 in total |

| Bar | Result |
|---|---|
| At least as many right, no more wrong | passed as graded: 92 and 2 against 91 and 3 |
| First visits within 1.25x of its time | passed: 0.63x |
| Repeats at least 3x faster | **failed:** 2.47x |
| Cheaper in total, repeats at least 3x cheaper | passed: 3.1x and 6.3x |

**Read by hand, Browser Use gave no wrong answer.** Two of its three are the right calling code in a reply a few characters over the grader's limit of 200. The third says that Merriam-Webster's check blocked it, which the rule leaves in only because that run did not end as unsure. Compass's two wrong answers are really wrong, so the accuracy bar was passed by the letter only.

- **The two wrong answers** are on the League of Legends wiki. "Burst" is Ahri's class and also one of her tags. Compass remembered the place of the tag and read the tag there for the next two champions.
- **Repeats:** one took 133 s. A page drew its Search button again just after Compass had found it, and the browser driver waited 30 s for the old one before Browser Use took over. Without that task repeats would have been about 3.3x faster. Twelve others needed the model again: addresses in capitals, links that go on with another name, values the model had not marked as such.

All of this is fixed after the run (tests in `tests/test_compass_actions.py`), and measured on the next set only.

## Set 14: nothing wrong and over 3x on repeats, but four tasks without an answer

[Preregistered](PREREGISTRATION_v14.md), 115 pairs on 26 new sites. Run once per arm at commit `450de59b` (`results/blind14_r1_*`, bars in `results/blind14_compare.json`). 13 pairs are excluded under the preregistered rule (a site was down or refused one of the tools): 12 where DistroWatch, StrategyWiki or Difford's Guide refused Browser Use, and 1 where winget.run answered Compass with an error. That leaves 102: 22 first visits, 70 repeats and 10 related tasks.

| | Compass | Browser Use |
|---|---:|---:|
| Right / wrong / unsure, as graded | 98 / 0 / 4 | 100 / 2 / 0 |
| First visit (22), mean / p90 | 12.1 s / 16.6 s, $1.91 per 100 | 19.5 s / 23.0 s, $2.09 per 100 |
| Repeats (70), mean / p90 | 6.0 s / 9.4 s, $0.25 per 100 | 19.4 s / 25.7 s, $2.03 per 100 |
| Related tasks (10), mean / p90 | 13.9 s / 18.0 s, $1.35 per 100 | 19.5 s / 23.4 s, $2.19 per 100 |
| All, mean / p90 | 8.1 s / 16.0 s, $0.73 in total | 19.5 s / 25.0 s, $2.10 in total |

| Bar | Result |
|---|---|
| At least as many right, no more wrong | **failed:** 98 right against 100 |
| First visits within 1.25x of its time | passed: 0.62x |
| Repeats at least 3x faster | passed: 3.22x |
| Cheaper in total, repeats at least 3x cheaper | passed: 2.9x and 8.1x |

**Read by hand, Browser Use has 102 of 102 right.** Its two "wrong" answers give the right code, USH. The frozen grader looks at the first place the letters stand, which is inside "Ushuaia".

**Without the exclusions every bar would have passed** (110 right and 0 wrong against 101 and 2), only because three sites refused Browser Use. That is not a pass. `compare.py` did not see those refusals by itself; it now looks for them in the answer of a run that ended unsure. Applied to set 13, the same rule leaves 109 pairs: its accuracy bar still fails, and its repeats are 3.15x faster instead of 2.99x.

All four tasks Compass could not answer are on Serebii, for two reasons of the same kind:

- The model was shown the first 160 controls of a page. The lists to choose from come after 400 menu links, and scrolling did not change what was shown.
- It was shown the first 5,000 characters of text. The answer stands 29,000 characters down.

The fixes, each with a test that fails without it: on a page with too many controls, inputs and lists come first, then what the task names, then what is on the screen; from a long page the lines that speak of the task are shown too, and what a scroll brought up. The fixes are measured on the next set, not here.

## Set 13: three wrong answers, and repeats just under 3x

[Preregistered](PREREGISTRATION_v13.md), 121 pairs on 28 new sites: 28 first visits, 84 repeats and 9 related tasks. Run once per arm at commit `b5d14c21` (`results/blind13_r1_*`, bars in `results/blind13_compare.json`).

| | Compass | Browser Use |
|---|---:|---:|
| Right / wrong / unsure | 118 / 3 / 0 | 108 / 0 / 13 |
| First visit (28), mean / p90 | 11.5 s / 18.6 s, $1.43 per 100 | 17.0 s / 20.3 s, $1.56 per 100 |
| Repeats (84), mean / p90 | 5.3 s / 10.8 s, $0.15 per 100 | 15.7 s / 20.8 s, $1.49 per 100 |
| Related tasks (9), mean / p90 | 8.3 s / 9.9 s, $0.67 per 100 | 16.4 s / 18.8 s, $1.75 per 100 |
| All, mean / p90 | 6.9 s / 15.7 s, $0.59 in total | 16.1 s / 20.8 s, $1.85 in total |

| Bar | Result |
|---|---|
| At least as many right, no more wrong | **failed:** more right, but 3 wrong against 0 |
| First visits within 1.25x of its time | passed: 0.68x |
| Repeats at least 3x faster | **failed:** 2.99x |
| Cheaper in total, repeats at least 3x cheaper | passed: 3.1x and 9.9x |

**The count of right answers flatters Compass.** All 13 unsure answers of Browser Use are from three sites that refused it (the Team Fortress wiki, the key code page, CountryReports). On the other 25 sites Browser Use has 108 of 108 right and Compass 105 of 108. Leaving those sites out also takes out some of Browser Use's quickest runs (a refusal is fast): repeats there are 3.2x faster.

All three wrong answers were given on repeats, from saved steps, without the model:

- **JPetStore:** the price was read from the place it had stood in, the first row, though the task named a thing in the second.
- **RSC periodic table:** the saved address `/element/76/osmium` was used as `/element/76/Tungsten`. The site goes by the number, so it showed osmium.
- **httpstatuses.io:** "409 Conflict" was saved as "a number, then the answer", which also fits the line "4×× Client Error".

The fixes, each with a test that fails without it: a place in a table is never read when only the row's name tells one answer from another; an address with a number next to the task's word is kept for that one thing; a page that does not name what was asked is not read; the task's own values must stand in the line as they are; facts are found by their label ("Rarity") wherever they stand. The fixes are measured on the next set, not here.

## Set 12: fast and cheap enough, but two wrong answers

[Preregistered](PREREGISTRATION_v12.md), 130 pairs on 30 new sites: 30 first visits, 90 repeats and 10 related tasks (a different question on a site seen earlier in the run). Run once per arm at commit `5e12dc87` (`results/blind12_r1_*`, bars in `results/blind12_compare.json`).

| | Compass | Browser Use |
|---|---:|---:|
| Right / wrong / unsure, as graded | 121 / 6 / 3 | 121 / 5 / 4 |
| First visit (30), mean / p90 | 11.6 s / 16.9 s, $1.40 per 100 | 19.2 s / 26.5 s, $1.72 per 100 |
| Repeats (90), mean / p90 | 5.8 s / 11.7 s, $0.32 per 100 | 18.2 s / 24.9 s, $1.72 per 100 |
| Related tasks (10), mean / p90 | 11.8 s / 17.4 s, $1.05 per 100 | 19.1 s / 23.1 s, $1.80 per 100 |
| All, mean / p90 | 7.6 s / 15.9 s, $0.81 in total | 18.5 s / 26.4 s, $2.24 in total |

| Bar | Result |
|---|---|
| At least as many right, no more wrong | **failed:** as many right, but 6 wrong against 5 |
| First visits within 1.25x of its time | passed: 0.60x |
| Repeats at least 3x faster | passed: 3.11x |
| Cheaper in total, repeats at least 3x cheaper | passed: 2.8x and 5.5x |

**Read by hand, the gap is wider than the grade says.** The grader counts "October 1st" as wrong where "October 1" was expected, and answers over 300 characters as wrong. Without those, Compass has 125 right, **2 wrong** and 3 unsure; Browser Use has 126 right, **0 wrong** and 4 unsure (one shop refused it with a 403). The grader is frozen, so the table above stands.

- **2 wrong (SSA baby names):** the route learned from the table row "1 James Linda" and let the number vary, so for 1975 it read "4 James Melissa". This fault was also in 1.1.2.
- **2 unsure (airport codes):** the page names a map widget of its own `Map`, after which the browser driver could return nothing from it.
- **1 unsure (Spree):** the search dialog came after the 160 controls Compass lists, so the model never saw its box.

All three are fixed after this run, each with a test, along with consent walls inside a shadow root, which cost about 6 s each on two sites. The fixes are measured on the next set, not here.

## Set 11: the main result for 1.1.2

[Preregistered](PREREGISTRATION_v11.md), 120 pairs: 30 new kinds of task on 30 sites new to both arms, so 30 first visits and 90 repeats. Run once per arm, code unchanged between freeze and release (`results/blind11_r1_*`, bars in `results/blind11_compare.json`).

| | Compass | Browser Use |
|---|---:|---:|
| Right / wrong / unsure | 115 / 0 / 5 | 119 / 1 / 0 |
| First visit (30), mean / p90 | 17.5 s / 24.9 s, $1.49 per 100 | 16.0 s / 20.4 s, $1.64 per 100 |
| Repeats (90), mean / p90 | 9.9 s / 16.7 s, $0.32 per 100 | 16.5 s / 22.6 s, $1.76 per 100 |
| Same task again (30), mean | 5.8 s | 16.8 s |
| Same kind, other values or words (60), mean | 12.0 s | 16.3 s |
| Repeats finished on saved steps alone (53), mean | 4.4 s, no model cost | 16.6 s |
| All, mean / p90 | 11.8 s / 23.4 s, $0.73 in total | 16.4 s / 22.4 s, $2.07 in total |

| Bar | Result |
|---|---|
| At least as many right, no more wrong | **failed:** 115 right against 119 (0 wrong against 1) |
| First visits within 1.25x of its time | passed: 1.10x |
| Repeats at least 3x faster | **failed:** 1.66x |
| Cheaper in total | passed: 2.8x |
| Repeats at least 3x cheaper | passed: 5.5x |

Browser Use's one "wrong" answer is only wrong by the marking fixed beforehand: it wrote "2 tablespoons" where the page and the key say "2 tbsp". Read for meaning, it got all 120. `compare.py` also reports "strictly more accurate" as true because Compass has fewer wrong answers; with 4 fewer right, we don't claim that.

**The 5 tasks Compass left unanswered, all its own fault:**

- base64encode.org (4): it typed the text and pressed Encode, and the result appeared. The result is the content of a read-only text box, and Compass only accepts page text as proof of an answer, so it gave up after about 35 s each time.
- Brickset (1): the click on the search button hung for 122 s and used up the 180 s limit. A single click needs its own limit. Without this one task, repeats average 8.0 s.

**Why 36 of 90 repeats called the model:**

- 11: a step worked but the check on it said nothing had changed as expected (`no_change`): the sentence or address that appears holds something specific to the first task.
- 8: the model matched a reworded or differently shaped task to saved steps, then the steps ran alone. Intended.
- 7: no saved steps were used and the task was worked out again (pet store 2, TheMealDB 2, accordion 2, to-do list 1).
- 5: the saved button, link or box was not found (`target_missing`).
- 3: Base64, above. 2: the saved place for the answer was empty.

First visits: QA Brains took 67 s, though its steps and model calls add up to about 18 s. The trace doesn't show where the other 49 s went, which is itself a gap in the traces.

## Set 10: after 1.1.1, released in 1.1.2

[Preregistered](PREREGISTRATION_v10.md), 28 pairs on 7 sites new to both arms. It tests the changes made against the three biggest losses in the first nine sets. It is kept apart from the nine above, which describe 1.1.1 (`results/next10_*`).

| | Compass | Browser Use |
|---|---:|---:|
| Right / wrong / unsure | 28 / 0 / 0 | 27 / 0 / 1 |
| First visit (7), mean | 10.8 s, $1.51 per 100 | 20.1 s, $1.33 per 100 |
| Repeats (21), mean | 5.4 s, $0.48 per 100 | 18.9 s, $1.31 per 100 |
| All, mean / p90 | 6.8 s / 11.8 s | 19.2 s / 23.1 s |

**Five of six bars passed; one failed:** repeats were 3.5x faster but 2.7x cheaper, not 3x. First visits cost 14% more than Browser Use's. Browser Use's one unsure answer was the site's fault (Juice Shop showed "Application error"), so the two are level on accuracy. No run got stuck or was handed over. With 28 tasks on 7 sites this is a small sample, and p90 here is the sample's nearest rank.

What still called the model, 8 of 21 repeats:

- Wikipedia (3): the search button could not be told apart from another one, so the steps were never saved.
- BlazeDemo (2): the airline only picks the row the answer is in, and the route has a click with no task value behind it, so it is not trusted for another airline. That caution is deliberate.
- Automation Test Store (2): a search that finds one product opens it, and its address holds that product's number, so the check failed for another product.
- TodoMVC (1): a reworded task with two items instead of three.

11 of the 15 runs the model drove ended with a call only to confirm (35 s, 18% of all Compass time): the answer's words could not be guessed before the page opened. That loss is the least improved.

**Practice numbers, not a result** (the nine retired sets, 161 tasks, code of 1.1.1 against this): right 160 to 161, wrong 1 to 0, model calls on repeats 81 to 24, cost $0.82 to $0.36, mean 7.4 s to 6.2 s (6.7 s to 6.1 s without one task whose demo shop was asleep in the first run). The gain there is in model calls and cost more than in time.

Run a set: `python benchmarks/actions_v1/run.py <label> --set blind --arm compass|browser_use --tasks benchmarks/actions_v1/tasks_v9.json`; compare: `python benchmarks/actions_v1/compare.py "<compass results glob>" "<browser_use results glob>"`.
