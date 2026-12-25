# Hard set 1 preregistration (25 December 2026)

How fast and how right is Compass on harder tasks than those of sets 1 to 26? There, even the hardest quarter is one short lookup. On that quarter (sets 19 to 26, 95 repeats and follow-up tasks) Compass had 86 right against 92 and was 2.2 times as fast; where it needed the model 4 times or more it was no faster. No result on tasks as hard as these is known for either tool, and none is predicted.

- **Code under test:** the `compass/` and `atlas/` trees of `main` at `1769c22940defd49c58e47eaec04d0b93205fa1a`. This file was pushed before the tasks were written. No change to that code between now and the result.
- **Hard, by the wording of the task and not by any tool's result.** Every task needs at least 6 actions of a person (each box filled, choice made, button or link pressed counts as one), and at least two of these hold:
  - 3 or more fields, filters or choices that all have to be right;
  - the answer comes from 2 or more pages or searches (compare two things, a difference, a total);
  - something has to be picked from a list by a rule (the cheapest with ..., the third by ..., the longest under ...);
  - the value stands behind a tab, a panel, a next page or a page of results.
- **Tasks (`tasks_hard1.json`, 40):** 8 families of 5 on 8 sites that no earlier set uses: a first visit, its exact repeat, the same wording with other values, another wording, and a short and casual one. In the last three at least two values differ from the first visit where the task has two or more. Pinned by SHA-256 in `tests/test_compass_actions.py` and pushed before the run.
- **What it leaves out:** one short value is asked for, also where it comes from several pages, because the frozen grader marks one value. Answers in several parts, log-ins, and anything bought or sent are not measured.
- **Author:** another agent, told to open no file of this repository. As with sets 25 and 26 its session starts in the project's folder, so the project's instructions and an index of its notes are in its view. It is not fully blind.
- **Expected answers:** read from the live pages with a script, twice. Neither tool is run on these sites before the test.
- **Arms, grader, exclusions, failure analysis:** as in `PREREGISTRATION.md`, one replicate per arm (Compass first, then Browser Use, nothing else running on the computer), 3 families at a time. Both use `gpt-6.2-sol`, Compass at low effort, Browser Use at medium. Compass starts with nothing saved and may take 180 s for a task.
- **Spend:** at most $2.50 for Compass and $4.50 for Browser Use. If a cap stops an arm early, only the tasks both arms finished are compared, and the result says so.
- **Bars, as for the other sets:** at least 95% as many right as Browser Use; first visits at most 1.25x its mean time and at most 1.2x its cost; repeats at least 3x faster on mean time and at least 3x cheaper.
- **Reported:** every wrong answer, mean, median and p90 time, first visits and repeats apart, by number of model calls, and the time without page loads as a second number. Answers graded wrong are read by hand, for both arms alike; the frozen grade is given too.
- **Not pooled:** this set gets its own table and does not enter the README's totals of the ordinary sets.
- **Commitment:** one run, published whichever way it goes. The set is then retired and may be used for tuning.
