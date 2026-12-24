# Agent benchmark, blind set 4: written down before the run

**Question.** The same as sets 1 to 3: an agent has a browser server and is asked for everyday things, some of them again with other values and in other words. With Compass instead of Playwright MCP, are its answers as right, and what does a task cost and take? Set 3 was 60 of 60 right for both, but Compass cost 1.38x and took 1.34x as long. Since then #391 shortened the pages it sends and let saved steps run ahead more often, and #392 made saved steps stricter, after reviews found ways to a wrong answer. In free replays reuse went from 26 to 33 of 48 on set 3 and stayed the same on set 2, so only sites that nobody has worked on can say whether it helps.

**Frozen**
- Compass: commit `297420ad0eb57a14436b4bb477c0afcfeb96af7f` (on `main`, pushed before the tasks were written; nothing in `compass/` or `atlas/atlas/compass/` changes until both arms are done).
- Playwright MCP `0.0.84`, `--headless --isolated`.
- Tasks: `benchmarks/agent_v1/tasks_blind4.json`, sha256 `930beef7bd17dfa6f1c7e85bc76892af7d7d41366b65eb0e10f3164bd10820c1` (with LF line endings; the author's file, sha256 `1f951ebdcf8aed9d6bb087d5290ad66f9a48a6e9de6d8b785f37e6685b48dcf6`, named its list `tasks` where the runner reads `blind`, and that one word was changed by script). 60 tasks in 12 families, on 12 websites that no task file of this repository had used. The author was told to pick an everyday mix: some answers one address away, some behind a search of several steps, some behind a form or calculator. Written by an independent agent that opened nothing in this repository (its session did load some project notes by itself, which it says it did not use), and that looked up every answer twice in a real browser. The address stands in the text of each task. The author of the code had not read the tasks when this was written.
- Runner: `benchmarks/agent_v1/run.py`, unchanged since set 3. Model `gpt-6.2-sol`, low effort, the same system prompt, at most 25 turns and 300 seconds a task, 4 families at a time. Each task is a new conversation. Compass starts each family with nothing saved. Pictures are not passed on to the agent, from either server.
- Grader: `grade()` of `benchmarks/actions_v1/run.py`, unchanged.

**Runs.** One run of each arm, Compass first and Playwright MCP right after it, with nothing else running on the computer. Cap $1.00 an arm.

**What is compared**
1. Right answers. Target: Compass has at least 95% as many as Playwright MCP.
2. Wrong answers, of each arm.
3. Cost and time per task: the mean, median and p90 (nearest-rank, 54th of 60), for first visits and for repeats apart. Target: repeats cost less and are faster than with Playwright MCP; first visits cost and take no more than 1.2 times as much.
4. The same by kind of repeat, and by kind of site: one address away, a search of several steps, a form.
5. How many of the 48 repeats had their first call answered or done ahead by saved steps.

**Rules**
- Nothing is run again and no grade is changed. If the computer sleeps or the network is gone during a run, that run is recorded as interrupted and its rows are kept. If it is then run again from the start, the results say so and why.
- A task is left out only when its site did not open or showed a check for bots in either arm, and then for both arms. Those are listed, with which arm got through: a check that stops only Compass is a gap in Compass, not only the site's doing.
- Each answer graded wrong is listed with its cause: Compass, the agent's model, the website, or the key (for example a date written in another way). The numbers as graded come first.
- The result is published whichever way it goes.
