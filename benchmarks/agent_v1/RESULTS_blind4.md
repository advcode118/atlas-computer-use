# Agent benchmark, blind set 4: result (24 December 2026)

The rules were written down before the run: [PREREG_blind4.md](PREREG_blind4.md). An agent (`gpt-6.2-sol`, low effort) did the same 60 tasks on 12 websites that no task file here had used, once with Compass (`297420ad`, frozen before the tasks were written) and once with Playwright MCP `0.0.84`.

**With Compass 59 of 60 were right, with Playwright MCP 54. But Compass cost 1.38 times as much ($0.0086 against $0.0063 a task) and took 1.29 times as long (13.6 s against 10.5 s). The accuracy target was met. The cost and speed targets were missed, as in sets 1 to 3.**

| | Compass | Playwright MCP |
|---|---|---|
| Right | **59 of 60** | 54 of 60 |
| Wrong | **1** | 6 |
| Cost per task: mean / median / p90 | $0.0086 / $0.0076 / $0.0175 | **$0.0063 / $0.0045 / $0.0122** |
| Seconds per task: mean / median / p90 | 13.6 / 12.5 / 21.7 | **10.5 / 8.9 / 17.1** |
| First visits (12): right, cost, seconds (means) | 12, $0.0108, 15.0 | 12, **$0.0072, 12.3** |
| Repeats (48): right, cost, seconds (means) | **47**, $0.0081, 13.3 | 42, **$0.0060, 10.1** |

| Kind of repeat (12 each) | Compass: right, cost, mean s | Playwright MCP: right, cost, mean s |
|---|---|---|
| Same words, other values | 12, $0.0060, 11.7 | 11, $0.0064, 9.2 |
| Other words | 12, $0.0084, 12.9 | 10, $0.0056, 10.2 |
| Casual words | 12, $0.0080, 14.0 | 10, $0.0064, 11.7 |
| Another question about the same | 11, $0.0100, 14.6 | 11, $0.0058, 9.3 |

| Kind of site (20 tasks each) | Compass: right, cost, mean s | Playwright MCP: right, cost, mean s |
|---|---|---|
| One address away | 20, $0.0065, 10.9 | 20, $0.0046, 9.0 |
| A search of several steps | 19, $0.0087, 18.1 | 20, $0.0066, 12.5 |
| A form or calculator | 20, $0.0107, 11.9 | 14, $0.0076, 10.1 |

**Targets**
1. At least 95% as many right answers: **met** (59 to 54).
2. Repeats cheaper and faster than with Playwright MCP: **missed** (1.34x the cost, 1.32x the time).
3. First visits at most 1.2 times the cost and time: **missed** (1.50x the cost, 1.22x the time).

**Reuse.** In 13 of 48 repeats the first call answered (5) or did all the saved steps (8); in 4 more it did part of them. That is 17 of 48, against 26 of 48 in set 3. Free replays of set 3 had suggested 33: those rules had been worked on with set 3 in view, and most of that gain did not carry over to new sites.

**Where the time went.** Compass spent 7.7 s a task inside its own tools, Playwright MCP 3.7 s; the model took 5.0 s and 5.6 s. The largest piece is `act_start` when it hands the page to the agent: 57 calls of 5.0 s on average, where `browser_navigate` took 2.1 s on the same sites. That is Compass waiting for pages to come fully to rest, and it is what we work on next.

**Every answer that was not right**

| Task | Arm | Answer | Right answer | Cause |
|---|---|---|---|---|
| `i5_cookware_05` | Compass | 2.56 | 2.87 | The shop contradicts itself: the description of a picture says 2.56 inches, the folded "Dimensions" section, which the task asks for, 2.87. Compass shows picture descriptions as lines of the page and the agent took that one without opening the section. Counted as wrong, and partly Compass's doing. |
| `i9_flights_02` to `_04` | Playwright MCP | 1649, 1817, 2145 | 1648, 1820, 2144 | The agent worked the distance out with a formula of its own instead of using the site's form |
| `i9_flights_05` | Playwright MCP | 6:28 | 6:31 | The agent worked out the flying time itself |
| `i12_electricity_03`, `_04` | Playwright MCP | 51.03, 10.24 | 51.77, 10.27 | The agent did the sum in its head and never opened the site |

The six wrong answers with Playwright MCP are the agent's shortcuts, not faults of that server, and they are on two sites only. A model at a higher effort may well not take them.

**Notes**
- No task was left out: every site opened in both arms, and neither met a check for bots. Nothing was run again. The computer did not sleep during the runs.
- One run of each arm, one after the other, so times also hold the mood of each site at that moment.
- Caches: each arm ran one server for the five tasks of a family and began the next family with a new one. Playwright MCP keeps one browser session per server, so files that an earlier task of the family had loaded could still be there. Compass opens a new private window for every task and keeps no files between them, only its saved steps.
- The author's session had loaded some project notes by itself before it began. It reports that it did not use them.
- Spent: $0.5182 (Compass) and $0.3757 (Playwright MCP), $0.8939 in total.
- These 12 sites are development data from now on.
