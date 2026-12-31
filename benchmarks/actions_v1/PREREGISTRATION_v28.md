# Set 28 preregistration (31 December 2026)

How right and how fast is today's `main` on sites it has never seen, half of the tasks hard? The last sets ran on versions of 19 to 25 December. Since then: names of other people and things (#448), no guessed answers (#459), rows read by their number (#460), and smaller fixes. Those were found on older sets and on DeepSeek runs. In sets 19 to 27 Compass gave 12 wrong answers of 477, all on repeats, against a goal of at most 1%. Set 27 was 0.99x as fast on repeats, against a goal of 3x.

- **Code under test:** the `compass/` and `atlas/` trees of `main` at `8697885b8a14af7de0c489554bdef9b360b8eaa1`. This file was pushed before the tasks were written. No change to that code between now and the result. The only other change is the spending limit in `run.py`.
- **Tasks (`tasks_v28.json`, 50):** 10 families of 5 on 10 sites that no earlier set uses: a first visit, its exact repeat, the same wording with other values, another wording, and a short and casual one. Pinned by SHA-256 in `tests/test_compass_actions.py` and pushed before the run.
- **Half ordinary, half hard, by the wording of the task and not by any tool's result.** k1 to k5 need 2 to 5 actions of a person. k6 to k10 are as hard as those of `PREREGISTRATION_hard1.md`: at least 6 actions, and at least two of its four rules hold.
- **What it leaves out:** one short value is asked for, because the frozen grader marks one value. Answers in several parts, log-ins, and anything bought or sent are not measured.
- **Author:** another agent of another provider, told to open no file of this repository. Its session starts in the project's folder, so the project's instructions may be in its view. It is not fully blind. It was not told what changed or what is hoped for.
- **Expected answers:** read from the live pages with a script, twice. Neither tool is run on these sites before the test.
- **Arms, grader, exclusions, failure analysis:** as in `PREREGISTRATION.md`, one replicate per arm (Compass first, then Browser Use, nothing else running on the computer), 3 families at a time. Both use `gpt-6.2-sol`, Compass at low effort, Browser Use at medium. Compass starts with nothing saved and may take 180 s for a task.
- **Spend:** at most $1.90 for Compass and $3.20 for Browser Use. If a cap stops an arm early, only the tasks both arms finished are compared, and the result says so.
- **Bars, as for the other sets:** at least 95% as many right as Browser Use; first visits at most 1.25x its mean time and at most 1.2x its cost; repeats at least 3x faster on mean time and at least 3x cheaper. They are held against all 50 tasks.
- **Wrong answers:** the goal is at most 1%. With 50 tasks that means none; 0 of 50 would still allow a true rate of up to about 6%, so this set alone cannot show the goal is met. It can show that it is not.
- **Reported:** every wrong answer, mean, median and p90 time, first visits and repeats apart, ordinary and hard apart, repeats that needed no model, and the time without page loads as a second number. Answers graded wrong are read by hand, for both arms alike; the frozen grade is given too.
- **Commitment:** one run, published whichever way it goes. It counts in the README's totals of the blind sets. The set is then retired and may be used for tuning.

## Amendment, 31 December 2026, before any run: DeepSeek instead of OpenAI

Alex decided to run this set on DeepSeek. Neither tool has been run on these tasks or sites.

- **Model:** both arms use `deepseek-ai/DeepSeek-V4.1-Flash-1214`, served by Nebius, at the same efforts as before (Compass low, Browser Use medium).
- **Code under test:** `main` at `8697885b` plus the few lines that send a `maker/model` name to Nebius (`compass/spend.py`, `compass/browser_use.py`, help texts in `compass/cli.py`). Nothing that drives a page is changed.
- **Spend:** at most $2 for Compass and $6 for Browser Use, on the Nebius ledger.
- **Not part of the totals:** the README's totals and the table in `docs/GOALS.md` are runs on OpenAI's `gpt-6.2-sol`. This result is given apart from them, with the model named. It replaces the sentence above that says the set counts in the README's totals.
- Everything else, the bars included, stays as registered. The result can't be compared with earlier sets, only the two arms with each other.

## Second amendment, 31 December 2026, still before any run: today's `main`

Neither tool has been run on these tasks or sites. The code named above was replaced before it was measured, because two changes for open models were merged first.

- **Code under test:** `compass/` and `atlas/` of `main` at `22c000d5d4e2f469393f7f6b2bf5c49269e5f847`. New since the first amendment: open models get the questions in another form, reworded repeats find their saved route (#462), and a stalled open model is asked a second time (#463). They were built on older sets only.
- **Stalls:** the service that runs the model stalls at times. A few plain calls are timed before each arm; an arm starts only when none of 12 takes over 4 s. After that nothing is repeated or left out because of it.
- **Known limit:** the arms run one after the other, so the service may be faster for one than for the other.
- The expected answers, the caps, the bars and the promise to publish stay as they are.
