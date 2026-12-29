# Compass: how we decide

_When two principles apply, the higher one wins. **Decided** ones are Alex's own words or decisions, with the
date. **Proposed** ones are read out of the project's history and are not agreed yet: use them to frame a
recommendation, never to settle a choice. Drafted 29 Dec 2026, not yet tested on held-back decisions._

## Decided

### P1. Nothing final happens without the user's own yes
When an app can't show the user a question, refuse to buy, post, book or delete rather than trust the agent's
word, even though the task then fails. Say so where people will see it.
Seen in: 21 Dec, #328, #389, #413. Not for: saved read-only steps on pages that post by themselves when opened (24 Dec).

### P2. Only sites we have not worked on count as proof
When claiming a gain, use a fresh set registered before the run, over sites we tuned on, even though it costs
money and often fails. Run it once and publish it either way.
Seen in: sets 23 to 27, #447 (1.38x on tuned sites, 1.00x on new ones). Not for: choosing what to try next.

### P3. Put the unflattering number beside the flattering one
When a headline is true but narrow, print what it leaves out right next to it, even though it sells less.
Seen in: 23 Dec audit (#381, #382), 26 Dec "3.6x on the same job" shown with 2.1x over all repeats.

### P4. Repeats come before first visits
When speeding up one slows the other, choose repeats, within the first-visit limits in `GOALS.md`. A repeat of
an unchanged task that calls the model is a fault to look into.
Seen in: 1 Dec, bars of 19 Dec. Not for: easy tasks that are already very fast (26 Dec).

### P5. Real gains over things that look good
When a feature only makes Compass look faster or fuller, leave it out, even if it would demo well.
Seen in: 21 Dec, no cosmetic "looks faster" features or dashboards.

### P6. Blame ourselves unless we can show otherwise
When a run fails, count it against us unless the run or a live check shows that the site was down or blocks
everyone. Never get round a bot check to turn a failure into a pass.
Seen in: 21 Nov.

## Proposed

### P7. No answer beats a wrong one, and a slow answer beats both
When a faster route can return a wrong answer marked verified, drop the route, even though repeats stay slower.
A check that only makes Compass stricter must also show which right answers it now refuses.
Seen in: #425 to #429 and #445 dropped; 30 Nov, stricter checks broke tasks that used to work.

### P8. Two failed reviews for one reason end the patching
When a second review finds the same kind of fault, take the rule out or drop the idea instead of adding
another rule, even though the work so far is lost.
Seen in: #424, #429 and #445, each reviewed 10 to 15 times and none merged; approvals got sound only when a
rule was removed (25 Dec).

### P9. Fix what is on main before guarding against it
When a saved route goes wrong, repair how the page is read over adding a check on replay, because each new
check makes routes be learned again, and learning again is another way to a wrong answer.
Seen in: 26 Dec, #424 dropped; #448, 11 lines, merged.

## Agents decide alone
- Commits, pushes to a working branch, draft PRs.
- Simple fixes for failures that are ours (21 Nov).
- Model effort, chosen by results and kept the same within one claim run (8 Dec).

## Ask first
- Any paid run, each time.
- Merging to main, releases, website deploys, closing or commenting on PRs.
- Changing a target in `GOALS.md`, a grader, or the rules of a registered set.
- Moving anything from Proposed to Decided.
