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
