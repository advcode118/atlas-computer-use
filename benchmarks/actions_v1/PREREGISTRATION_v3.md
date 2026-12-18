# actions_v3 preregistration (18 December 2026)

A third blind check, for two fixes made after the second blind run (`PREREGISTRATION_v2.md`) missed the 3x repeat bar.

- **Why:** on the second set Compass was more accurate than Browser Use (20/20 against 18/20) and 1.7x faster on first visits, but repeats were 2.4x faster, not 3x. Traces showed two causes. A link picked by a task value (a product name) opens an address whose id also changes (`prod.html?idp_=2`), and the check refused that page. A demo password printed on the page, not given in the task, stopped the route from being saved, so every repeat ran cold. Now a link picked by a task value may open an address whose numbers differ (nothing else may), and a password the page shows is read from the page on each replay (its place is saved, never the value). Both have offline tests. The first two blind sets are retired and were not rerun.
- **Code under test:** the `compass/` and `atlas/` trees at the commit that adds this file.
- **Blind set (`tasks_v3.json`, 16 tasks, 4 families, sites new to both arms):** GreenKart (two families: one item and two items), the React shopping cart demo, Boni García's Selenium web form. Expected answers read with a scripted browser at freeze time. Pinned by SHA-256 in `tests/test_compass_actions.py`.
- **Known before the run:** in the two-item GreenKart family the learn task reports the item count and the other two report the price, so they are a different question and are expected to run cold.
- **Arms, grader, bars, exclusions, failure analysis:** as in `PREREGISTRATION.md`, one replicate per arm (Compass first).
- **Commitment:** one run, published whichever way it goes, next to the first two blind results.
