# actions_v2 preregistration (18 December 2026)

A second blind check, for fixes made after the first blind run (`PREREGISTRATION.md`) missed the 3x repeat bar.

- **Why:** on the first blind set every answer was right in both arms, but Compass repeats were about 2x faster than Browser Use, not 3x. Its traces showed why: a target renamed by an earlier step in the same batch made Sauce Demo routes unsaveable; addresses were compared encoded against typed values; a user name that is also part of a host name was made a template gap; one-character values in addresses were never gaps; list answers ("the second book") were saved as fixed text; one-word lines (carousel items) were used as step evidence. Each has an offline test. The first blind set is retired and was not rerun.
- **Code under test:** the `compass/` and `atlas/` trees at the commit that adds this file.
- **Blind set (`tasks_v2.json`, 20 tasks, 5 families, all sites new to both arms):** UI Testing Playground sample app login and text input, the GlobalSQA banking demo (log in, deposit, read the balance), Demoblaze cart total, Katalon CURA appointment booking. Expected answers were read with a scripted browser at freeze time. Pinned by SHA-256 in `tests/test_compass_actions.py`.
- **Known before the run:** CURA's demo password is shown on its login page, not given in the task. Compass never stores a password that the task did not give, so that family cannot save a route and its repeats run cold. The task stays as written.
- **Arms, grader, bars, exclusions, failure analysis:** as in `PREREGISTRATION.md`, with one replicate per arm (Compass first).
- **Commitment:** one run, published whichever way it goes, next to the first blind result.
