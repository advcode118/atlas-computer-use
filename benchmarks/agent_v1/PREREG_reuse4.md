# Reuse set 4: does an agent that is told of the saved routes use them, and is it faster, cheaper and right? Written down before the run

**Question.** Sets 1 to 3 tried other wordings of the offer and looser matching inside Compass. None passed (`RESULTS_reuse1.md` to `RESULTS_reuse3.md` on the branch `compass/reuse-more`). This is another idea: up to 20 saved routes (site and task, with gaps for the values) stand in the description of `act_start`, so the agent picks one itself in its first call. The branch also repairs four reasons why a picked route stopped half-way (a result shown in a box, a unit that is a value of its own, a unit by another name, a page whose other lines change), and a route the agent saw and passed over is no longer guessed. Are more repeats answered by a saved route, are they faster and cheaper, and is no answer of Compass's own wrong?

**Compared.** "Old": `main` at `4a9fea04`. "New": this branch at `1c8ef3b7`. Both commits are in the runs' `metadata.json`.

**Tasks.** `tasks_reuse4.json`, sha256 `f9c59f42b68161a2f54370fafa5df52e6a892a7df091ac88b95a266c4850160b` (LF line endings): 60 tasks on 12 websites that no file in this repo had named; the author of the change wrote them and had only read the pages with curl, never opened them with Compass. Six are look-ups (`t01` to `t06`), six are forms (`t07` to `t12`). Every site has a first visit, three repeats with other values (one in the same words, two in other words) and one task that looks alike and asks for something else. Answers of look-ups were read on the sites on 30 December 2026, those of forms come from the formula of the page. Within a site all five answers differ.

**What may make it look better or worse than it is.** Where the agent opens the right page at once there is nothing to save, and both versions take one call: this may be so for some look-ups. Every site has one kind of task, so the right route is easier to pick than among many for one site.

**Runs.** `run.py --fresh --seed seed_reuse4.db`, `gpt-6.2-sol`, low effort, 3 families at a time. New in this set, for both versions: the server starts anew for every task, as most apps do for a conversation (else the list would be that of the start), and the store begins with 15 routes of 15 other sites from sets 1 and 2 (sha256 `358c77d584be360a2f41d567167acb1867e656952e799a987e63fe3506bb600b`), so that the list is not only the one right route. Order: old, new, new, old. Cap $0.90 a run.

**It counts as a success only if all hold**
1. New has at least as many right final answers as old over both runs, and no more wrong ones.
2. None of the answers that Compass itself gives in new is wrong (`compare.py` lists them; one listed only because of how it is rounded or worded is looked at by hand and named).
3. More of the repeats (the look-alikes included) are answered by a saved route in the first call.
4. Repeats are on average faster and cheaper than with old, and the 95% interval of the time difference (paired by task) is below zero.

Reported beside it and no condition: the share of repeats done in one call, over all sites and over those where every first visit took steps (the goal is 60%); the cost of the first repeat after a route was saved, when the changed list is not in the provider's cache; first visits.

**Rules.** `grade()` is unchanged. A site that does not open or shows a bot check in either version is left out for both and listed. Nothing is run again or regraded; an answer marked wrong is listed with its cause. The result is published either way. This is the fourth set for the same goal.
