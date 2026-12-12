# v9 blind results, 10 December 2026

Under the rules fixed in `atlas/eval/compass_heldout_v9/README.md`: **warm, Compass wins. Cold, it does not.**

| Arm | Pass | Passed | Wrong | Abstained | Median s | Mean s | p90 s | Total USD | USD per task |
|---|---|---|---|---|---|---|---|---|---|
| Compass | cold | 24/24 | 0 | 0 | 15.4 | 27.7 | 46.7 | 1.3783 | 0.057 |
| Playwright MCP | cold | 23/24 | 0 | 0 | 21.2 | 22.0 | 38.0 | 0.4615 | 0.019 |
| Browser Use (secondary) | cold | 24/24 | 0 | 0 | 21.9 | 22.3 | 39.8 | 0.6085 | 0.025 |
| Compass | warm | 24/24 | 0 | 0 | 0.5 | 4.5 | 3.1 | 0.0707 | 0.003 |
| Playwright MCP | warm | 24/24 | 0 | 0 | 19.5 | 21.3 | 40.5 | 0.4284 | 0.018 |
| Browser Use (secondary) | warm | 24/24 | 0 | 0 | 22.0 | 31.2 | 46.0 | 0.6042 | 0.025 |

**Correction, 10 December, 07:10.** This page first said Playwright MCP's one cold miss (CL1) gave the right answer without opening a
page the task requires. That was wrong. It opened all six pages from inside one script, and our benchmark runner records only the last
page a script opens. The score above is what the fixed rules gave and is not changed, but a fair reading is 24/24 for Playwright MCP
cold. No verdict changes.

**Frozen.** Compass is the code pilot engine at `d28f288f` (tag `v9-freeze`), frozen before the 24 tasks were picked. Suite sha256
`cea27445d44a75cbf316c58e18cbeafc0ad1aa1c134fdc83ed343d043cfbbe8f`, committed in `a686f583` before any paid run.

## Distance to the product goals

| Goal | Result | Met |
|---|---|---|
| 0 wrong answers, warm | 0 | yes |
| At most 2 abstained, warm | 0 | yes |
| More passed than both baselines | 24, 24 and 24 warm | no, all three at the ceiling |
| Warm at least 20 times faster than Playwright MCP | 41 times by median, 4.8 times by mean | by median only |
| Warm at least 20 times cheaper | 6.1 times in total; 23 of 24 tasks cost nothing | no in total |
| Cold no slower than Playwright MCP | 0.73 of its time by median, 1.26 by mean | by median only |

Cold, Compass also costs 3 times as much as Playwright MCP. Two tasks (AM3 154 s, DL1 134 s) hold its cold mean up. Warm, AM3 was
solved afresh (62 s, all of the $0.07) and DL1 took 31 s without a model call.

## How it was run

- **Model:** every call in the three ledgers is `gpt-6.1-sol`. No Luna, no Browser Use fallback, no reruns, no provider outages.
- **Order:** Compass, Playwright MCP, Browser Use, one at a time, 04:24 to 05:16. Processor load had a median of 5% and a 90th percentile of 24%.
- **Warm** is the same 24 questions, same wording, minutes later. It says nothing about reworded or new questions.
- **Ceiling:** tasks were kept only if an agent could solve them from the wording, so all arms pass nearly everything. This set cannot
  show any arm ahead on tasks passed.
- **Sealing:** the tasks were written while the engine was still changing, by agents told to keep them sealed; `authoring/parts.sha256`
  has the hashes logged as each part was finished.
- **Scoring script:** after the run, one line of `score.py` was changed to read files as bytes, because saved page text holds line
  breaks that split a row in two. No rule changed.
- **Raw rows:** saved page text is cut from the committed rows, as for v8. `score.py` gives the same output on these files.
  `raw_rows.sha256` pins the full ones.
