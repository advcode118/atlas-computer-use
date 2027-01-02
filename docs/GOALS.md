# Compass: how we measure success

_Drafted 29 Dec 2026. Targets marked with a date are Alex's. The rest are `open`._

**Outcome (agreed 29 Dec):** an agent gets a website task right the first time, and the next time does it much faster
and cheaper.
**When goals clash (agreed 29 Dec):** safe, then right, then fast, then cheap.

| Goal | Measure | Now | Target | Must not get worse |
| --- | --- | --- | --- | --- |
| G1 Right answers | right, against Browser Use | 451 to 474 of 477 (95.1%) | at least 95% (19 Dec) | wrong answers: 12 of 477 (2.5%), target at most 1% (29 Dec) |
| G2 Fast repeats | time, against Browser Use | 2.1x faster; **newest set 0.99x** | 3x on medium and hard tasks (26 Dec) | G1 |
| G3 Cheap repeats | cost, against Browser Use | 2.96x cheaper; newest set 1.5x | 3x (19 Dec) | G1 |
| G4 First visits | time and cost, against Browser Use | 1.38x faster, 1.37x cheaper; newest set 1.14x the time, 1.10x the cost | at most 1.25x the time and 1.2x the cost (19 Dec) | G1 |
| G5 Saved steps carry the repeat | repeats that needed no model | 137 of 382 (36%); newest set 6 of 36 (17%) | 60% (29 Dec) | G1 |
| G6 Inside someone's agent | against Playwright MCP | right 236 to 227 of 240; repeats 1.54x its cost, newest set 1.34x | at least 95% as many right; repeats cheaper and faster (set 4's rules) | G1 |
| G7 Nothing sent without a yes | approval tests | 75 of 75 pass | all pass | tasks refused although they send nothing: not measured |

Now = blind sets 19 to 21 and 23 to 27, and agent sets 1 to 4. They ran on several versions between 19 and 25
December, not on today's main.

## What the numbers say
- **The pooled numbers flatter us.** Repeat speed by set: 3.4x, 2.3x, 2.7x, 2.5x, 2.1x, 2.1x, 1.8x, 0.99x. Newer
  sets have harder tasks and more rewording, so this is not proof that the product got slower. Set 19 replayed on
  26 Dec was as fast as before.
- **Every one of the 12 wrong answers came from a repeat**, none from a first visit.
- **G5 drives G2.** In set 27, repeats without the model were 2.3x faster, those with six or more calls 0.7x.
- **Hard repeats are the furthest from target:** 0.87x in set 27 (16 tasks), 1.44x in hard set 1.
- **On DeepSeek (set 28, 31 Dec, in no total):** ordinary tasks 24 of 25 right, as many as Browser Use, and 2.4x as fast; hard
  tasks 14 of 25 against its 25. Repeats 1.8x as fast, no cheaper; 5 of 40 needed no model; 2 wrong answers.
- **On DeepSeek (set 29, 1 Jan, in no total):** ordinary tasks 25 of 25 right, as many as Browser Use, 2.5x as fast and at half the cost;
  hard tasks 19 of 25 against its 25, at twice the cost. Repeats 1.8x as fast, 1.4x dearer; 6 of 40 needed no model; 1 wrong answer.
- **On DeepSeek (set 30, 2 Jan, in no total):** ordinary tasks 25 of 25 right, as many as Browser Use, 1.2x as fast, 1.4x dearer;
  hard tasks 19 of 25 against its 25, 1.5x as fast at the same cost. Repeats 1.4x as fast, no cheaper; 7 of 40 needed no model;
  no wrong answer.
- **On DeepSeek (set 31, 2 Jan, in no total):** ordinary tasks 25 of 25 right, as many as Browser Use, 1.7x as fast, 1.7x dearer;
  hard tasks 24 of 25 against its 22, 1.4x as fast, 1.5x dearer. Repeats 1.5x as fast, 1.4x dearer; 6 of 40 needed no model;
  1 wrong answer.

## How to measure
- G1 to G6: `python tools/goals.py`. Free, a second or two, reads stored results. New numbers need a new blind
  set, which costs about $2 to $5 and needs Alex's yes.
- One set against its registered limits: `python benchmarks/actions_v1/compare.py '<compass dirs>' '<browser_use dirs>'`.
  It leaves out "related" questions and marks read by hand, so it differs a little from `goals.py`.
- Hard set 1 (not in the table): the same command on `benchmarks/actions_v1/results/hard1_r1_*`.
- G7: `python -m pytest -q -n 3 tests/test_compass_asks_or_sends.py tests/test_user_approval.py`. Put this checkout and
  its `atlas/` first on `PYTHONPATH`, or an editable install can test another checkout's code. Known gaps are
  listed in `docs/RELEASE_1.3.0.md`.

## Not goals
- Looking faster (P5).
- 3x on tasks that already take a few seconds (26 Dec).
- Better numbers on retired sets (P2).

## History
- 29 Dec 2026, `52dd2861`: G1 95.1%, wrong 12, G2 2.09x, G3 2.96x, G4 1.38x and 1.37x, G5 36%, G6 1.54x, G7 75/75.
