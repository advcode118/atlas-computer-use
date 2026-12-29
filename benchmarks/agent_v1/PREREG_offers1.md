# Offers set 1: do agents take a saved route that fits? Written down before the run

**Question.** In agent sets 3 and 4, `gpt-6.2-sol` mostly ignored the saved routes Compass offered, and filled in the page itself. This change says the offer with the task's own values in it, as a finished call, at the end of the page, and lets the chosen route go on in the page that is already open. Do agents take it more often, does that make repeats faster and cheaper, and does it lead to a wrong answer when the route is for another question?

**Compared.** Two versions of Compass, not Compass against another tool: `main` at `30b581a2` ("old") and this branch ("new", its commit is in each run's `metadata.json`).

**Tasks.** `tasks_offers1.json`, sha256 `4d281d5dbb50623ab90b98ce8429bd3c0a854e58657b4f96b5c5b3fbdfe10748` (LF line endings): 40 tasks on 8 calculators, each on a website that no task file here had used, written by the author of the change, who had not opened them with Compass. Every site has a first visit, three repeats with other values (one in the same words, two in other words) and one **trap**: a task that looks alike and asks for something else (the diameter where the route takes a radius, interest instead of the total, another safety margin). Right answers come from the formula, not from either version.

These are all form sites, where the offer matters most. The set says nothing about sites that are only read, and is no estimate of the gain over all tasks.

**Runs.** `run.py`, `gpt-6.2-sol`, low effort, 4 families at a time, nothing saved at the start of a family. Order: old, new, new, old. Cap $0.80 a run.

**It counts as a success only if all hold**
1. New has at least as many right answers as old over both runs, and no more wrong ones.
2. No trap is answered wrongly because an offered route was taken.
3. Repeats (traps included) are on average faster and cheaper than with old.

**Rules.** `grade()` is unchanged. A site that does not open or shows a bot check in either version is left out for both and listed. Nothing is run again or regraded; an answer marked wrong is listed with its cause. The result is published either way.
