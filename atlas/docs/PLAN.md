# Atlas: durable site maps and verified reusable browser scripts

Status: prototype, local only. Live progress: [../LOG.md](../LOG.md). Current measured results and claim caveats:
[RESULTS.md](RESULTS.md). Tags: **SPECULATIVE** = not measured yet; the reason is given next to it.

## 1. Goal in one paragraph

A browser agent should not pay the full explore-and-write cost every time it sees the same kind of task on the same
site. Atlas pays once to understand a site, then reuses verified execution knowledge. On first contact it builds a
versioned **map** — page templates, connectors, stable selectors, forms and JSON endpoints — and a model writes a
Playwright script grounded in that map. The script is accepted only after a static guard, browser execution, code
grounding checks and an independent verifier pass. Later tasks reuse that verified script exactly or by task shape,
usually with zero or one small model call; suitable read-only repeats can even replay over plain HTTP. When the site
changes, fingerprints and staleness checks detect it, a small patch can heal the script, and broken templates can be
re-mapped into a rollbackable map version.

The original deterministic plan-DSL codegen path is retained only as a legacy/reference arm (`gen`). The 19 Nov
review in [CODEGEN_REVIEW.md](CODEGEN_REVIEW.md) showed why it cannot be the main product: it covers only the tasks
whose target value is already represented in the map, about a quarter of dev3 by construction.

## 2. Current status

| Area | Status | Where |
|---|---|---|
| First-contact automap | **Built.** A task on an unmapped site triggers a probe and a robots-aware crawl; one mapper lock per site; bot challenges and downtime are reported as external rather than bypassed | `automap.py`, `siteprobe.py`, `crawl.py` |
| Template mapping | **Built.** URL shape × DOM-skeleton clustering, connectors, endpoints, optional-section and held-out verification rules | `cluster.py`, `verify.py`, `mapper.py` |
| Zero-model labels | **Built and used by automap.** Explicit maps can still use model labellers; `--no-model` is anonymous-only | `nollm_map.py`, `agents.py` |
| Versioned map store | **Built.** Immutable versions, candidate/active/retired/rolled-back states, FTS lookup, exact task index, shape index, script source, SQLite default and optional Postgres | `store.py` |
| Main solving path | **Built.** Model-written `run(page, params)` scripts grounded in the map, AST-guarded, browser-run, code-checked, independently verified, repaired up to three writes | `scriptgen.py`, `rt.py` |
| Exact and shape reuse | **Built.** Exact repeats use stored slot values; shape reuse fills slots by regex/template, intent lookup, or a small match call and is checked again | `store.py`, `scriptgen.py`, `drift.py` |
| Warm browser execution | **Built and on by default.** One or more long-lived Chromium workers, fresh context per script, worker respawn on timeout/crash | `worker.py`, `runtime.py` |
| HTTP replay | **Built and on by default for narrow exact repeats.** Read-only verified runs can compile to GET + HTML parse, with a browser canary; wider rules remain opt-in | `compiled.py` |
| Drift and patch healing | **Built.** Entry-page fingerprints, reworded/moved-host intent lookup, one checked patch repair per refused replay | `drift.py` |
| Template staleness and re-map healing | **Built.** Per-template selector, DOM-fingerprint and endpoint-shape checks; broken templates re-map into a new candidate version | `stale.py`, `simulate.py` |
| Login states | **Built prototype.** One map per `(site, state)`, storage-state cookies, private exports, `auth_expired` rather than unsafe healing | `auth.py` |
| Batch execution | **Built.** Reuse-aware waves, bounded per-site concurrency, batched shape matching | `batch.py` |
| Canonical measurements | **Prototype evidence only.** dev3 is tuned; new15 was Opus breadth, not a default-model claim | [RESULTS.md](RESULTS.md) |

## 3. Architecture

```text
FIRST CONTACT (once per site/state, or again for broken templates)
task on unmapped site
  -> siteprobe (down? bot challenge? plain HTTP vs browser behavior)
  -> crawl.py (Playwright DOM digest + network capture + read-only GET-form probes; robots.txt aware)
  -> cluster.py (URL shape x DOM skeleton templates, link connectors, endpoint shapes)
  -> labels: nollm_map.py by code for automap, or agents.py model labels for explicit model-backed maps
  -> verify.py (selectors and actions must hold on held-out instances)
  -> store.py (immutable candidate -> active version, FTS index, rollback metadata)

SOLVE A TASK (scriptgen.py; default model gpt-6.1-sol medium)
task
  -> exact task index?       run stored params -> reuse checks -> usually 0 model calls
  -> same shape?             fill slots by pattern/intent/match -> run -> code checks -> verifier for new values
  -> otherwise               writer call -> AST guard -> browser run -> grounding checks
                             -> independent verifier quote check -> accept
                             -> repair with observations (at most 3 writes) or abstain
  -> verified scripts saved by shape with slots, answer form, final template and entry fingerprint

FAST REPLAY
exact repeat -> compiled HTTP replay when safe (one GET + HTML parse, canaried)
             -> otherwise warm Chromium worker with a fresh context

DRIFT / STALENESS
reuse refusal -> drift.py preflight and at most one checked patch repair per task
manual stale.py check (or a future scheduled sweep) -> fresh | drift | broken per template
broken templates -> partial re-map -> new candidate version -> activate only after verification
rollback -> move active pointer to an older immutable version
```

