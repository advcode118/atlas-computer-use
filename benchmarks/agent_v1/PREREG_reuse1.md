# Reuse set 1: do more repeats use what was saved, and is that faster? Written down before the run

**Question.** In the old agent logs about half of the repeats already use a saved route by themselves in the first call. Two causes of the rest are changed here: (1) the client named the values otherwise ("volts" for "voltage", "old" and "new" for "from" and "to"), and (2) the client answered without `act_done`, so nothing was saved. Now values are also matched by their unit, and the steps of a task nobody confirmed are kept to be done ahead, without giving an answer. Do more repeats use saved steps in the first call, are they faster and cheaper, and are the answers as good?

**Compared.** `main` at `30b581a2` ("old") and this branch ("new", its commit is in each run's `metadata.json`).

**Tasks.** `tasks_reuse1.json`, sha256 `f72e57a3b66d5fc01fc23ed5d7e468866679423bf2c217b2bd8a290c935ff23d` (LF line endings): 60 tasks on 12 websites that no file in this repo had named, written by the author of the change, who had only read their pages with curl. 8 are calculators or converters, 4 are looked up. Every site has a first visit, three repeats with other values (one in the same words, two in other words) and one task that looks alike and asks for something else. Right answers come from the formula, or for the lookups from the page. Form sites are over-represented on purpose, so this is no estimate of the gain over all tasks.

**Runs.** `run.py`, `gpt-6.2-sol`, low effort, 4 families at a time, nothing saved at the start of a family. Order: old, new, new, old. Cap $0.90 a run.

**It counts as a success only if all hold**
1. New has at least as many right answers as old over both runs, and no more wrong ones.
2. No answer is wrong because saved steps were done ahead or a value went into the wrong box.
3. More of the repeats (the look-alikes included) use saved steps in the first call: `act_start` comes back `verified` or `likely`, or with `saved_steps`.
4. Repeats are on average faster and cheaper than with old.

**Rules.** `grade()` is unchanged. A site that does not open or shows a bot check in either version is left out for both and listed. Nothing is run again or regraded; an answer marked wrong is listed with its cause. The 95% interval of the time difference (paired by task) is reported. The result is published either way.
