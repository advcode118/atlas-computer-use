# actions_v11 preregistration (18 December 2026)

The main task measurement for Compass 1.1.2: 30 new kinds of task, 120 tasks for each tool.

- **Why this size:** the earlier sets had 7 kinds of task or fewer, so each gave only a handful of first visits. This one gives 30 first visits and 90 repeats.
- **What changed since 1.1.1:** everything in `PREREGISTRATION_v10.md`, then: the result is read with a small text-only call in place of a full step; the last step of a task can say it is the last; searches whose box is redrawn, or that open a single hit, can be saved; a late answer is waited for in code; OpenAI's charge for writing to the prompt cache is now counted for both tools (it was missed before, so earlier published costs are somewhat too low for both).
- **Tuning:** 185 tasks from the ten retired sets and the local shop were used for practice, so their numbers are not a result.
- **Code under test:** the `compass/` and `atlas/` trees at the commit that adds this file.
- **Blind set (`tasks_v11.json`, 120 tasks, 30 families, sites not in any earlier set, recording or test in this repository):** shops (two OpenCart demos, Saleor, Hydrogen, Bagisto, the Oxylabs sandbox, a pet store, web-scraping.dev), two logins (QA Brains, OrangeHRM), tools (Base64, MD5, Roman numerals, unit converter, a to-do list, an accordion) and look-ups (TheMealDB, TheCocktailDB, the Minecraft, Old School RuneScape and Stardew Valley wikis, FileInfo, Flagpedia, two dinosaur sites, DaFont, SlackBuilds, NixOS packages, Brickset, the Rijksmuseum). Pinned by SHA-256 in `tests/test_compass_actions.py`.
- **Task shape:** per family 1 first visit, its exact repeat, then 2 tasks of the same shape with other values. In 10 families the last one is also reworded.
- **Expected answers:** read with a scripted browser at freeze time. Neither tool was run on these pages.
- **Sites left out while choosing, and why:** sites that refuse automated browsers or ask for an account (among them Open Food Facts, Lichess, Discogs, nopCommerce); archive.org, whose page is built from shadow DOM, which Compass cannot read yet; periodic-table.org and a text-to-hex page, where the scripted browser itself could not click the control. The archive.org choice favours Compass and is a known limit of it.
- **Known oddity:** the to-do site's counter is off by one, so those tasks ask what the counter says.
- **Arms, grader, exclusions, failure analysis:** as in `PREREGISTRATION.md`, one replicate per arm (Compass first, then Browser Use, nothing else running). 3 families at a time in each arm. No answer counts as not right.
- **Bars:** at least as many right as Browser Use and no more wrong; first visits at most 1.25x its mean time; repeats at least 3x faster on mean time; cheaper in total and at least 3x cheaper on repeats.
- **Reported:** mean and p90 time, first visits and repeats apart, cost per 100 tasks, stuck or handed-over runs, repeats that called the model.
- **Commitment:** one run, published whichever way it goes, as the main task result on the website. The set is then retired.
