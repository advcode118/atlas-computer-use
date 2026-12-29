# Reuse set 2: do repeats of form tasks use what was saved, and is that faster? Written down before the run

**Question.** Set 1 failed: on unseen sites no more repeats used saved steps than before (`RESULTS_reuse1.md`). Its logs showed why: each visit names or writes the values in its own way ("three years", "sd", "m2", "r1"), a box that writes "7,500.00" for "7500" stopped the route, and a page whose adverts posted something was kept from being used. That is changed now. Do more repeats use saved steps in the first call, are they faster and cheaper, and are the answers as good?

**Compared.** "Old": `main` at `4a9fea04`, with the fix of the example that was given as an answer (#457), so that both have it. "New": this branch. Both commits are in the runs' `metadata.json`.

**Tasks.** `tasks_reuse2.json`, sha256 `e6a921cdb554cd53c3c2e69e1d0784a49e375ffd3c795436aa67660a34bab900` (LF line endings): 60 tasks on 12 websites that no file in this repo had named. The author of the change wrote them and had only read the pages with curl, never opened them with Compass. **All 12 are forms** (calculators, converters): set 1 showed that pages which only have to be looked up are not touched by this change. So this says something about repeats on forms, and is no estimate over all tasks. Every site has a first visit, three repeats with other values (one in the same words, two in other words) and one task that looks alike and asks for something else. Right answers come from the formula. Within a site all five answers differ, so an old one cannot pass for a new one.

**Runs.** `run.py`, `gpt-6.2-sol`, low effort, 4 families at a time, nothing saved at the start of a family. Order: old, new, new, old. Cap $0.90 a run.

**It counts as a success only if all hold**
1. New has at least as many right answers as old over both runs, and no more wrong ones.
2. No answer is wrong because saved steps were done ahead or a value went into the wrong box.
3. More of the repeats (the look-alikes included) use saved steps in the first call: `act_start` comes back `verified` or `likely`, or with `saved_steps`.
4. Repeats are on average faster and cheaper than with old, and the 95% interval of the time difference (paired by task) is below zero.

**Rules.** `grade()` is unchanged. A site that does not open or shows a bot check in either version is left out for both and listed. Nothing is run again or regraded; an answer marked wrong is listed with its cause. The result is published either way. This is the second set for the same question: if it passes, the write-up says that the first one failed.
