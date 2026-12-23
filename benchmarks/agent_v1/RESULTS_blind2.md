# Agent benchmark, blind set 2: result (23 December 2026)

The rules were written down before the run: [PREREG_blind2.md](PREREG_blind2.md). An agent (`gpt-6.2-sol`, low effort) did the same 60 tasks on 12 websites, once with Compass (`0d8733ab`) and once with Playwright MCP `0.0.84`.

**As accurate as Playwright MCP. The cost target is missed again: 1.4 times as much.** The mean time is a little shorter only because of one site: without `g3_indexation`, where Playwright MCP waited out long timeouts, it is 12.0 s for Compass and 10.5 s for Playwright MCP.

| | Compass | Playwright MCP |
|---|---|---|
| Right | **58 of 60** | 57 of 60 |
| Wrong | 2 | 3 |
| Cost per task: mean / median / p90 | $0.0133 / 0.0131 / 0.0233 | **$0.0095 / 0.0082 / 0.0197** |
| Seconds per task: mean / median / p90 | **12.4 / 10.9 / 19.0** | 13.6 / 11.2 / 19.4 |
| First visits (12): cost, seconds (means) | $0.0146, 14.4 | $0.0106, 15.7 |
| Repeats (48): cost, seconds (means) | $0.0130, 11.8 | $0.0092, 13.1 |

| Kind of repeat (12 each) | Compass: right, cost, median s | Playwright MCP: right, cost, median s |
|---|---|---|
| Same words, other values | 12, $0.0113, 10.9 | 12, $0.0104, 9.8 |
| Other words | 12, $0.0146, 10.3 | 11, $0.0095, 10.4 |
| Casual words | 12, $0.0118, 10.2 | 12, $0.0093, 11.9 |
| Another question about the same | 10, $0.0142, 10.5 | 10, $0.0078, 7.5 |

**Targets**
1. At least 95% as many right answers: met (58 to 57).
2. Repeats cheaper and faster than with Playwright MCP: **missed for cost** (1.41 times), met for the mean time (thanks to that one site); the median time is the same.
3. First visits at most 1.2 times the cost and time: **missed for cost** (1.38 times), met for the mean time (0.92 times); the median time is 1.17 times.

Against set 1 the cost per task went from 1.74 to 1.40 times Playwright's. The tasks are others, so this is only a hint.

**Why.** Only 10 of the 48 repeats followed a saved route, 4 of them from the first call. And Compass sends the model more that is new: about 3,800 uncached tokens a task against 2,300, in fewer turns (4.6 against 5.9).

**Every answer that was not right**
| Task | Arm | Answer | Cause |
|---|---|---|---|
| g2_tyre_05 | Compass | 64.5 for 64.3 | Compass could not click "Compare" (it timed out twice). The model then worked it out itself |
| g4_carsafety_05 | Compass | 77% for 65 | The search needed a name picked from its suggestions, which took four calls. The page it led to showed nothing yet, and the model answered without proof |
| g1_redundancy_05 | Playwright MCP | 17.0 for 16.5 | The model opened the page and then worked it out itself |
| g2_tyre_03 | Playwright MCP | 860 for 861 | The model worked it out itself after reading the wrong box |
| g2_tyre_05 | Playwright MCP | 64.5 for 64.3 | Answered from its own sums, without opening the site |

Compass marked neither of its two wrong answers as verified: the agent gave them without asking Compass to check them.

No task was left out. Nothing was run again. Spent: $0.80 and $0.57.

**Corrections, 23 December 2026**, after an independent audit of this file:
- The p90 figures were first given as $0.0234 / $0.0207 and 20.3 s / 25.1 s, by another rule than in set 1 (the 55th of 60 instead of the 54th). They now follow set 1's. The time lead of 5 seconds they showed was not real.
- "A little faster on average" now says that it rests on one site.
- The preregistration says that no task file of this repository had used these websites. That is wrong for olympedia.org (`g5_athlete`, 5 tasks), which was in an old lookup set. Without it: 53 of 55 right against 52.
- The last product commit is 4 seconds older than the preregistration, so the tasks were probably already written while the code could still change. Nothing in that commit is about these sites. From the next set on, the code is frozen before the tasks are written.
