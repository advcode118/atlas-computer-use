# actions_v10 preregistration (18 December 2026)

A check of the changes made after 1.1.1 against the three biggest losses in the first nine sets: getting stuck, repeats that still called the model, and a model call only to say "done". Nothing here is released yet.

- **What changed:** a button is found by the product named in its card; the answer is read in the row or card of what the task names, or among what is shown; short values ("page 3") become gaps; form fields in addresses may hold other codes; the model may say where an unknown answer will appear and Compass reads it there under strict conditions; slow pages are waited for in code; text that takes clicks can be clicked by its words; a kind of task that got stuck goes straight to Browser Use for a day. Each wrong answer the retired sets brought up got a rule and an offline test.
- **Tuning:** the nine retired sets (161 tasks) were used as a practice set, so their numbers are not a result.
- **Code under test:** the `compass/` and `atlas/` trees at the commit that adds this file.
- **Blind set (`tasks_v10.json`, 28 tasks, 7 families, sites new to both arms):** BlazeDemo, Automation Test Store, Tealium's Magento demo, the paged table on the Test Automation Practice blog, Juice Shop product details, Wikipedia, TodoMVC's React build. Expected answers were read with a scripted browser at freeze time, with neither arm run on these pages. Pinned by SHA-256 in `tests/test_compass_actions.py`.
- **Arms, grader, bars, exclusions, failure analysis:** as in `PREREGISTRATION.md`, one replicate per arm (Compass first, then Browser Use, nothing else running).
- **Extra numbers reported:** runs that got stuck or were handed over, repeats that called the model, model calls only to confirm.
- **Commitment:** one run, published whichever way it goes. The set is then retired.
