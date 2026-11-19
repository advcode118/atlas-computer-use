# Atlas: co-founder log

Live log of the site-map prototype (branch `t3/site-atlas`, worktree `C:\Users\epicd\Projects\cuo-atlas`).
Newest entries at the bottom. Each entry has a tag:
**DONE**: shipped and checked. **EXP**: experiment with real numbers. **INTERESTING**: worth a conversation.
**NOT**: tried, didn't work, or deliberately not done. **DECISION**: a call I made that you may want to overturn.
**DISAGREE**: two instructions conflict; I say which one I followed.

Plan, risks, versioning options and AWS design: [docs/PLAN.md](docs/PLAN.md).

---

## 2026-11-19 (overnight run)

**DONE: OpenAI key check (priority 1).** No key in the environment, but the stored copy at
`~/.cu-optimisation/openai.key` is live (GET /v1/models = 200). Models reachable: `gpt-6.1-sol`, `gpt-6.2-sol`,
`gpt-6-luna` (and others). Nothing to ask for.

**DONE: overnight needs list (priority 2).** Everything I need, with what I'm doing if you don't answer:

| # | Need | Status / default if no answer |
|---|---|---|
| 1 | OpenAI key | Have it (stored copy, live). |
| 2 | Spend cap | Hard cap in code: **$15.00 USD** on its own ledger `~/.cu-optimisation/openai-spend-atlas.json`. Spend stops when the cap is reached. |
| 3 | `gpt-6.2-sol` price | No public price found. I'm assuming **$5 in / $25 out per Mtok** (2.5× 6.1-sol) so the ledger overestimates rather than underestimates. **Please confirm the real price.** |
| 4 | Two target sites | **books.toscrape.com** (a sandbox built for scraping) and **en.wikipedia.org** (real, very varied pages, JSON search API under the page). Not chosen: HN (robots asks for 30 s between requests), GOV.UK (robots disallows search), Instagram/LinkedIn/Amazon (needs sign-in and is against their ToS for automation). |
| 5 | Site logins | **None used.** I don't need or want your credentials for this run. |
| 6 | Spider repo | Cloned read-only to `C:\Users\epicd\Projects\spider-readonly` to study it. Not modified, and no code copied (AGPL, see PLAN §License). |
| 7 | Playwright + Chromium | Installed (playwright 1.64.1, chromium-1255). Nothing to do. |
| 8 | Machine awake overnight | Assumed: plugged in, with sleep off. If Windows sleeps, the run pauses. |
| 9 | Git | Work goes on the new branch `t3/site-atlas` only, with **local commits and no push**. See DISAGREE below. |
| 10 | AWS | Not needed (design only, not built). |

**DISAGREE: "wait for answers" vs "try not to get stuck".** Priority 2 says wait for answers, but your closing note
says you'll be away overnight and I shouldn't get stuck. The only blocking item, the key, is already in hand, and
every other item has a safe default above. So I'm **carrying on with the defaults**. If any default is wrong, the
work that depends on it is small and I'll call it out.

**DISAGREE: budget currency.** The BUILD section says "15 pounds", the priority list says "about 15 dollars". I'm
using the stricter one: **$15 USD** (about £11.80). It's a cap, not a target. I'll spend on experiments that
answer a question, not to reach the number.

**DISAGREE: "do not commit, push".** I read this as "do not commit to, push to, or modify the Spider repo", since you
then said I can work on a branch of the CU repo. So I commit locally on `t3/site-atlas` and **never push**. If you
meant no commits at all, `git reset --soft main` on that branch puts everything back to uncommitted.

**DECISION: build a standalone package `atlas/` in the CU repo, not a Spider fork.** Reasons: (a) the brief says
don't modify Spider; (b) Spider runs on Anthropic, and this budget is OpenAI; (c) AGPL. I reuse Spider's *ideas*
(record once, find the request under the page, heal on change, "LLM only names things, code checks") but none of
its code.

