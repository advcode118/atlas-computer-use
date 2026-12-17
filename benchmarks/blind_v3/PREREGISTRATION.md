# blind_v3 preregistration (16 December 2026)

Written and hashed before any Compass or Browser Use run on these sites.

- **Why:** blind_v2 ran before the adversarial hardening landed. blind_v3 measures the released code.
- **Code under test:** the `compass/` and `atlas/` trees at merge commit `1cc08134` (v1.0.0). No engine change between freeze and result.
- **Sites:** 20 public read-only sites that appear nowhere else in this repository's task sets. Debian packages, Lichess, Firefox Add-ons and JSR were dropped *before* freezing because a plain browser met a bot wall there. So this set does not measure bot-walled sites.
- **Harder than blind_v2:** each site mixes two question types (blind_v2 asked one), and some sites render the answer only with JavaScript (`client_rendered` in `tasks.json`).
- **Tasks:** per site, 5 learn (3 of type A, 2 of type B) then 5 related tasks (1 reworded repeat, 2 new inputs, 2 new inputs with new wording). Every expected answer was visible on its canonical page in a real browser at freeze time.
- **Arms:** Compass v1 (with its Browser Use fallback) vs unmodified Browser Use 1.0.12. Same model (`gpt-6.1-sol`, medium), same 120 s limit, alternating order, two replicates, empty Compass memory per site per replicate.
- **Grader:** the blind_v2 grader, unchanged.
- **Bars (same as blind_v2):** no added wrong answers, completion within 3 points, 3x faster mean on learned+sibling and on sibling tasks, 60% sibling reuse.
- **Excluded rows:** only where the live truth could not be fetched, or an arm gave no answer because the site blocked it. Counts are reported.
- **Commitment:** results are published whichever way they go. This set is retired after one run and never used for tuning.
