# Handoff, 19 December 2026

**Update, night of 19 December:** PRs #317 and #318 are merged and blind set 19 was run once. It passes every bar: 88 right and 2 wrong against 90 and 0, first visits 0.59x the time and 0.85x the cost, repeats 3.83x faster and 9.91x cheaper (`RESULTS.md`, "Set 19"). Both wrong answers are one fault: a label printed under its value was not used, so a saved position was read on another page. Spent: $74.523435 of $100. Next: fix that fault, then the owner decides on the release.

**Update, evening of 19 December:** work is back on the first PC. Steps 1 to 8 below are done. PR #315 is merged, and blind set 18 was run once: 90 right, 0 wrong and 4 unsure against 91, 3 and 0, first visits at 1.00x the cost, repeats 4.87x cheaper but only 2.58x faster. It misses the repeat-speed bar, so there is no release (`RESULTS.md`, "Set 18"). Spent: $72.499148 of $100. Next: fix what set 18 showed, then a new set on new sites, with the owner's go for its cost. The rest of this file is as written at the handoff.

## Goal
Ship the next Compass release (after 1.1.2) once one fresh, preregistered blind set passes every bar. PRs #304 to #314 are merged: the interaction layer, signed-in sessions with approval guards, composable route pieces, and the fixes found by sets 12 to 17.

**Bars from set 18 on** (relaxed for accuracy and cost on 19 December; sets 1 to 17 are not rescored):
- Accuracy within 5% of Browser Use. Wrong answers are still reported openly.
- First visits: at most 1.25x its mean time and at most 1.2x its cost.
- Repeats: at least 3x faster and at least 3x cheaper.

## Where it stands
- **Set 17 (last blind set, 89 pairs after exclusions):** Compass 86 right, 0 wrong, 3 unsure; Browser Use 87, 1, 1. First visits 14.7 s against 16.1 s (0.92x, passes). Repeats 6.8 s against 16.6 s (2.44x, **misses 3x**), 3.47x cheaper (passes). First-visit cost $0.493 against $0.375 (1.31x, **would miss 1.2x**). Details: `RESULTS.md`.
- **Live pass at `9e6b16c3` on retired sets 14 to 17:** 394 right, 0 wrong, 11 unsure of 405 (9 are confirmed Cloudflare checks, 2 likely). Tuning data only.
- **On this branch, not in `main`** (`2e1e8193`): 23% fewer prompt tokens per page on nine real start pages; a table row named by the task beats the page heading as the answer's place; a repaired reading learns that row too; a letter in a two-word link ("M Index") becomes a value even if the model did not name it; a button covered by the page's own layout is pressed with the keyboard, never past a dialog; a saved suggestion is described to the router without one value's words.
- **Tests:** Compass suites 208 passed, 1 failed. The failure (`test_blind_v1_manifest_integrity`) is a Windows line-ending hash check that passes on CI's Linux. Six of the eight selected tests fail on the old code, as they should. CI has not run on this branch yet.
- **Not done:** no live run of `2e1e8193`. One was started and stopped at its commit check before any task, so it cost nothing.

## Setup
```bash
git clone https://github.com/advcode118/atlas-computer-use.git && cd atlas-computer-use
git checkout compass/leaner-pages
python3 -m venv .venv && . .venv/bin/activate      # Python 3.11 or newer; node on PATH
pip install -e '.[dev,all]' pytest-xdist && playwright install --with-deps chromium
export PYTHONPATH="$PWD:$PWD/atlas" PYTHONUTF8=1
pytest -n 5 -q tests/test_compass*.py
```
- **OpenAI key:** `OPENAI_API_KEY`, or the file `~/.cu-optimisation/openai.key`. Never commit or print it.
- **Spend ledger:** `~/.cu-optimisation/openai-spend-compass-v1.json`, cap $100, spent $67.924667. Copy the file from the old machine before any paid run. If that is not possible, start it as `{"cap_usd": 100.0, "spent_usd": 67.924667, "reservations": {}, "calls": []}`. Spend from one machine only; two ledgers would break the cap.

## Next steps
1. Open a PR for this branch if there is none, and get CI green.
2. Live pass on retired sets, about $1 each: `python benchmarks/actions_v1/dev/livepass.py out/17 "" 17`, then 16 and 13. Any wrong answer is fixed before merging. Check that Webmineral, Stadium Guide and Zip-Codes.com repeats now use no model call, and that the `learn` rows cost clearly less than in `results/blind17_r1_compass_1219_121817`.
3. If first visits still cost more than about 1.1x Browser Use's in set 17 ($0.375 for 21), cut the prompt further. Input drives it: about 5,000 tokens a call, up to 160 elements (`MAX_ELEMENTS`) and 5,000 + 2,500 characters of text in `compass/actions.py`. Output is only 8%.
4. Merge, then branch `compass/set18` from `main`.
5. Change the `bars` in `compare.py` to the ones above for set 18. Leave published JSON files alone.
6. Build set 18: about 22 families on sites no earlier set, test or result uses. Read answers with `dev/recon.py`, write `tasks_v18.json` with `dev/build_set.py` (it reproduces `tasks_v17.json`), write `PREREGISTRATION_v18.md` after `PREREGISTRATION_v17.md`, and add the SHA-256 pin in `test_blind_action_set_is_pinned`. Commit and push before the run.
7. Run once, with nothing else running on the machine, Compass first:
   ```bash
   python benchmarks/actions_v1/run.py blind18_r1 --set blind --arm compass --tasks benchmarks/actions_v1/tasks_v18.json --workers 3 --cap 4
   python benchmarks/actions_v1/run.py blind18_r1 --set blind --arm browser_use --tasks benchmarks/actions_v1/tasks_v18.json --workers 3 --cap 5
   python benchmarks/actions_v1/compare.py <compass_dir> <browser_use_dir> > benchmarks/actions_v1/results/blind18_compare.json
   ```
8. Publish the result whichever way it goes. Only if every bar passes: release PR (RESULTS, SPEND, README numbers, `MAIN` and `OLD_SETS` in `web/build.py`, version). Ask the owner before a PyPI publish or a website deploy.

## Rules that hold
- `grade()` in `run.py` is frozen. A set is retired after its one run; fixes are never tested on it as a result.
- Bot checks are never worked round. A blocked site is excluded for both tools, and it is said when that favours Compass.
- No force-push to `main`, no `--admin` merges, no secrets in the repo. Do not touch the pinned old ledgers.

## Tried, and what came of it
- Sets 12 to 17 each missed at least one bar. 12, 13 and 15: wrong answers, 13 and 15 also repeats under 3x. 14: four tasks without an answer. 16: one wrong answer and one advert frame that made a 338,908-token prompt (fixed). 17: repeats too slow.
- Set 17's slow repeats came from values the saved route could not change (menus, run-on cards, suggestions, lettered indexes). #314 and this branch fix all but a currency code in the middle of a line (World Statesmen, one short model call).
- Fine-tuning a local model was considered and advised against.
- Still untested: signing in on a live website. The sign-in tests use the local fixture shop.
- The old PC blue-screened (0x133) during set 17's first Browser Use run. Keep to 3 browsers at a time.
