# actions_v1 preregistration (17 December 2026)

The first measurement of Compass browser actions (`Compass.act`): doing things on a site, not only reading it.

- **Code under test:** the `compass/` and `atlas/` trees at the commit that adds this file. No engine change between freeze and result.
- **Practice set (`dev`, 24 tasks):** a local shop with real server state (`fixture.py`: sign in, cart, settings, a client-side todo list), the-internet login, TodoMVC and the Practice Test Automation login. All tuning happened here.
- **Blind set (`blind`, 28 tasks, 7 families):** Sauce Demo cart and checkout, Quotes to Scrape login then a tag page, Web Scraper pagination, Books to Scrape categories, Expand Testing login, the Selenium web form. None of these sites was opened by either arm before this run. Expected answers were read from the sites' static pages (or the login endpoints) at freeze time. The blind task list is pinned by SHA-256 in `tests/test_compass_actions.py`.
- **Task shape:** per family 1 learn task, its exact repeat, then 2 tasks of the same shape with other values (one family member is reworded in 3 families). Some same-shaped tasks end differently on purpose (a wrong password), so a replay must notice that its route led elsewhere.
- **Arms:** Compass (`act`, low effort, Browser Use fallback on) vs unmodified Browser Use 1.0.12 (medium effort). Same model `gpt-6.1-sol`, same 180 s limit, sending data approved for both (`commit_approved=True`; Browser Use has no such gate). Empty Compass memory per family per replicate. Two replicates, alternating arm order.
- **Grader:** `grade()` in `run.py`, fixed before this run: the expected answer must appear token-bounded in an answer of at most 300 characters (prices compare as numbers). No answer is "unsure", not "wrong".
- **Bars (set by the user):**
  1. *More accurate than Browser Use:* at least as many right and no more wrong. "More accurate" is claimed only if strictly more right or strictly fewer wrong.
  2. *Competitive first visit:* Compass mean time on learn tasks at most 1.25x Browser Use's on the same tasks.
  3. *3x on repeats:* Browser Use's mean time on exact, same-shape and reworded tasks is at least 3x Compass's.
  4. *Cheaper:* Compass costs less in total, and at least 3x less on repeats.
- **Excluded rows:** only where a site was down or showed a human check to an arm. Counts are reported. Captchas and bot walls are out of scope and are not scored.
- **Failure analysis:** every Compass row that is not right gets a class from its trace (`first_step`, `mid`, `late`, `misunderstanding`, `external`, `safety_stop`); every check that failed on a replay is listed with what the page showed instead.
- **Commitment:** one run of two replicates, published whichever way it goes. The set is then retired and never used for tuning.
