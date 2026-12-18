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

Across all six: Compass 126 of 128 right (2 wrong, both in set 3), Browser Use 126 of 128 (2 unsure). Accuracy at least Browser Use's held on every set but set 3; first visits within 1.25x and a lower total cost held on every set. Repeats 3x faster held only on set 3; pooled, repeats were 2.1x faster and 2.9x cheaper. Exactly repeated tasks were 2.5 to 7.3 times faster; tasks of the same shape with other values on a site seen once were 1.2 to 3.7 times faster (under 2.5 on five of six sets), because each new site brought a case the saved steps did not yet cover and the run fell back to the model from that step.

Run a set: `python benchmarks/actions_v1/run.py <label> --set blind --arm compass|browser_use --tasks benchmarks/actions_v1/tasks_v6.json`; compare: `python benchmarks/actions_v1/compare.py "<compass results glob>" "<browser_use results glob>"`.
