# Compass held-out v10: rules fixed before any paid run

**Why a tenth set.** v9 is the night's main result and stays as published. After it, one change was made: pages that fill in
late are read without fixed waits (PR #189). v10 tests that change on unseen tasks. The question fixed in advance: is the
first visit now no slower than Playwright MCP by median *and* by mean, with no wrong answers?

24 new tasks, written by four independent agents that worked on nothing in Compass and were told to keep their tasks
sealed. Separate agents that saw only the goal texts solved them; `pick.py` then took the first candidates of each slot
whose solution passed the same grader the arms face. Nobody working on Compass has read the goals or the keys.
`compass_heldout_v10.sha256` pins the tasks, the frozen grader and the v10 overlay.

The authors wrote their parts, and the sha256 of each part was logged, while the engine under test was still being
changed. The engine was frozen before the 24 tasks were picked and before any of them was run.

**Arms.** All use `gpt-6.1-sol` at medium effort, 300 s hard limit per task, the same grader, one process per arm, the
whole set twice: cold, then warm with whatever the arm keeps from the first pass.

| Arm | How | Role |
|---|---|---|
| Compass | code pilot engine, `ATLAS_COMPASS_ENGINE=pilot`, commit tagged `v10-freeze` | primary |
| Playwright MCP | `run_baselines.py --arm playwright_mcp` | primary |

Browser Use is not run here, to stay inside the budget. No Luna, no Browser Use fallback, no reruns for a better number. Only a provider outage or a budget stop is resumed.

**Rules** (`score.py`):
- Passed, wrong and abstained are separate numbers. An abstention is never a pass.
- *Cold:* Compass wins only with no more wrong answers than Playwright MCP, more tasks passed, and a two-sided paired
  sign test under 0.05. Anything else is not a win.
- *Warm:* Compass wins only with no more wrong answers than Playwright MCP and at most 75% of its median time, mean time
  and total cost on the second pass.
- `score.py` also prints the distance to the product goals: 0 wrong, at most 2 abstained, more passed than both
  baselines, 20 times faster and cheaper when warm, and no slower than Playwright MCP when cold.

**Limits.** 24 tasks is a small sample; one pass per condition. Warm repeats the same questions on the same day. Playwright
MCP's page snapshots are cut at 16,000 characters, as in v7 to v9. Tasks were kept only when an agent could solve them
from the wording, so strong baselines can be close to the ceiling, as Playwright MCP was on v8 (24 of 24) and v9 (23 and 24).
