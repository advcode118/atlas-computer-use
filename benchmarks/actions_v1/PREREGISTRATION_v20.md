# actions_v20 preregistration (22 December 2026)

A baseline of `main` after PRs #322 to #328, taken **before** a round of speed and reuse work. It shows where time and money go on sites nobody tuned for. A second set on other new sites (v21) will measure that work once it is finished.

- **Code under test:** the `compass/` and `atlas/` trees at the commit that adds this file, which are those of `main` at `8af1de6c`.
- **Blind set (`tasks_v20.json`, 59 tasks, 11 families, 10 sites):** two practice shops (a cart, a search box, book pages), two calculators, a phone database, Companies House, Wikivoyage, uboat.net, BBC Good Food and Transfermarkt. No earlier set, test or result in this repository uses these sites. Pinned by SHA-256 in `tests/test_compass_actions.py`.
- **Task shape, changed since set 19 to be closer to real use:** per family 1 first visit, its exact repeat, one task of the same shape with another value, one **reworded** task and one **casual** task ("how big is the battery in the Sony Xperia 5 II, in mAh? check ..."), each with a new value. So 22 of the 44 repeats are worded differently from the first visit, against 7 of 63 in set 19. This makes "repeats 3x faster" harder than before. 4 families end with a **related** question on the same site.
- **Expected answers:** read with a scripted browser at freeze time, or computed (BMI; compound interest, checked against the page for one case). Neither tool was run on these pages.
- **Sites left out while choosing:** those that refused the scripted browser or showed a human check (among them Peakbagger, Structurae, Mindat, Genius, AllMusic, Screwfix, Hill Bagging), one that limits visits (Skyscraper Center) and those where the script reached no clear answer.
- **Arms, grader, exclusions, failure analysis:** as in `PREREGISTRATION.md`, one replicate per arm (Compass first, then Browser Use, nothing else running), 3 families at a time. The grader and runner are unchanged.
- **Bars, unchanged since set 18:** at least 95% as many right as Browser Use; first visits at most 1.25x its mean time and at most 1.2x its cost; repeats at least 3x faster on mean time and at least 3x cheaper.
- **Reported:** every wrong answer, mean and p90 time, first visits, repeats and related tasks apart, repeats that called the model.
- **Commitment:** one run, published whichever way it goes. The set is then retired and may be used for tuning.
