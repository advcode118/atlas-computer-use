# Atlas launch plan

Launch Atlas as a product with an MCP interface, soon-ish.

**Status:** 23 Nov 2026. Related draft: [PR #118](https://github.com/advcode118/atlas-computer-use/pull/118) (failure bundles + nightly replay).

## 1. Fix the replay scripts

- Six scripts return the browser tab title instead of the on-page heading:
  - dev.mysql.com: ENUM type section; JSON data type section (two wordings)
  - archlinux.org: nginx stable package page (two wordings); Apache package page
- shakespeare.mit.edu, full text of Hamlet: returned "Hamlet: Entire Play" (19 characters) against a 20–88 band from a 40-character saved answer.
- Fix the scripts. Do not loosen the answer-format check.
- In progress on #118.

**Done when:** those seven scripts are fixed, and the answer-format check is unchanged.

## 2. Let the nightly replay job run

- Run the nightly job for several nights.
- Collect real failure bundles from those runs.

**Done when:** several nights of sweeps have landed, with bundles available to review.

## 3. Close the feedback loop

- Review bundles and group failures by cause.
- Patch the agent or prompts from those groups.
- Make bundles feed map or prompt updates automatically, rather than by hand.

**Done when:** bundles feed map or prompt updates automatically, rather than by hand.

## 4. Harden maps against layout shifts

- Make maps more tolerant of layout changes.
- Goal: more tasks survive without a re-map.

**Done when:** more tasks survive layout shifts without a re-map.

## 5. Expand the task set

- Grow the task set beyond the sites already tuned (dev3).
- The new15 set showed a gap.

**Done when:** the task set extends past the tuned sites, addressing the gap new15 showed.

## 6. Build the MCP server / thin interface

- Someone outside the repo can point Atlas at a site and get a result.
- They should not need to touch git or config.

**Done when:** an outsider can point Atlas at a site and get a result without touching git or config.

## 7. Product infrastructure

- Stable paid hosting for the map library and replay cache.
- Simple auth so each user's maps stay separate.
- Pricing tied to something measurable (tasks replayed or sites mapped).

**Done when:** hosting, per-user map isolation, and measurable pricing are in place.

## 8. Map retention

- Version maps per site.
- Keep only the latest version that passes replay.
- Delete older versions automatically.

**Done when:** only the latest passing map version is kept per site, and older versions are deleted automatically.

## Ground rules

- Don't loosen grading or grounding. The one approved change so far (grader reads up to 200,000 chars of page text instead of 8,000, every arm, 23 Nov 2026) is recorded in [DECISIONS.md](DECISIONS.md), with the tunable limits to revisit, such as the 60 s first-visit crawl budget.
- heldout4 stays sealed until a final check.
- Draft PRs for code, reviewed before merge.
- No paid runs without Tom's go.
