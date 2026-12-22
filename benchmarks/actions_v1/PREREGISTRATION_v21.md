# actions_v21 preregistration (22 December 2026)

Measures the speed and reuse work done after set 20, on sites that work has never seen. Set 20 was the baseline it started from.

- **Code under test:** the `compass/` and `atlas/` trees at the commit that adds this file. No change to them between this commit and the result.
- **Blind set (`tasks_v21.json`, 60 tasks, 11 families, 11 sites):** the V&A collections, RecipeTin Eats, the RHS plant finder, a mortgage calculator, a geometry calculator behind a menu, WordHippo, the Exoplanet Catalogue, TheTVDB, a nutrition database, a practice shop with a sign-in and a practice hotel. No earlier set, test or result in this repository uses these sites, and Compass has never been run on them. Pinned by SHA-256 in `tests/test_compass_actions.py`.
- **Task shape, as in set 20:** per family 1 first visit, its exact repeat, one task of the same shape, one **reworded** and one **casual** task, each with a new value. 5 families end with a **related** question on the same site. 22 of the 44 repeats are worded differently from the first visit.
- **Expected answers:** read with a scripted browser at freeze time, or computed (mortgage interest, checked against the page for two cases; volumes). Neither tool was run on these pages.
- **Sites left out while choosing:** those that blocked the scripted browser, showed a human check or asked for an account (Distance.to, AmphibiaWeb, Open Food Facts, Math Portal), and those with no clear single answer (Military Factory, Lighthouse Friends, FishBase). Bot checks are never worked round.
- **Arms, grader, exclusions, failure analysis:** as in `PREREGISTRATION.md`, one replicate per arm (Compass first, then Browser Use, nothing else running), 3 families at a time. The grader and runner are unchanged. Both arms use `gpt-6.1-sol`.
- **Bars, unchanged since set 18:** at least 95% as many right as Browser Use; first visits at most 1.25x its mean time and at most 1.2x its cost; repeats at least 3x faster on mean time and at least 3x cheaper.
- **Reported:** every wrong answer, mean and p90 time, first visits, repeats and related tasks apart, repeats that called the model. Set 20 and set 21 use different sites, so their times are compared as multiples of Browser Use, not in seconds.
- **Commitment:** one run, published whichever way it goes. The set is then retired and may be used for tuning.
