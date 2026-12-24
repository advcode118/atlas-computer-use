# Atlas: durable site maps, one-shot Playwright from a map

Status: prototype, local only. Live progress: [../LOG.md](../LOG.md).
Tags: **SPECULATIVE** = not measured yet; the reason is given next to it.

## 1. Goal in one paragraph

Today an agent drives a site with one LLM-written script (one-shot), and falls back to 2–3 shots. Each shot pays
for page context and a model call. Atlas pays once per site: the first visit builds a **map** (page templates,
connectors between them, actions with grounded selectors and any JSON endpoint under the page), stores it as a
versioned record, and reuses it. A later task becomes: **look up** the relevant actions (no model), one small model
call to fill in parameters, **generate** a Playwright script from the map (no model), and run it. When the site
changes, a cheap **staleness check** (DOM + network fingerprints) catches it, and only the broken templates are
re-mapped, into a new version you can roll back.

## 1b. Status after the overnight run (19 Nov 2026)

| Brief item | Status | Where |
|---|---|---|
| (1) Mapping, not over/under-specified | **Built + measured.** URL shape × DOM-containment clustering, optional-section rule, held-out verification, selector relaxation (`table.infobox.biography`→`table.infobox`: 12%→100%), value-token stripping (`p.star-rating.Three`), field uniqueness | `cluster.py`, `verify.py` |
| (1) Staleness via DOM/network | **Built + demoed** (fresh / drift / broken per template, fingerprint + selector + endpoint-shape checks, simulated redesign) | `stale.py`, `simulate.py` |
| (1) Versioning, rollback, flagged uncertainty | **Built (option A)**: immutable versions, candidate→active after verify, rollback, per-template diffs, `uncertain[]` notes; also used for a no-model schema migration | `store.py` |
| (2) Fast lookup | **Built**: FTS5 actions + pages/links ≈ 1–7 ms; URL→template regex ≈ 2 ms | `lookup.py` |
| (3) Playwright generation from maps | **Built, two ways.** Deterministic codegen (plan DSL; covers ~28% of dev3 by construction) and **model-written scripts** grounded in the map, checked in code and by a verifier, repaired ≤ 3×, reused with 0 calls once verified. Opus: 37/40 on dev3, 0 false accepts. See `docs/CODEGEN_REVIEW.md` | `codegen.py`, `scriptgen.py`, `rt.py`, `generated/` |
| (4) Sub-agents per chunk | **Built**: one model call per template in parallel; code-enforced grounding | `agents.py` |
| (5) Co-founder log | **Kept live** | `LOG.md` |
| Two sites, real outputs | **Done**: books.toscrape.com, en.wikipedia.org, then 30 CU dev3 sites | `maps/` |
| Login states (day 2) | **Built + demoed**: one map per (site, login state), cookies from a storage-state file or Spider's session store, safe signed-in crawl, private export, `auth_expired` instead of heal | `auth.py`, `eval/auth_demo.py` |
| Zero-model mapping (day 2, subagent) | **Built + measured (SPECULATIVE, n=15):** code-only labels, 15/15 vs 14/15 for the script arm, $0 vs $1.74 | `nollm_map.py`, `eval/results/nollm_experiment.md` |
| Merge with Spider (day 2) | **Done**: `spider/` via git subtree (full history, files unmodified); Atlas imports only its session store | `spider/`, `auth.py` |

**Correction (day 2):** the dev3 baseline was not complete. 21/160 rows failed on the OpenAI quota. On the rows that
ran: Luna 71%, Sol 91%; SPA was never measured (not "0%").

Claude subagents used during the run (Opus, with the user's OK): (a) the eval harness (tasks, independent truth,
baseline arm, runner); (b) the dev3 bridge (CU grader import, historical numbers). Both worked inside this worktree only.

## 2. Risks (before architecture)

