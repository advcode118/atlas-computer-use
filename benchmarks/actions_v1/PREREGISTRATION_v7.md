# actions_v7 preregistration (18 December 2026)

A seventh blind check, on the code that will be released as 1.1.1.

- **Why:** the first six sets ran before two changes: the key-free `act_*` tools (#298) and the new actions (#299: hover, scrolling, new tabs, dialogs, frames, upload, drag and drop). No blind set covers the new actions, and the sixth set's preregistration called itself the last one for this release, so this run is an addition, made because the code changed afterwards.
- **Code under test:** the `compass/` and `atlas/` trees at the commit that adds this file (the same as `main` at 09772245).
- **Blind set (`tasks_v7.json`, 22 tasks, 6 families, sites new to both arms):** BrowserStack's demo shop (filter by brand, add to the bag, subtotal), Automation Exercise (search, open, brand), the jQuery UI tabs demo (inside a frame), ScrapingCourse's endless list (scroll to a product, price), QA Playground (a link that opens a new tab) and LetCode (a button named in the task, then what the alert, confirm or prompt says). Several of these show adverts or a consent box; that is left as it is. Expected answers read with a scripted browser at freeze time, with neither arm run on these pages. Pinned by SHA-256 in `tests/test_compass_actions.py`.
- **Known weak spots of the set:** the new-tab heading is easy to guess and that family has no other values, so it mainly measures speed.
- **Arms, grader, bars, exclusions, failure analysis:** as in `PREREGISTRATION.md`, one replicate per arm (Compass first).
- **Release rule:** 1.1.1 ships if Compass gives no more wrong answers than Browser Use and at least as many right ones. The speed and cost bars are reported either way and do not block the release.
- **Commitment:** one run, published whichever way it goes, next to the first six.
