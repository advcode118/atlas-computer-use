# actions_v22 preregistration (22 December 2026)

A small check of one thing: does Compass still give wrong answers from saved steps on pages where every row looks alike? Set 21 found three such answers on one hotel page, and the fix was made after that run.

- **Code under test:** the `compass/` and `atlas/` trees at the commit that adds this file.
- **Blind set (`tasks_v22.json`, 30 tasks, 6 families, 6 sites):** a list of lighthouses, a table of melting points, a small food table, shark profiles, a feed of articles and a list of World Series. In 5 of the 6 the value the task names is typed nowhere: it only says which row to read. One of them (who won the series) also needs two lines to be compared. Compass has never been run on these sites. Pinned by SHA-256 in `tests/test_compass_actions.py`.
- **Task shape:** per family 1 first visit, its exact repeat, one of the same shape, one reworded, one casual, each with a new value.
- **One arm only: Compass.** The budget for this work has no room for Browser Use again. So this set says nothing about how Compass compares, and is left out of every comparison.
- **Expected answers:** read with a scripted browser at freeze time. The grader and runner are unchanged; one replicate, 3 families at a time.
- **Passes if** no answer is wrong when read by hand. **Reported:** every wrong and unsure answer, times, and repeats that called the model.
- **Commitment:** one run, published whichever way it goes. The set is then retired.
