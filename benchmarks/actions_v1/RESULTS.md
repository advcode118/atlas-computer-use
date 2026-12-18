# Compass actions: blind results

Each set was pre-registered (tasks, expected answers, grader, bars) and pinned by SHA-256 before its first run, run once per arm (Compass first, then Browser Use 1.0.12 with the same model, `gpt-6.1-sol`), and published whichever way it went. A set is retired after its run; fixes are tested on the next set, never by rerunning one. Results per run are in `results/` (`rows.jsonl`, `report.txt`, one trace per Compass run in `traces/`), and `results/blind*_compare.json` holds the bars, replay check failures and every task Compass did not get right, regraded with the frozen grader in `run.py`.

Bars: (1) at least as accurate as Browser Use, (2) first visit within 1.25x of its time, (3) repeats at least 3x faster, (4) cheaper overall and repeats at least 3x cheaper. Ratios are Browser Use over Compass (higher is better for Compass).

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

## Set 10: after 1.1.1, not released yet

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
