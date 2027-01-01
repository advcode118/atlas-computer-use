# Set 29 preregistration (1 January 2027)

Set 28, on DeepSeek, gave Compass 38 of 50 right against Browser Use's 49. All the losses were on hard tasks. Since then, seven changes were merged to help open models finish such tasks (#463, #465 to #470). Do they help on sites that none of them was tuned on?

- **Code under test:** the `compass/` and `atlas/` trees of `main` at `6062ee34`. No change to them between now and the result.
- **Tasks (`tasks_v29.json`, 50):** 10 families of 5 on 10 sites that no earlier set uses, nor the 24 practice sites of #470: a first visit, its exact repeat, the same wording with other values, another wording, and a short and casual one. Pinned by SHA-256 in `tests/test_compass_actions.py` and pushed before the run.
- **Half ordinary, half hard, by the wording of the task and not by any tool's result.** l1 to l5 need 2 to 5 actions of a person. l6 to l10 need at least 6, and at least two of: several filters, a pick from a list by a rule, two pages compared or a small sum, a control that is no plain text box.
- **Author:** another agent (Claude Sonnet), told to open no file of this repository and to say nothing about the tasks. Its session started in the project's folder, so the project's instructions, some file names and short notes on earlier work were in its view. It is not fully blind. It was not told what changed or what is hoped for.
- **Expected answers:** read from the live pages twice, those of hard tasks also in a second way. On the practice sites 4 of 48 answers of an earlier author were wrong. So every answer of either tool that differs from the key is checked by hand on the live page. A key found wrong is corrected for both tools alike, and the result names it. The frozen grade is given too.
- **Known beforehand, from the author's notes:** one site asks robots for 10 seconds between requests; both tools act at their own pace there, one family at a time. Two sites may add entries in January.
- **Nobody working on Compass has seen the tasks** before this file is pushed. The author's report and a check of the file's shape did show the kind of each site (for example "museum" or "legislation"), not the site or the task. Neither tool is run on these sites before the test.
- **Model:** both tools use `deepseek-ai/DeepSeek-V4.1-Flash-1214`, served by Nebius; Compass at low effort, Browser Use at medium, as in set 28.
- **Arms, grader, exclusions, failure analysis:** as in `PREREGISTRATION.md`, one replicate per arm (Compass first, then Browser Use, no other live run on the computer), 3 families at a time. Compass starts with nothing saved and may take 180 s for a task.
- **Handing over:** Compass may hand a task it can't finish to Browser Use, as in the earlier sets. How many it gets right on its own is given beside it.
- **Stalls:** a few plain calls are timed before each arm; an arm starts only when none of 12 takes over 4 s. After that nothing is repeated or left out because of it.
- **Spend:** at most $2 for Compass and $6 for Browser Use, on the Nebius ledger. If a cap stops an arm early, only the tasks both arms finished are compared, and the result says so.
- **Bars, as for the other sets:** at least 95% as many right as Browser Use; first visits at most 1.25x its mean time and at most 1.2x its cost; repeats at least 3x faster on mean time and at least 3x cheaper. They are held against all 50 tasks.
- **Wrong answers:** the goal is at most 1%. With 50 tasks that means none; 0 of 50 would still allow a true rate of up to about 6%.
- **The narrower question:** is Compass's share of right answers on the hard half higher than set 28's 14 of 25? The sites differ, so this is an indication and no proof.
- **Reported:** every wrong answer; mean, median and p90 time; first visits and repeats apart, ordinary and hard apart; repeats that needed no model.
- **Commitment:** one run, published whichever way it goes. Like set 28 it is in none of the totals of the sets on OpenAI models. The set is then retired and may be used for tuning.
