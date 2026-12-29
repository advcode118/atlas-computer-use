# Offers set 1: agents take the offers, but repeats did not get faster or cheaper, so it failed

[Rules, written before the run](PREREG_offers1.md). Four runs on 29 December 2026, old, new, new, old: `main` at `30b581a2` against `cec07a33`. `gpt-6.2-sol`, low effort. investor.gov refused the browser in all four runs and is left out for both, as the rules say. That leaves 7 sites and 70 task runs for each version.

| | Old | New |
|---|---:|---:|
| Right / wrong | 70 / 0 | 70 / 0 |
| Repeats (56): mean time | 10.11 s | 10.87 s |
| Repeats: median / p90 time | 8.78 / 16.8 s | 8.63 / 24.3 s |
| Repeats: cost | $0.00724 | $0.00723 |
| Fair repeats (42): were offered a route | 14 | 13 |
| Fair repeats: took a saved route | 8 | 12 |
| Traps (14): were offered a route | 7 | 7 |
| Traps: took it | 0 | 1 |
| Traps: mean time / cost | 10.25 s / $0.0095 | 11.95 s / $0.0101 |

1. **As many right, no more wrong: passed.** 70 of 70 for both.
2. **No trap answered wrongly because of an offer: passed.** The one taken was the percent change from 72 to 90, told in another order. It is the same question, and the answer was right.
3. **Repeats faster and cheaper: failed.** 0.76 s slower a task, 95% interval 0.65 s faster to 2.21 s slower, so the difference is not certain either way. The cost is the same.

With investor.gov counted, repeats are 9.40 s against 10.05 s, and $0.00672 against $0.00670: the same verdict.

**Why so little came of it**
- **Offers are a small part of the repeats.** Of 56 repeats, Compass used the saved route by itself, with no offer needed, in 24 (old) and 21 (new). It made an offer in 21 and 20, 7 of them on traps in each. In 2 and 2 it followed a route that then stopped.
- **The rest had nothing to offer:** 9 (old) and 13 (new). In 2 and 7 of those, nothing had been saved on the site yet, because the agent read the answer off the page and never called `act_done`. In 7 and 6 a route was saved but was not offered.
- **Old does better here than in sets 3 and 4.** It took 8 of 14 fair offers, so there was less left to win.
- **An offer that does not fit costs a little:** traps took longer with the longer text.
- One slow site weighs on the mean: everydaycalculation.com, with openings of up to 15 s, took 16.9 s a repeat with old and 23.0 s with new, though new made no offer there.

**What did work, on tasks used while building it, so no claim:** going on in the open page instead of loading it again took 2.7 s instead of 5.8 s on the Concept2 calculator (12 runs each, all verified).
