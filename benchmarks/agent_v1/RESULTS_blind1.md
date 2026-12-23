# Agent benchmark, blind set 1: result (23 December 2026)

The rules were written down before the run: [PREREG_blind1.md](PREREG_blind1.md). An agent (`gpt-6.2-sol`, low effort) did the same 60 tasks on 12 websites that Compass was not worked on with, once with Compass (`25783ddf`) and once with Playwright MCP `0.0.84`.

**At least as accurate as Playwright MCP: 59 right against 56, a difference that chance can explain. Compass missed the targets for cost, and most tasks took longer.**

| | Compass | Playwright MCP |
|---|---|---|
| Right | **59 of 60** | 56 of 60 |
| Wrong | **0** | 4 |
| No answer | 1 | 0 |
| Cost per task: mean / median / p90 | $0.0167 / 0.0142 / 0.0272 | **$0.0096 / 0.0070 / 0.0182** |
| Seconds per task: mean / median / p90 | 13.1 / 11.9 / 21.9 | 13.9 / **8.1** / 18.8 |
| First visits (12): cost, seconds (means) | $0.0172, 13.9 | $0.0143, 17.4 |
| Repeats (48): cost, seconds (means) | $0.0166, 12.9 | $0.0084, 13.0 |

| Kind of repeat (12 each) | Compass: right, cost, median s | Playwright MCP: right, cost, median s |
|---|---|---|
| Same words, other values | 12, $0.0170, 11.0 | 11, $0.0080, 6.3 |
| Other words | 12, $0.0142, 13.2 | 12, $0.0084, 8.5 |
| Casual words | 11, $0.0180, 12.1 | 11, $0.0092, 6.6 |
| Another question about the same | 12, $0.0173, 9.8 | 10, $0.0081, 8.1 |

**Targets**
1. At least 95% as many right answers: met (59 to 56).
2. Repeats cheaper and faster than with Playwright MCP: **missed**. They cost twice as much. The mean time is the same only because of two very slow Playwright tasks (250 s and 78 s); the median is 4 seconds longer.
3. First visits at most 1.2 times the cost and time: met for the mean time; **missed for cost**, by a hair for the mean (1.202 times) and clearly for the median (1.8 times).

**Why.** Compass earns its keep when a repeat follows a saved route. Here that happened in 5 of 48 repeats, so nearly every task was done afresh, with longer pages and longer tool descriptions than Playwright's. On the sets it was developed with, about half of the repeats did.

**Every answer that was not right**
| Task | Arm | Answer | Cause |
|---|---|---|---|
| f12_place_data_04 | Compass | none | The runner: two threads wrote the file that counts the spending at the same moment. The task never began. Not Compass, and not run again |
| f6_gear_chart_02, _04 | Playwright MCP | 53.4 for 52.8, 62.3 for 61.6 | The model worked it out itself without the site's calculator |
| f6_gear_chart_05 | Playwright MCP | 16.8 for 16.6 | The same, after it lost the page behind a pop-up |
| f8_food_mineral_05 | Playwright MCP | 1.632 for 1.63 | The model answered from memory; the site shows 1.63 |

Four of Playwright's answers (f8_02 to _05) were given without opening the site at all. Three of them were right.

**One more fault, seen in the logs.** In f2_auto_loan_03 a saved route without gaps gave Compass's agent the payment for another loan, marked as verified, although the agent had passed nine values. The agent saw that and did the task afresh, so the final answer was right. It is still a wrong answer from Compass and is being fixed.

No task was left out. Nothing was run again. Spent: $0.99 and $0.58.

**Corrections, 23 December 2026**, after an independent audit: this file first said "Compass was more accurate" and called the target for the mean cost of first visits met. timeanddate.com and geonames.org were in older task sets of this repository, made before this server existed.