**DONE: crawler + page digest (no model).** `atlas/crawl.py` + `atlas/digest.js`. For each page, the browser computes
candidate selectors (repeated item groups, key/value tables, short text leaves, forms, link groups) and a
structural "skeleton" (tag.class / tag#id tokens) for clustering. JSON/XHR traffic under the page is recorded with
its key structure. GET search boxes are **probed**: the crawler types a sample term and records the requests fired.

**INTERESTING: the probe finds the no-click tier on Wikipedia.** Typing "Alan Turing" in the search box revealed
`GET /w/rest.php/v1/search/title?q=…&limit=10` (JSON: `pages[].title/description`). That's the Spider idea
(the request under the page) found automatically with no recording step.

**INTERESTING: generated IDs are an over-specification trap.** Wikipedia's Parsoid gives elements ids like `mwAQ`
or `mwDHw` that look stable but differ on every article. A map that stores `p#mwWg > sup` works on one article
and fails on the next one (exactly the Instagram risk R1). Handled two ways: a generated-id filter in the digest,
and (stronger) cross-instance stability in clustering plus held-out verification, so heuristics aren't the only
defence.

**NOT: first probe attempt.** Wikipedia replaces its search `<input>` with a Vue widget on focus, so typing into the
original selector timed out. Fixed by typing into whatever has focus after the click. Expect this on other
modern sites.

**DONE: clustering into templates (no model).** `atlas/cluster.py`. Pages are grouped by URL shape, then split by
DOM skeleton. A URL pattern is derived per template (`/catalogue/{p}/index.html`, `/wiki/Category:{p}`). Selectors
present on ≥80% of instances become the template fingerprint. **Connectors** (A→B link groups) come from the link
graph, with no model involved. Result: books, 27 pages → 2 templates (listing, product), 9 connectors. Wikipedia,
30 pages → 4 templates (main page, category, article, plus a "…_Day" variant), 30 connectors.

**EXP: how to decide "same template" (the over/under-specification knob).** Measured on 30 Wikipedia pages:
- Raw skeleton Jaccard can't separate the main page from an unusual article: worst article-article 0.36, main-article 0.37.
- **Containment** works: does the page hold ≥90% of the tokens that 70% of the template's pages share? Articles
  score 0.92–1.0, the main page 0.87, a disambiguation page 0.76.
- A second rule handles **optional sections**: a page also stays if ≥92% of *its* tokens are in the core, i.e. it
  only lacks optional parts.

**INTERESTING: optional sections are the Instagram problem in miniature.** On books.toscrape.com some product
pages have a server-rendered "Products you recently viewed" strip and others don't. Without the subset rule, the
one clean product page split off as its own template (over-specified). I first blamed my crawler's session state.
**That was wrong**: raw `curl` shows the variation is in the site. I kept the fresh-context-per-page fix anyway,
since it's correct hygiene.

**INTERESTING: URL patterns can be over-specified too.** Two pages ending `_Day` produced a template `/wiki/{p}_Day`.
Fix: shared prefixes and suffixes generalise only with ≥3 examples (namespace colons like `Category:` excepted). With
3 "Day" pages (a crawl bias from the main page's "On this day" box), it still learns `{p}_Day`. **Flagged, not
solved**: the honest answer is that 30 pages can't tell a layout variant from a URL family. Production should
classify by URL *and then* confirm by DOM (designed in `stale.py`).

**NOT: crawl prioritisation bugs (fixed).** Treating titles with dots (`W._S._Gilbert`) as filenames, and titles
with colons (`Elon_Musk:_…`) as namespaces, made the crawl chase "novel" URL shapes instead of the seeds.

**DECISION: Opus subagent for the eval harness.** (You OK'd subagents.) It writes 24 tasks with ground truth from an
*independent* channel (raw-HTML regex for books, MediaWiki API for Wikipedia), the one-shot/2-3-shot baseline arm
and the runner. It writes the tasks without seeing any map, to limit overfitting (risk R10). I build the mapper
side in parallel.

**DECISION: models.** You asked for 6.1 Luna and Sol. **This key has no `gpt-6.1-luna`** (Luna options are
`gpt-6-luna` and `gpt-5.6-luna`). I'm testing `gpt-6-luna`, `gpt-6.1-sol` and `gpt-6.2-sol`, all at effort `medium`.

**DONE: end-to-end mapping of both sites (real runs, `gpt-6.1-sol` sub-agents).**

| Site | Pages crawled | Templates | Elements kept | Connectors (labelled) | Site actions | Map cost | Wall time |
|---|---|---|---|---|---|---|---|
| books.toscrape.com (v3) | 27 | 2 (catalogue, book detail) | 12 | 11 (7) | 0 (site has no search) | $0.024 | ~70 s crawl + ~25 s label + verify |
| en.wikipedia.org (v1) | 30 | 4 (main page, category, article, "…_Day" variant) | ~30 | 51 (20) | 2: **search API** (no browser) + search form | ~$0.04 | ~75 s crawl + ~40 s label + verify |

Maps: `atlas/maps/<site>/v<N>.json` (also in SQLite `atlas/data/atlas.db`).

**INTERESTING: verification + relaxation is what makes maps tolerant (the Instagram question), with numbers.**
The sub-agent saw only 2 article instances and picked `table.infobox.biography` (a person's infobox). On the 8
crawled articles it worked on **12%**. Code relaxed it to `table.infobox`, which works on **100%**. Lists the
sub-agent picked from one article's generated ids were **dropped at 0%** instead of being stored. Without
held-out checks, the map would have looked fine and failed on the next article.

**INTERESTING: a third kind of over-specification: the value is inside the selector.** Book ratings are
`class="star-rating Three"`. The sub-agent stored `p.star-rating.Three`, and it "verified" at 100% because other
pages show *some* 3-star book in their recently-viewed strip, so it read the wrong book. Fix in code: class
tokens that differ across instances at the same position are values, so they're dropped (`Three`) and the selector is
anchored under the page's main block → `div.col-sm-6.product_main p.star-rating`.

**EXP: first runtime tasks (books, `gpt-6-luna` planner).** After two fixes, each task takes **1 model call,
~4–6 s end to end (most of it browser), ~$0.0002, lookup 1.3 ms**. The fixes: the planner may start "where the user
is", and answers over lists need `find`/`min_by`/`count`, enforced in code before anything runs. Correct:
"Sharp Objects in Mystery = £47.82", "Poetry has 19 books", "A Light in the Attic = Three stars", "UPC of
Soumission". Plans that don't fit the map are rejected *before* running (wrong page kind, unknown field, `get` on
a list), and the error goes back for one repair call.