| # | Risk | Likelihood / impact | Mitigation in this prototype |
|---|---|---|---|
| R1 | **Over-specified maps**: the map stores one post's or product's exact DOM, so it fails on the next one (the Instagram problem). | High / high | Templates come from **several instances**. A selector is stored only if it matches on ≥80% of the sampled instances, and it is re-checked on a **held-out instance** the model never saw. |
| R2 | **Under-specified maps**: `/wiki/{x}` lumps articles, categories and special pages together, so actions misfire. | High / high | Clustering uses the URL shape **and** the DOM skeleton. Namespace-style prefixes (`Category:`) stay literal. Any URL that matches more than one template is flagged as ambiguous. |
| R3 | **Silent staleness**: the site changes, the script still "runs" and returns wrong data. | Medium / very high (a wrong answer is worse than none) | Every action checks its **expectations** (selector counts, non-empty values) at run time. The staleness check compares fingerprints, and a broken selector means *broken*, not a guess. |
| R4 | **LLM-invented selectors.** | High / high | Sub-agents may only choose from **candidate selectors the browser produced**. Code rejects anything else, then each surviving selector is executed on a held-out page. |
| R5 | **ToS, robots and bot blocking** on real sites (Instagram, LinkedIn, Amazon). | High / high for the business | Prototype uses books.toscrape.com and Wikipedia only, at ≤1 request/s, honouring robots. Logged-in sites need a legal and product answer first (see Open questions). |
| R6 | **Writes during mapping** (forms that buy, post or follow). | Medium / very high | Mapping is **read-only**: no POST forms are submitted, and only GET forms and typing in search boxes are probed. Spider's "hold the committing request back" idea is the path for writes later. |
| R7 | **Personal data inside maps** (sample text from logged-in pages). | Medium (once logins exist) / high | Maps store selectors, shapes and short samples from public pages only. Logged-in maps would need sample redaction. **SPECULATIVE**: no logged-in sites were tested. |
| R8 | **Cost of mapping larger than the savings** on rarely-used sites. | Medium / medium | Measured in the eval: mapping cost versus per-task saving gives a break-even task count. |
| R9 | **AGPL contamination** if Spider code is copied. | Low (we don't copy) / high | Ideas only. See §9. |
| R10 | **Eval overfitting**: tasks written by the same person (me) who built the mapper. | High / medium | Tasks are written before the eval runs, ground truth comes from an independent channel (MediaWiki API, raw HTML regex), and the results are reported with that caveat. |

## 3. Architecture

```
            first visit (once per site, or per broken template)
 ┌────────────┐   ┌──────────────┐   ┌──────────────────┐   ┌───────────────┐   ┌─────────────┐
 │ crawl      │──▶│ cluster into │──▶│ sub-agent per    │──▶│ verify on     │──▶│ store as    │
 │ (Playwright│   │ templates    │   │ chunk (LLM names │   │ held-out page │   │ version N   │
 │ DOM+network│   │ URL × DOM    │   │ + picks from     │   │ (code, no LLM)│   │ (SQLite)    │
 │ + GET-form │   │ skeleton     │   │ candidates)      │   │               │   │ + FTS index │
 │ probes)    │   └──────────────┘   └──────────────────┘   └───────────────┘   └─────────────┘
 └────────────┘          connectors between templates come from the link graph (no LLM)

            every task
 task ─▶ lookup (FTS5 + URL→template regex, ~ms) ─▶ 1 small LLM call: pick actions + params
      ─▶ codegen (deterministic Python Playwright) ─▶ run ─▶ answer
                                           └─ on failure: staleness check ─▶ partial re-map ─▶ new version
```

Modules (`atlas/`): `crawl.py` (DOM digest + network capture), `cluster.py` (templates, fingerprints),
`agents.py` (per-chunk sub-agents, validation), `verify.py` (held-out checks), `store.py` (SQLite versions,
FTS5, rollback), `lookup.py`, `codegen.py`, `stale.py`, `llm.py` (OpenAI and hard-capped ledger),
`evalrun.py` (map arm vs one-shot baseline), `cli.py`.

### Map schema (atlas/0.1, per version)
- `templates[]`: `id`, `pattern` (e.g. `/catalogue/{slug}_{id}/index.html`), `regex`, `examples[]`, `purpose`,
  `fingerprint` {`stable_selectors`, `endpoints` (method, URL pattern, JSON key shape)},
  `elements` {name → selector, kind, `stability` = share of instances it matched}, `actions[]`, `uncertain[]`.
- `connectors[]`: `from` template, `to` template, link selector, share of links that land on `to`.
- `site_actions[]`: entry points like search, with a browser form path **and** an `http_json` path when an
  endpoint was seen under the page (Spider's idea: no-click JSON is the fast tier).
- Actions are a small step language (`goto`, `fill`, `press`, `click`, `wait`, `extract`, `extract_list`,
  `follow`, `http_json`), so Playwright code is **generated by code, not by a model**.

## 4. Sub-agents (per chunk)

A **chunk** = one template cluster: its URL pattern, 2–3 instance digests and the endpoints seen on it. Each
chunk goes to its own model call in parallel (thread pool), so a 30-template site maps in about the time of one
call. Roles:

| Sub-agent | Model | Input | Output (checked in code) |
|---|---|---|---|
| Template labeller | `gpt-6.1-sol` (default) / `gpt-6-luna` (cheap arm) / `gpt-6.2-sol` (quality arm) | one chunk | purpose, named elements, read actions, uncertainties |
| Site-action writer | `gpt-6.1-sol` | forms + probed endpoints | entry actions (search), both a browser path and an `http_json` path |
| Task planner (runtime) | `gpt-6-luna` | task + top-k actions from lookup | a plan: ordered action calls with parameters |

Only names, purposes and choices come from models. Selectors, connectors, URL patterns and fingerprints come
from code. (Same rule as Spider's flowmap: "the LLM only names things".)

## 5. Staleness (beneath-page inspection)

Per template, `stale.py` loads a **fresh instance** (not one used to build the map) and computes:
1. **Action selectors**: does each stored selector still match, with the expected count? Any miss means `broken`.
2. **DOM fingerprint**: Jaccard similarity of stable selector sets. Below 0.8 with no action misses means `drift`
   (cosmetic change, keep the map but flag it).
3. **Network shape**: the same endpoint patterns with the same JSON key sets. A missing endpoint or a changed shape
   means `broken` for actions that use it.

Result per template: `fresh | drift | broken`, plus a confidence value. A `broken` template is re-mapped alone, and
the other templates are copied into the new version unchanged.

Demo without waiting for a real redesign: Playwright `route()` rewrites the HTML on the fly (renaming classes) to
simulate a redesign. **SPECULATIVE**: real redesigns also change URLs and flows. This only covers selector-level
change.

## 6. Versioning and rollback: options

| Option | How | Pros | Cons |
|---|---|---|---|
| **A. Immutable whole-site versions + active pointer** (built) | Every map or re-map writes version N+1 with `parent`, a status (`candidate`, `active`, `retired`, `rolled_back`) and uncertainty flags. A candidate becomes active only when verification passes. | Simple, atomic rollback (move the pointer), easy to audit | Stores duplicate unchanged templates (small: a map is ~20–60 KB) |
| B. Per-template versions | Each template carries its own version, and the site map is a manifest of template versions. | Partial re-maps are cheap, and rollback can be per template | Mixed manifests can combine templates that were never verified together |
| C. Event log / diffs (git-like) | Store patches between maps. | Smallest, full history | Rebuilding means replaying, and diffs of JSON maps are hard to review |
| D. Shadow + canary | Run the old and new versions side by side for some traffic, and promote the one with better success. | Safest at scale | Needs traffic, so it's a production feature, not a prototype one |

Built: **A**, with per-template diffs reported on each new version (borrowing B's readability). Every version
carries `uncertain[]` (e.g. "selector matched 2/3 instances", "URL matches two templates"). Recommended for
production: **A + D**. **SPECULATIVE** because there's no traffic yet to tune promotion thresholds.

## 7. Demo (what you can run)

```bash
cd atlas && python -m atlas map books.toscrape.com          # crawl, cluster, sub-agents, verify, store v1
python -m atlas show books.toscrape.com                      # templates, actions, versions
python -m atlas lookup books.toscrape.com "price of a book"  # ranked actions, timing in ms
python -m atlas gen books.toscrape.com "In Mystery, what does 'Sharp Objects' cost?"   # writes a .py
python atlas/generated/<file>.py                             # runs it
python -m atlas stale books.toscrape.com --simulate-redesign # fresh / drift / broken per template
python -m atlas versions books.toscrape.com ; python -m atlas rollback books.toscrape.com 1
python -m atlas eval books.toscrape.com                      # map arm vs one-shot baseline
```

## 8. AWS-global design (design only, NOT built, all SPECULATIVE)

SPECULATIVE because none of it has been load-tested. It's sized from the prototype's map sizes and lookup timings.
- **Map registry**: DynamoDB global table, key `site#template`, version items, an active pointer per site. Maps are
  small (KB), so they replicate to every region and lookups are local reads (single-digit ms).
- **Search index for lookup**: an in-process FTS index per worker, built from the registry and refreshed on
  version change (via DynamoDB Streams → SNS fan-out). No OpenSearch until there are more than ~10k sites.
- **Mapping workers**: an SQS queue → ECS Fargate tasks with Playwright, in the region closest to the site's
  hosting (some sites geo-block or geo-vary content). Per-site locks stop two workers re-mapping the same site.
- **Staleness**: on-failure checks (cheap, triggered by runtime errors) plus a low-rate scheduled sweep
  (EventBridge) over popular templates.
- **Geo-varied sites**: a map can depend on locale (Amazon UK vs US), so the key should probably be
  `site#locale#template`. **Open question.**

## 9. License note (AGPL)

**Day 2: merged on request.** Spider (AGPL-3.0) now lives in this branch under `spider/`, with its history and
licence intact and its files unmodified. Atlas imports one Spider module (`spider.store.sessions`, in `atlas/auth.py`).
Impact: a program that combines Atlas with Spider code is a work based on Spider. If it is offered to users over a
network, those users are entitled to its complete source under AGPL-3.0, Atlas included. Ways to limit that, if we
want to: keep the import boundary at that one module (or replace it with a small session reader of our own), or
run Spider as a separate process behind its MCP gateway. The CU repo's other code is unaffected until it is combined
with Spider into one program. **Not legal advice; check before we ship.**

## 10. Open questions for founders
1. Logged-in sites (Instagram, LinkedIn): do we accept the ToS risk, and whose accounts? This decides most of R5 and R7.
2. ~~Are maps per user?~~ Day 2: **one map per login state** is built. Still open: can a signed-in map be shared by
   every user in that state once personal values are scrubbed (not built), and do roles (admin/member) need their own states?
3. ~~Merge with Spider?~~ Day 2: **merged** (§9). Still open: do we accept AGPL for the shipped product, or keep the import boundary narrow?
4. Map sharing: if one customer's agent maps a site, can another customer reuse the map? It's a big cost win, but has privacy and contract implications.
5. Price of `gpt-6.2-sol` (unconfirmed, budgeted at an assumed $5/$25 per Mtok).
---

## Next Roadmap: Interactions Layer & Subtask Node Architecture (added 17 Dec 2026)

### 1. Browser use / interaction layer (next build priority)
- **Priority:** Build real page interactions — clicking buttons, filling fields, submitting forms, and completing tasks on social media pages — **before** any database or hosted backend work.
- **Design rule:** Design the interaction primitives so they can later be expressed cleanly as composable subtask nodes (explicit inputs, outputs, and preconditions), even though we build them on top of the current skill format first.

### 2. Subtask node architecture (future refactor)
- **Current state (as of v1.1.0, 17 Dec 2026):**
  - `atlas.triager` is a deprecated compatibility shim pointing to `atlas.compass`.
  - The old Atlas automapper (`atlas/atlas/automap.py`) is not imported or used by `compass/`.
  - `compass/engine.py` saves one parameterised skill per whole task (reusable for sibling lookups of the same type, not decomposed sub-steps).
  - The MCP server (`compass/mcp_server.py` + `atlas/atlas/compass/connector.py`) passively logs opened page URLs, titles, and clickable link/control names into a lightweight SQLite site map (`get_site_map`).
- **Target architecture:** Store every subtask as its own node with typed inputs, outputs, and dependencies. A parent task is a directed graph pointing at those nodes, so any future task can splice in just the subtask nodes it needs.
- **Sequencing:** Keep this as a later refactor. Build the interaction layer on the current skill format first, get the demo working end to end, and then swap storage without changing behavior.
