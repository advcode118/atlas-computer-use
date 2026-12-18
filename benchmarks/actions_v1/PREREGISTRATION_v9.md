# actions_v9 preregistration (18 December 2026)

A ninth blind check. **It departs from the plan:** the eighth set's preregistration said there would be no further set for this release. The eighth set then failed the release rule (15 right against 19), so that code is not released. Two causes were fixed, and this set tests the fixed code. Running sets until one passes would flatter Compass if only the last were shown, so every set, the failed one included, stays in the published table and in the pooled result.

- **What changed:** (1) an element that carries its own click handler and holds no control of its own is now listed, named by the label inside it; the eighth set's coffee shop draws its drinks that way, with no hand cursor. (2) A visitor counter's ping to another site no longer counts as something sent, so a run that could not finish hands over to Browser Use instead of stopping. Any other POST still stops the hand-over. Both have offline tests; the dev set is unchanged (24/24). The seventh and eighth sets are retired; the two shops that failed were rerun as a diagnosis, which is not a result.
- **Code under test:** the `compass/` and `atlas/` trees at the commit that adds this file.
- **Blind set (`tasks_v9.json`, 20 tasks, 5 families, sites new to both arms):** AskOmDch (WooCommerce), Sweet Shop, a Magento 2 demo, One Shore's PrestaShop demo and Advantage Shopping (Angular, with picture tiles for categories). Expected answers read with a scripted browser at freeze time, with neither arm run on these pages. Pinned by SHA-256 in `tests/test_compass_actions.py`.
- **Arms, grader, bars, exclusions, failure analysis:** as in `PREREGISTRATION.md`, one replicate per arm (Compass first).
- **Release rule:** unchanged: no more wrong answers than Browser Use and at least as many right. If this set fails it too, 1.1.1 is not released without the owner's decision.
- **Commitment:** one run, published whichever way it goes.