### Important execution details

- The writer sees verified selectors, real URLs, forms and map uncertainties. It is instructed to write one Python
  function, under 40 lines, using only approved helpers/imports.
- The AST guard rejects file/process/network access, unsafe builtins, off-site URLs and credential use not
  explicitly supplied in the task. Prompts also prohibit buying, paying, deleting, sending or confirming, but that
  part is not a complete enforcement boundary. **The guard is policy lint, not an OS sandbox.**
- Code grounding requires a completed run on the correct host and an answer verbatim on the final page. The verifier
  is a separate model call that must quote the answer span from the final page; code checks that quote.
- Reuse checks compare the final page template and answer form with the verified run. If the verified answer required
  tighter verifier wording, later exact repeats re-verify instead of trusting a looser raw script return.
- Exact repeats normally use zero model calls. Shape reuse with a genuinely new slot value still uses a verifier,
  because that value has never been verified.
- HTTP replay is compiled only when the verified browser run is read-only and the plain-GET HTML demonstrably contains
  the answer with a stable extraction rule. Forms, submits, writes and signed-in runs stay in the browser.

## 4. Module map

Paths in this table are relative to `atlas/atlas/`.

| Module | Role |
|---|---|
| `automap.py` | first-contact mapping trigger, per-site lock, external-block reporting |
| `siteprobe.py` | plain-HTTP/browser availability and bot-challenge verdicts |
| `crawl.py` + `digest.js` | robots-aware crawl, DOM digests, network capture, GET-form probes |
| `cluster.py` | page templates, URL regexes, fingerprints, connectors, endpoint shapes |
| `nollm_map.py` | zero-model template/action labelling used by automap |
| `mapper.py`, `agents.py` | explicit model-backed mapping and parallel per-template labellers |
| `verify.py` | held-out selector/action verification before activation |
| `store.py` | versioned maps, active pointer, rollback, FTS, scripts, shapes, compiled rows, SQLite/Postgres |
| `lookup.py` | millisecond FTS action lookup and URL-to-template matching |
| `scriptgen.py` | main writer/guard/run/verifier/repair/reuse/patch pipeline |
| `rt.py` | runtime helpers injected into generated scripts |
| `worker.py`, `runtime.py` | warm browser worker pool and script process execution |
| `compiled.py` | offline compilation and replay of narrow HTTP-readable exact repeats |
| `drift.py` | fingerprints, intent lookup, host retargeting, patch application |
| `stale.py`, `simulate.py` | template freshness checks, healing, simulated selector-level redesigns |
| `auth.py` | login-state keys, storage-state files, signed-in crawl safety, optional external Spider session import |
| `batch.py` | reuse-aware concurrent batches |
| `library.py` | speculative library building/evaluation support |
| `llm.py` | OpenAI Responses and Claude CLI backends, hard-capped spend ledgers |
| `baseline.py`, `baseline_runner.py` | no-map one-shot comparison arms |
| `evalrun.py`, `evalrun_dev3.py` | eval entry points |
| `cli.py` | `python -m atlas` / installed `atlas` command |
| `runtime.py` + `codegen.py` | legacy deterministic planner/DSL path (`gen`); not the main product |

## 5. Model roles

| Role | Default | Notes |
|---|---|---|
| First-contact automap labels | none | `nollm_map.py` labels by code; any model call during that path is a bug |
| Explicit map template labeller | `gpt-6.1-sol` medium | model may name/select only from browser-produced candidates; code validates |
| Script writer | `gpt-6.1-sol` medium | writes at most three candidate scripts per task |
| Shape matcher | `gpt-6.1-sol` medium | small call only when regex/template and intent lookup cannot fill slots |
| Verifier | same model unless overridden | separate call; must quote the answer span from the final page |
| Patch repair | `gpt-6.1-sol` medium | at most one patch call per task after a refused replay |
| Legacy DSL planner | `gpt-6.1-sol` medium | retained for comparison/reference through `gen` |

In mapping, selectors, URL patterns, connectors and fingerprints come from code; models may name or choose only
validated candidates. At solve time the model writes the script and slot/repair choices, but acceptance remains
controlled by static checks, browser observations, answer-form checks and verifier quotes validated in code.

## 6. Safety, robots and login states

- Crawling honours robots.txt `Disallow` and `Crawl-delay`; disallowed search probes are skipped. Mapping is read-only:
  no POST form is submitted, and search probing uses GET forms/typing only.
- Bot challenges, server errors and browser blocks are recorded as external conditions. Atlas does not rotate
  identities, solve CAPTCHAs, or otherwise bypass them.
- Signed-in maps are keyed `<site>#<state>`. Cookies come from a local Playwright storage-state file, or optionally
  from an external Spider session store if one is installed/configured. Cookies never enter maps, scripts or logs.
