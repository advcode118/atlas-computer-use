# Compass held-out v11: rules fixed before any paid run

**Why.** Compass looked far ahead on v9 and v10. Both sets only kept questions that an agent had already solved, and the warm
pass repeated each question word for word. v11 asks whether the lead survives harder questions and new wording.

**Set.** 30 families, written by five sealed agents that had no access to Compass, its traces or its failures. The engine was
frozen and on GitHub before they started (`ENGINE_FREEZE_v11.md`, tag `v11-freeze`, without PR #191). Each family has a base
question, a reworded one (same key) and a sibling (same site and kind of question, other target, own key).
- 11 hard (several pages, filters, pagination, near-duplicate or late values), 17 plain, 2 about something that is not there.
  If a kind runs short it is filled from another, hard first.
- Keys were read from the live pages by the author's script, then checked on the pages by a separate agent. **No question was
  dropped because an agent could not solve it.** Every dropped family is in `dropped.json` with its reason.
- No question needs an approval or a form that sends something.

**Arms.** `gpt-6.1-sol` at medium effort, 300 s per question, same grader, no fallback model, one at a time in one process.
| Arm | How |
|---|---|
| Compass | frozen pilot engine, `ATLAS_COMPASS_ENGINE=pilot` |
| Playwright MCP | 0.0.84, page snapshots cut at 16,000 characters as in v7 to v10 |
| Browser Use | 1.0.6, local Chromium, no cloud, no web search |

**Order.** `run.py`: cold (base questions), exact (the same again), reworded, sibling. Within a tier each family goes to all
three arms in turn and the arm that starts rotates. Compass keeps its own store across tiers; the others keep nothing, as
they ship.

**What counts as opened, for every arm.** A page whose main document, or a request made by the arm's own code, came back with
a status under 400 (`compass/pagelog.py`). Error pages never count.

**Verdict per tier** (`score.py`). Cold is judged exactly like the warm tiers.
- *Best rival:* most passed, then fewest wrong, then cheapest, in that tier.
- *Compass wins* when it has no more wrong answers than the best rival **and** at most 75% of its mean time, median time and
  total cost. The rivals' browser start is taken off their times; Compass's is not.
- *Compass wins outright* when that holds against both rivals and it also passed at least as many questions as each.
- Passed, wrong, abstained and "right, but a required page was not proven" are separate numbers. Only passed is a success.
- Results are also split by hard, plain and absent. Ratios give the mean first, with a 95% interval from resampling tasks.
- Expected beforehand: Compass replays only an identical question. Reworded and sibling questions are solved afresh, with up
  to two earlier programs from the same site shown as hints.

**Money.** Hard cap $15 for everything. A tier starts only if 1.25 times the dearest tier so far still fits. If one more tier
fits but not two, the reworded tier is skipped, because the sibling tier is the real test.

**No second chances.** No key, grader or engine change after the lock. If a key turns out wrong, it stays as it is in the
score and is named in the report. Only a provider outage or a crash of the runner is resumed, and the report says so.

**Limits.** 30 families is a small sample with one run per condition. The tiers run on the same day. Prompts of the rivals are
the ones used since v8.
