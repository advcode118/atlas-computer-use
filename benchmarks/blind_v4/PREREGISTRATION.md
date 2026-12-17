# blind_v4 preregistration (17 December 2026)

Written and hashed before any Compass or Browser Use run on these sites.

- **Why:** blind_v3 missed both speed bars (1.41x on learned and related questions together, 1.83x on related questions alone; the bar is 3x). The engine was then changed to answer first and write the reusable skill in the background. blind_v4 is the first blind measurement of that change. blind_v3 was not used for tuning; the practice set was `benchmarks/dev_v4`.
- **Code under test:** the `compass/` and `atlas/` trees at the commit that adds this file. No engine change between freeze and result.
- **Sites:** 20 public read-only sites that appear nowhere else in this repository's task sets. Dropped *before* freezing, without running either arm: PubChem, GBIF and ClinicalTrials.gov (a plain browser met a bot wall), NVD (its truth API timed out), WoRMS (down), InterPro (entry type not clearly shown), and script and package keys that no longer exist.
- **Tasks:** same shape as blind_v3. Two question types per site; per site 5 learn (3 of type A, 2 of type B) then 5 related tasks (1 reworded repeat, 2 new inputs, 2 new inputs with new wording). Every expected answer was visible on its canonical page in a real browser at freeze time. Four sites only show the answer after JavaScript runs (blind_v3 had five).
- **Arms:** Compass (with its Browser Use fallback) vs unmodified Browser Use 1.0.12. Same model (`gpt-6.1-sol`, medium; Compass uses low effort for its short steps), same 120 s limit, alternating order, two replicates, empty Compass memory per site per replicate.
- **Timing:** time is measured until the caller has the answer. Compass keeps writing the skill after that. The runner waits for it to finish before starting anything else, so it cannot slow Browser Use down, and the next question can use the skill. A user who asks a second question within those seconds would not get the reuse. Background seconds are logged and will be reported, and background model cost is counted in Compass's cost.
- **Grader:** the blind_v2 grader, unchanged.
- **Bars (same as blind_v2 and blind_v3):** no added wrong answers, completion within 3 points, 3x faster mean on everything after each site's first question and on related tasks alone, 60% reuse on related tasks.
- **Excluded rows:** only where the live truth could not be fetched, or an arm gave no answer because the site blocked it. Counts are reported.
- **Commitment:** one run, published whichever way it goes, together with every earlier blind attempt: blind_v1 was stopped early and retired after missing bars, blind_v2 (one question type per site, older code) passed all bars, and blind_v3 (two question types, v1.0.0) missed both speed bars. The set is then retired and never used for tuning.