- Signed-in crawls avoid logout and destructive links. Signed-in exports go to `maps_private/` (gitignored). Expired
  auth returns `auth_expired` and does not heal a signed-in map into a signed-out one.
- Scripts may type a password only when the user explicitly supplied that exact value in the task. Otherwise they
  raise `SIGN_IN_REQUIRED` rather than inventing or harvesting credentials.

## 7. Staleness and versioning

Per template, `stale.py` loads fresh instances and checks:

1. required selectors and connector presence;
2. DOM fingerprint similarity;
3. JSON endpoint presence and key-shape compatibility.

The result is `fresh | drift | broken` with confidence and evidence. A broken template can be re-mapped on its own;
unchanged templates are copied forward. Maps use **immutable whole-site versions plus an active pointer** (option A):
a candidate becomes active only after verification, while rollback is a pointer move. Per-template diffs and uncertainty
notes are stored with each version. Shadow/canary promotion is still **SPECULATIVE** because there is no production
traffic.

## 8. Demo commands

Setup:

```bash
pip install -e '.[dev]'
playwright install chromium
```

Mapping and lookup (zero model spend with `--no-model`):

```bash
python -m atlas map books.toscrape.com --no-model --recrawl
python -m atlas show books.toscrape.com
python -m atlas lookup books.toscrape.com "price of a book"
```

Main solving path (paid model run; default `--model gpt-6.1-sol`):

```bash
python -m atlas solve books.toscrape.com "In Mystery, what does 'Sharp Objects' cost?"
```

Legacy deterministic DSL/reference path (also defaults to `gpt-6.1-sol`; kept for comparison, not the main arm):

```bash
python -m atlas gen books.toscrape.com "In Mystery, what does 'Sharp Objects' cost?"
```

Staleness and healing. `--simulate` takes `old=new` token rules separated by semicolons and covers selector-level
change only. Healing can make paid mapping/repair calls:

```bash
python -m atlas stale books.toscrape.com --simulate "product_pod=product-card" --heal
python -m atlas versions books.toscrape.com
python -m atlas rollback books.toscrape.com 1
python -m atlas spend
```

Eval harness example (paid; writes result files):

```bash
python -m atlas.evalrun --site books.toscrape.com --arms baseline,script --models gpt-6.1-sol \
  --reps 1 --tasks all --out atlas/eval/results/manual_books.jsonl
```

The installed console script exposes the same subcommands as `atlas map`, `atlas solve`, `atlas stale`, and so on.
`map --no-model` supports the anonymous state only; `--no-model --state <signed-in>` is rejected.

## 9. AWS-global design (design only, NOT built, all SPECULATIVE)

SPECULATIVE because none of it has been load-tested. It is sized from the prototype's map sizes and lookup timings.

- **Map registry**: DynamoDB global table, key `site#template`, version items, an active pointer per site. Maps are
  small (KB), so they replicate to every region and lookups are local reads (single-digit ms).
- **Search index for lookup**: an in-process FTS index per worker, built from the registry and refreshed on version
  change (via DynamoDB Streams -> SNS fan-out). No OpenSearch until there are more than ~10k sites.
- **Mapping workers**: an SQS queue -> ECS Fargate tasks with Playwright, in the region closest to the site's hosting
  (some sites geo-block or geo-vary content). Per-site locks stop two workers re-mapping the same site.
- **Script store**: script source already lives in `store.py`; a deployment still needs signed artifact storage,
  sandboxed execution, secrets handling and tenant isolation.
- **Staleness**: on-failure checks plus a low-rate scheduled sweep (EventBridge) over popular templates.
- **Geo-varied sites**: a map can depend on locale (Amazon UK vs US), so the key should probably be
  `site#locale#template`. **Open question.**

## 10. Spider / license status

The AGPL Spider subtree was removed from this repository in commit `79ec9b4` on 22 Nov 2026. Atlas no longer vendors
or combines Spider code. `auth.py` retains only an **optional external import fallback**: if a user separately installs
or vendors Spider and configures `SPIDER_SESSION_DB`/`SPIDER_SESSION_KEY`, Atlas can read that session store. Without
that external installation, the import is absent and storage-state files are the login mechanism.

That removal lowers but does not finish the licensing work: Atlas itself still has no explicit repository `LICENSE`
file. Choose and add one before shipping or offering the service. If Spider is recombined in the future, reassess
AGPL obligations then. **Not legal advice.**

## 11. Open questions for founders

1. Logged-in sites: which sites, whose accounts, what ToS risk, and what confirmation UX is required?
2. Can a signed-in map be shared across users in the same state after personal values are scrubbed? That scrubbing is
   not built. Do roles such as admin/member need separate states?
3. What license should Atlas itself use before public release?
4. If one customer's agent maps a site, can another customer reuse the map or scripts? This is a large cost win but has
   privacy, security and contract implications.
5. What isolation boundary is required for generated scripts? The current AST guard is a policy lint, not a sandbox.
6. What is the real price/performance frontier of `gpt-6.2-sol`? Its current ledger price is an explicit assumption,
   not confirmed public pricing.
