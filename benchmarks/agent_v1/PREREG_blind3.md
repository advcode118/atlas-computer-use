# Agent benchmark, blind set 3: written down before the run

**Question.** The same as sets 1 and 2: an agent has a browser server and is asked for everyday things, some of them again with other values and in other words. With Compass instead of Playwright MCP, are its answers as right, and what does a task cost and take? Set 2 missed the cost target (1.4x Playwright MCP); its tasks were then used to diagnose why and build PRs #383 (reuse saved read-only steps ahead with strict zero-send guard), #384/#385 (lighter startup), and #386 (leaner agent pages), so only a new blind set can measure whether those changes hold on unseen sites.

**Frozen**
- Compass: commit `ffb014f16b244e7490ec9b441c0ad9819f22e6ad` (frozen and pushed to `main` before the tasks were written; nothing in `compass/` or `atlas/atlas/compass/` changes until both arms are done).
- Playwright MCP `0.0.84`, `--headless --isolated`.
- Tasks: `benchmarks/agent_v1/tasks_blind3.json`, sha256 `50983cb2f3c0e7c5fb4542bf3046f273f7a77e916bd7481e76176a331fb7c5d6` (same with LF line endings). 60 tasks in 12 families, on 12 websites that no task file of this repository had used (0 overlaps with the 423 previously used benchmark domains). Written by an independent subagent that did not read this repository and verified every answer twice live in headless Chromium. The address stands in the text of each task. The author of the code had not read the tasks when this was written.
- Runner: `benchmarks/agent_v1/run.py`. Model `gpt-6.2-sol`, low effort, the same system prompt, at most 25 turns and 300 seconds a task, 4 families at a time. Each task is a new conversation. Compass starts each family with nothing saved.
- Grader: `grade()` of `benchmarks/actions_v1/run.py`, unchanged.

**Runs.** One run of each arm, Compass first and Playwright MCP right after it, with nothing else running on the computer. Cap $1.00 an arm.

**What is compared**
1. Right answers. Target: Compass has at least 95% as many as Playwright MCP.
2. Wrong answers, of each arm.
3. Cost and time per task: the mean, median and p90 (nearest-rank, 54th of 60), for first visits and for repeats apart. Target: repeats cost less and are faster than with Playwright MCP; first visits cost and take no more than 1.2 times as much.
4. The same by kind of repeat: the same words, other words, casual words, and another question about the same thing.

**Rules**
- Nothing is run again and no grade is changed. If the computer sleeps or the network is gone during a run, that run is not valid; this is said, and it is done again from the start.
- A task is left out only when its site did not open or showed a check for bots in either arm, and then for both arms. Those are listed.
- Each answer graded wrong is listed with its cause: Compass, the agent's model, the website, or the key (for example a date written in another way). The numbers as graded come first.
- The result is published whichever way it goes.
