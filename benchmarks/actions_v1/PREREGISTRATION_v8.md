# actions_v8 preregistration (18 December 2026)

An eighth blind check, for two fixes made after the seventh blind run (`PREREGISTRATION_v7.md`) came out slower and dearer than Browser Use.

- **Why:** on the seventh set both arms were right on 22 of 22, but on one shop Compass could not see an "Add to cart" built from a plain `<div>` nor tick a checkbox hidden under its label, ran out of turns and handed over to Browser Use. Compass now also lists the outermost element that shows the hand cursor and holds no control of its own, and ticks a covered checkbox through its label. Both have an offline test; the dev set is unchanged (24/24). The seventh set is retired; that one shop was rerun once as a diagnosis, which is not a result.
- **Code under test:** the `compass/` and `atlas/` trees at the commit that adds this file. This is the code to be released as 1.1.1.
- **Blind set (`tasks_v8.json`, 19 tasks, 5 families, sites new to both arms):** a coffee shop (drinks are drawings, not buttons), a WooCommerce shop, Tricentis Demo Web Shop (search, open, price), a movie shop and CommitQuality (filter a table). Chosen as ordinary shops and catalogues because that is where the gap was; all are practice sites that answer automated browsers (three other candidates showed a Cloudflare check or were down). Expected answers read with a scripted browser at freeze time, with neither arm run on these pages. Pinned by SHA-256 in `tests/test_compass_actions.py`.
- **Arms, grader, bars, exclusions, failure analysis:** as in `PREREGISTRATION.md`, one replicate per arm (Compass first).
- **Release rule:** as for the seventh set: no more wrong answers than Browser Use and at least as many right.
- **Reporting:** the site and README give the pooled result of all eight sets, the seventh included, and say how the sets differ.
- **Commitment:** one run, published whichever way it goes. No further set for this release.
