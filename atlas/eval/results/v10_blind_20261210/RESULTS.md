# v10 blind results, 10 December 2026

A follow-up to v9, which stays the night's main result. Under the rules fixed in `atlas/eval/compass_heldout_v10/README.md`:
**warm, Compass wins. Cold, it does not**, because 23 against 21 passed is too close to call (p = 0.625).

The question fixed in advance was whether a first visit is now no slower than Playwright MCP by median and by mean, with no wrong
answers. **Yes:** 0.63 of its time by median, 0.78 by mean, 0 wrong.

| Arm | Pass | Passed | Wrong | Abstained | Right, page not proven | Median s | Mean s | p90 s | Total USD | USD per task |
|---|---|---|---|---|---|---|---|---|---|---|
| Compass | cold | 23/24 | 0 | 0 | 1 | 14.7 | 17.7 | 34.5 | 1.1430 | 0.048 |
| Playwright MCP | cold | 21/24 | 0 | 2 | 1 | 23.4 | 22.6 | 45.2 | 0.3904 | 0.016 |
| Compass | warm | 23/24 | 0 | 0 | 1 | 0.16 | 0.39 | 1.0 | 0.0000 | 0.000 |
| Playwright MCP | warm | 21/24 | 0 | 2 | 1 | 20.2 | 21.7 | 37.4 | 0.3283 | 0.014 |

**Frozen.** Compass is the pilot engine with the late-page change (#189) at `881bd2f0`, tag `v10-freeze`, frozen before the 24 tasks
were picked. Suite sha256 `30ac51a1eb169321729513cb5351e627fdffe007cdb51fc685e33df57e36b348`, committed in `52bd2380` before any paid run.

## The tasks that did not pass

| Task | Arm | What happened | Fault |
|---|---|---|---|
| AN1 | Compass, cold and warm | Right answer ("this entry does not exist"), but Compass left the 404 page out of the pages it lists as opened | ours; fixed after the run in #191, score here unchanged |
| CS2, CL1 | Playwright MCP, cold and warm | One museum site refused its browser (403), so it declined to answer | the site, not Playwright MCP |
| DL2 | Playwright MCP, cold and warm | Right answer, all four pages opened from inside one script. Our runner records only the last page a script opens | our benchmark runner |

**The lead in tasks passed is not evidence of a better solver.** None of Playwright MCP's misses is its own mistake: two are the museum
site refusing its browser, one is a gap in our runner. Compass got through to the museum because it asks for the plain page first. Its
own miss is a similar record-keeping gap. Leaving those out, both arms solved everything they could reach.

## Distance to the product goals, against Playwright MCP only

| Goal | Result | Met |
|---|---|---|
| 0 wrong answers, warm | 0 | yes |
| At most 2 abstained, warm | 0 | yes |
| More passed | 23 against 21 | in number only, see above |
| Warm at least 20 times faster | 126 times by median, 56 times by mean | yes |
| Warm at least 20 times cheaper | no model calls at all, $0 against $0.33 | no ratio exists at $0, so `score.json` leaves it blank; $0 is cheaper than any target |
| Cold no slower | 0.63 by median, 0.78 by mean | yes |

A first visit still costs 2.9 times as much as Playwright MCP.

## How it was run

- **Arms:** Compass, then Playwright MCP, one at a time, 06:27 to 06:52. Browser Use was not run, to stay inside the budget, so
  nothing here compares against it.
- **Model:** every call in both ledgers is `gpt-6.1-sol`. No Luna, no Browser Use fallback, no reruns.
- **Warm** is the same 24 questions, same wording, minutes later. It says nothing about reworded or new questions.
- **Scope:** one run of 24 tasks. v9 and v10 have different tasks, so the difference between them is not a measure of the change. No
  saved v10 program uses the new `wait_for`, so v10 says little about that part.
- **Found in review after the run:** the engine tested here (`881bd2f0`) could let a page's own background sends through while a program
  only waited or scrolled before its first click, and could miss reporting a send refused late after a click. Both are fixed in #189.
  No saved v10 program opens a browser session; one first-visit solver (CL2) did.
- **Raw rows:** saved page text is cut from the committed rows, as for v8 and v9. `score.py` gives the same output on these files.
  `raw_rows.sha256` pins the full ones.
