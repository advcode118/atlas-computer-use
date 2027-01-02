# Set 30 preregistration (2 January 2027)

Set 29, on DeepSeek, gave Compass 44 of 50 right against Browser Use's 50, with 19 of 25 on the hard half. Since then nineteen changes were merged (#472 to #488, #491 and #492). They were found and measured on sets 27 to 29 and the first hard set, so those say nothing about new sites. Do the changes help on sites that none of them was tuned on?

- **Code under test:** the `compass/` and `atlas/` trees of `main` at `b85d642d`. No change to them between now and the result.
- **Tasks (`tasks_v30.json`, 50):** 10 families of 5 on 10 sites that no earlier set uses, nor the practice sites: a first visit, its exact repeat, the same wording with other values, another wording, and a short and casual one. Pinned by SHA-256 in `tests/test_compass_actions.py` and pushed before the run.
- **Half ordinary, half hard, by the wording of the task and not by any tool's result.** m1 to m5 need 2 to 5 actions of a person. m6 to m10 need at least 6, and at least two of: several filters, a pick from a list by a rule, two pages compared or a small sum, a control that is no plain text box.
- **Author:** another agent (Gemini Neon), told to open no file of this repository, to run neither tool, and to say nothing about the tasks. Its session started in the project's folder, so the project's instructions may have been in its view. Other agents of the same model reviewed this code; they share no conversation with it.
- **Expected answers:** read from the live pages twice, those of hard tasks also in a second way. Every answer of either tool that differs from the key is checked by hand on the live page. A key found wrong is corrected for both tools alike, and the result names it. The frozen grade is given too.
- **Known beforehand, from the author's report:** the kind of each site (for example "museum collection" or "transit timetable"), not the site or the task. One family, a timetable, could change when a season does.
- **Nobody working on Compass has seen the tasks** before this file is pushed. A script checked the file's shape and printed no task. Neither tool is run on these sites before the test.
- **Model:** both tools use `deepseek-ai/DeepSeek-V4.1-Flash-1214`, served by Nebius; Compass at low effort, Browser Use at medium, as in sets 28 and 29.
- **Arms, grader, exclusions, failure analysis:** as in `PREREGISTRATION.md`, one replicate per arm (Compass first, then Browser Use, no other live run on the computer), 3 families at a time. Compass starts with nothing saved and may take 180 s for a task.
- **Handing over:** Compass may hand a task it can't finish to Browser Use, as in the earlier sets. How many it gets right on its own is given beside it.
- **Stalls:** a few plain calls are timed before each arm; an arm starts only when none of 12 takes over 4 s. After that nothing is repeated or left out because of it.
- **Spend:** at most $2 for Compass and $6 for Browser Use, on the Nebius ledger. If a cap stops an arm early, only the tasks both arms finished are compared, and the result says so.
- **Bars, as for the other sets:** at least 95% as many right as Browser Use; first visits at most 1.25x its mean time and at most 1.2x its cost; repeats at least 3x faster on mean time and at least 3x cheaper. They are held against all 50 tasks.
- **Wrong answers:** the goal is at most 1%. With 50 tasks that means none; 0 of 50 would still allow a true rate of up to about 6%.
- **The narrower question:** is Compass's share of right answers on the hard half higher than set 29's 19 of 25, and how many does it get right without a handover? The sites differ, so this is an indication and no proof.
- **Reported:** every wrong answer; mean, median and p90 time; first visits and repeats apart, ordinary and hard apart; repeats that needed no model.
- **Commitment:** one run, published whichever way it goes. Like sets 28 and 29 it is in none of the totals of the sets on OpenAI models. The set is then retired and may be used for tuning.
