# Compass held-out v8: rules fixed before any paid run

24 new tasks, written by an independent agent that worked on nothing in Compass. A second agent that saw only the goal
texts solved them; `pick.py` then took the first candidates of each slot whose solution passed the same grader the arms
face. Of 32 candidates 28 qualified; the medium tier was one short, so it was topped up with the next large task. Nobody working on Compass has read the goals or the keys before the run. `compass_heldout_v8.sha256` pins the
tasks, the frozen grader and the v8 overlay.

**Arms.** All use `gpt-6.1-sol` at medium effort, 300 s hard limit per task, the same grader, one process per arm, the
whole set twice: cold, then warm with whatever the arm keeps from the first pass.

| Arm | Code | Role |
|---|---|---|
| Compass | tag `v8-freeze` (`10ccf0cb`), default engine | primary |
| Playwright MCP | `run_baselines.py` | primary |
| Compass with the pilot engine | branch `atlas/code-pilot`, commit named in the results | secondary; changes no v8 verdict |

No Luna, no Browser Use fallback, no reruns for a better number. Only a provider outage or a budget stop is resumed.

**Rules** (`score.py`):
- Passed, wrong and abstained are separate numbers. An abstention is never a pass.
- *Cold:* Compass wins only with no more wrong answers than Playwright MCP, more tasks passed, and a two-sided paired
  sign test under 0.05. Anything else is not a win.
- *Warm:* Compass wins only with no more wrong answers than Playwright MCP and at most 75% of its median time, mean time
  and total cost on the second pass.
- The secondary arm is scored with the same file and reported beside the two, labelled as secondary.

**Limits.** 24 tasks is a small sample; one pass per condition. Warm repeats the same questions on the same day. Playwright
MCP's page snapshots are cut at 16,000 characters, as in v7.
