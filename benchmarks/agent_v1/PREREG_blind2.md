# Agent benchmark, blind set 2: written down before the run

**Question.** The same as set 1: an agent has a browser server and is asked for everyday things, some of them again with other values and in other words. With Compass instead of Playwright MCP, are its answers as right, and what does a task cost and take? Set 1 missed the cost target; its tasks were then used to find out why, so only a new set can say whether that is better.

**Frozen**
- Compass: commit `0d8733abfc0071db9e27e1ed9a88da18ac0c8332` (nothing in `compass/` or `atlas/atlas/compass/` changes until both arms are done).
- Playwright MCP `0.0.84`, `--headless --isolated`.
- Tasks: `benchmarks/agent_v1/tasks_blind2.json`, sha256 `6028266828f0cddf845b11d1fb0923b41074b476ad7dd0491e2fb72fc5995318`. 60 tasks in 12 families, on websites that no task file of this repository had used. Written by another agent, which was told not to read this repository, and which checked each answer twice on the site. The address stands in the text of each task. The author of the code had not read the tasks when this was written. (With the line endings git stores: `c94c66e23e05d2c91832419fdd366d23681ce8ee30b5931b048cfeafacd0292c`.)
- Runner: `benchmarks/agent_v1/run.py`. Model `gpt-6.2-sol`, low effort, the same system prompt, at most 25 turns and 300 seconds a task, 4 families at a time. Each task is a new conversation. Compass starts each family with nothing saved.
- Grader: `grade()` of `benchmarks/actions_v1/run.py`, unchanged.

**Runs.** One run of each arm, Compass first and Playwright MCP right after it, with nothing else running on the computer. Cap $1.00 an arm.

**What is compared**
1. Right answers. Target: Compass has at least 95% as many as Playwright MCP.
2. Wrong answers, of each arm.
3. Cost and time per task: the mean, median and p90, for first visits and for repeats apart. Target: repeats cost less and are faster than with Playwright MCP; first visits cost and take no more than 1.2 times as much.
4. The same by kind of repeat: the same words, other words, casual words, and another question about the same thing.

**Rules**
- Nothing is run again and no grade is changed. If the computer sleeps or the network is gone during a run, that run is not valid; this is said, and it is done again from the start.
- A task is left out only when its site did not open or showed a check for bots in either arm, and then for both arms. Those are listed.
- Each answer graded wrong is listed with its cause: Compass, the agent's model, the website, or the key (for example a date written in another way). The numbers as graded come first.
- The result is published whichever way it goes.
