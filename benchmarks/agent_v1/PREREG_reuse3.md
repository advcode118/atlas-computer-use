# Reuse set 3: more repeats that use what was saved, faster, and no wrong answer from Compass itself. Written down before the run

**Question.** Set 1 failed. Set 2 had more reuse and was faster, but Compass itself twice gave a wrong answer that the model put right and `grade()` did not see, so it was not counted as a pass (`RESULTS_reuse2.md`). The causes are fixed now: a value that is left over no longer goes in the last box when it is called or counted as another thing, and a task with a word of its own ("the intercept") gets the page and no answer from a form. Routes learned with a date can be used for another date, and more ways of writing a value are understood. Do more repeats use saved steps, are they faster and cheaper, and is no answer of Compass's own wrong?

**Compared.** "Old": `main` at `4a9fea04`, as in set 2. "New": this branch at `7e5dd40b`. Both commits are in the runs' `metadata.json`.

**Tasks.** `tasks_reuse3.json`, sha256 `ca604f441992478622c3fbdfc9eeb1cb013b689048070b90a1175ada21f736d5` (LF line endings): 60 tasks on 12 websites that no file in this repo had named. The author of the change wrote them and had only read the pages with curl, never opened them with Compass. **All 12 are forms** (calculators, converters), so this says something about repeats on forms and is no estimate over all tasks. Every site has a first visit, three repeats with other values (one in the same words, two in other words) and one task that looks alike and asks for something else. Right answers come from the formula. Within a site all five answers differ. At least three of the sites send the form to themselves (`s01`, `s06`, `s11`): steps like that are never done ahead, so little is expected there.

**Runs.** `run.py`, `gpt-6.2-sol`, low effort, 4 families at a time, nothing saved at the start of a family. Order: old, new, new, old. Cap $0.90 a run.

**It counts as a success only if all hold**
1. New has at least as many right final answers as old over both runs, and no more wrong ones.
2. **None of the answers that Compass itself gives in new is wrong**: `answer` of a `verified` or `likely` `act_start`, and `its_answer` of `saved_steps`, as `compare.py` lists them. One is enough to fail. An answer listed there only because of how it is rounded is looked at by hand and named.
3. More of the repeats (the look-alikes included) use saved steps in the first call: `verified`, `likely` or `saved_steps`.
4. Repeats are on average faster and cheaper than with old, and the 95% interval of the time difference (paired by task) is below zero.

Reported beside it, as the goal and no condition: the share of repeats done in one tool call (set 2: 41% old, 53% new; the goal is 60%).

**Rules.** `grade()` is unchanged. A site that does not open or shows a bot check in either version is left out for both and listed. Nothing is run again or regraded; an answer marked wrong is listed with its cause. The result is published either way. This is the third set for the same question: the write-up says how the first two went.
