# Set 27 preregistration (25 December 2026)

Do repeats run at least 3x faster than Browser Use, with the answers as right, on ordinary and on harder tasks? Set 26 gave 1.80x and hard set 1 gave 1.44x; both missed. The code has changed since (#421, #422), and was tuned on those two sets.

- **Code under test:** the `compass/` and `atlas/` trees of `main` at `ee7a1017273b14483813e2e5c3ce00a266c19d91`. This file was pushed before the tasks were written. No change to that code between now and the result.
- **Tasks (`tasks_v27.json`, 50):** 10 families of 5 on 10 sites that no earlier set uses: a first visit, its exact repeat, the same wording with other values, another wording, and a short and casual one. Pinned by SHA-256 in `tests/test_compass_actions.py` and pushed before the run.
- **Half ordinary, half hard, by the wording of the task and not by any tool's result.** j1 to j5 need 2 to 5 actions of a person. j6 to j10 are as hard as those of `PREREGISTRATION_hard1.md`: at least 6 actions, and at least two of its four rules hold.
- **What it leaves out:** one short value is asked for, because the frozen grader marks one value. Answers in several parts, log-ins, and anything bought or sent are not measured.
- **Author:** another agent, told to open no file of this repository. As with the sets before, its session starts in the project's folder, so the project's instructions and an index of its notes are in its view. It is not fully blind.
- **Expected answers:** read from the live pages with a script, twice. Neither tool is run on these sites before the test.
- **Arms, grader, exclusions, failure analysis:** as in `PREREGISTRATION.md`, one replicate per arm (Compass first, then Browser Use, nothing else running on the computer), 3 families at a time. Both use `gpt-6.2-sol`, Compass at low effort, Browser Use at medium. Compass starts with nothing saved and may take 180 s for a task.
- **Spend:** at most $1.70 for Compass and $3.40 for Browser Use. If a cap stops an arm early, only the tasks both arms finished are compared, and the result says so.
- **Bars, as for the other sets:** at least 95% as many right as Browser Use; first visits at most 1.25x its mean time and at most 1.2x its cost; repeats at least 3x faster on mean time and at least 3x cheaper. They are held against all 50 tasks.
- **Reported:** every wrong answer, mean, median and p90 time, first visits and repeats apart, ordinary and hard apart, and the time without page loads as a second number. Answers graded wrong are read by hand, for both arms alike; the frozen grade is given too.
- **Commitment:** one run, published whichever way it goes. It counts in the README's totals of the blind sets. The set is then retired and may be used for tuning.
