# actions_v24 preregistration (24 December 2026)

Decides whether Compass repeats are at least 3 times as fast as Browser Use. Set 23 (22 December) missed that: 2.47 times. Since then #378 to #399 were merged, checked on scripted pages and on sets already seen.

- **Code under test:** the `compass/` and `atlas/` trees of `main` at `6328e2d9df12403600da8cb9c9acd2bd21676b72`. This file was pushed before the tasks were written. No change to that code between now and the result; later changes are not covered by it.
- **Blind set (`tasks_v24.json`, 60 tasks):** written after this file by an author who does not see this repository's code or results, on 11 sites that no earlier set, test or result here uses. Pinned by SHA-256 in `tests/test_compass_actions.py`, and pushed before the run.
- **Task shape, as in sets 21 and 23:** per family 1 first visit, its exact repeat, one task of the same shape, one reworded and one casual, each with a new value. 5 families end with a related question on the same site. 22 of the 44 repeats are worded differently from the first visit.
- **Expected answers:** read from the live pages with a script, twice. Neither tool is run on these sites before the test.
- **Arms, grader, exclusions, failure analysis:** as in `PREREGISTRATION.md`, one replicate per arm (Compass first, then Browser Use, nothing else running on the computer), 3 families at a time. Both use `gpt-6.2-sol`, Browser Use at medium effort. Compass starts with nothing saved.
- **Spend:** at most $2.50 for both arms. If the cap stops an arm early, only the tasks both arms finished are compared, and the result says so.
- **Bars, unchanged:** at least 95% as many right as Browser Use; first visits at most 1.25x its mean time and at most 1.2x its cost; repeats at least 3x faster on mean time and at least 3x cheaper.
- **Reported:** every wrong answer, mean and p90 time (nearest rank), first visits, repeats and related tasks apart, repeats that called the model. Answers graded wrong are read by hand, for both arms alike; the frozen grade is given too.
- **If a run is broken off** (sleep, network, a crash of the runner), that is written down, with what was run again and why.
- **Commitment:** one run, published whichever way it goes. The set is then retired and may be used for tuning.
