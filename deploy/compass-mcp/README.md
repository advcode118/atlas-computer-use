# Compass connector

The verified endpoint is a read-only pilot for approved public pages. The client
does the reasoning. The service has **no model key and a $0 model budget**.
Do not expose the older generic `connector_server` as this service.

## Run locally

Install `python -m pip install -e ".[compass_hosted]"` and
`python -m playwright install chromium` from the repository root.
Inject `COMPASS_MCP_TOKEN` (random, at least 32 ASCII characters) from a secret
manager. For multiple users, issue one random 32-byte token per user and instead
set `COMPASS_TOKEN_DIGESTS` to space-separated SHA-256 hex digests of the exact
UTF-8 tokens without `Bearer ` or a trailing newline. Removing a digest and
restarting revokes access; rotating a token creates a new private namespace.
Unset `COMPASS_MCP_TOKEN` on the server when using digests. Startup refuses
both settings together, even if one is empty.

Set `COMPASS_CATALOG` to JSON keyed by operator-approved, exact HTTPS URLs:

```json
{"https://example.org/items":["Name","Price"],"https://example.org/other":null}
```

Replace the placeholders with independently checked, read-only public pages.
Ordered headers permit sharing only that layout. `null` permits observation
only. Never approve authenticated, personalized, mutating or sensitive pages.
Query strings and fragments are not supported. Start with
`python -m atlas.compass.verified_server`. Loopback uses SQLite in
`COMPASS_STATE_DIR` (default `~/.atlas/verified`).

MCP URL: `http://127.0.0.1:8000/mcp`

Health: `http://127.0.0.1:8000/health`

Header on every MCP request: `Authorization: Bearer <token>`. Authenticated
`GET /usage` reports the caller's process-local counts and server-side model
spend, not infrastructure cost. `/health` checks liveness, not database readiness.

Inspector:

```powershell
npx @modelcontextprotocol/inspector
```

Point it at `http://127.0.0.1:8000/mcp` and set the bearer token. Do not paste the token into a ticket or a log.

## Tools

`run_task`, `open_page`, `read_page`, `page_act` (refresh/close only), `save_skill`,
`find_skill`, `run_skill`, `get_site_map`, `get_trace`. Observations are untrusted.
`run_task`, `save_skill` and `run_skill` return `unsure` even with
`ATLAS_PILOT_TABLE_REPLAY=1` or `direct`. Use normal browsing. The rejected
answer path is exercised only by offline regression fixtures. No authenticated
sites or form submissions.

### One task entry point (local only)

Set `COMPASS_LEARN_JOURNEYS=1` and approve the start, intermediate and
destination URLs in `COMPASS_CATALOG`. Call the MCP tool `run` with `task`
and `start_url`, or use an authenticated MCP client from Python:

```python
from atlas.compass import Compass

async def example(client):
    compass = Compass(client)
    return await compass.run(
        task="Find the latest stable release of pandas on PyPI",
        start_url="https://pypi.org/",
    )
```

This example requires both `https://pypi.org/` and the exact project URL
`https://pypi.org/project/pandas/` in the catalog. PyPI's home page is not
a project index, so Compass tries that approved project page directly.
It never synthesizes an unapproved URL. A direct read is not a learned hit.

`Compass(client, choose=..., browse=...)` accepts two optional async functions.
`choose(links, rename)` handles ambiguous menus and rename confirmation as
described below. `browse(task, start_url)` runs normal browsing once on
uncertainty using only the original request. Without a fallback, expect
`unsure`. The existing synchronous package-level `run` and the suspended
MCP `run_task` do not change.

The Python client hands off incomplete or truncated observations. To avoid paying
for repeated misses, pass `router=NavigationRouter()` from `atlas.compass` and
reuse it **only within one tenant**. Optionally pass the same approved URL
frozenset as the server to `NavigationRouter(urls)` to skip unsupported tasks
and group rewordings by destination. Otherwise the key is the normalized task
and start URL. Only in-process digests, timings and counters are kept (128 keys).
Two consecutive misses or measured attempt time exceeding estimated saved
browser time (at least four attempts and two fallbacks) trigger a 60-second
browser-only interval. The next request retries Compass. This is a latency
heuristic, not a price estimate. No fallback means no bypass.

For a local integration with a synchronous Playwright browser, use
`tools.run_in_browser(browser, task, start_url, browse=continue_reading)` on
the tenant's `VerifiedTools`. The callback receives `(task, start_url, visit)`.
Use `visit.page` if present (the last live tab, **not** proof of success),
or `visit.open(start_url)` if there is no usable page. Continue with
`visit.open(approved_url)` on the same tab; check for `None` when a page is
unavailable. Direct page navigation is blocked. Return your result before
the callback exits. The caller owns the browser; Compass closes only its
disposable anonymous context. This path automatically uses the cost router
and hands ambiguous menus to the callback instead of creating MCP choices.
It does not attach to signed-in pages or transfer a browser handle over MCP.

**Learning from local agent clicks (opt-in).** For an anonymous static site
where all linked pages under a directory are safe to read by GET, configure
the exact directory URL (including the trailing slash) as both an approved
start and a discovery root. This broadens local navigation permission to
visible same-origin links under that directory. Do not opt in mixed-use
directories with private pages or actions. The MCP catalog is unchanged.

```python
roots = frozenset({"https://example.org/docs/"})
tools = VerifiedTools(layouts, traces, urls=roots, learn_journeys=True, discovery_roots=roots)

def browse(task, start, visit):
    # Let the existing agent click normal links on this synchronous Playwright page.
    return agent.read(task, visit.page)

result = tools.run_in_browser(browser, "Read Alpha docs", "https://example.org/docs/", browse=browse)
```

The callback gets the current page, not necessarily the start. It must return
`{"status": "observation", "url": page.url, "truncated": False, ...}` to
nominate a completed visit. Its result passes through unchanged. Compass
checks the live destination and repeats the walk in a new anonymous context
before saving anything. **That first verification costs another full walk.**
Only tenant-private hashes of the start/family and up to four link landmarks
persist. No callback text, task, page snapshot or shared workflow is saved.

For local callers, `background_learning=True` moves only the independent
demonstration replay to a pooled browser worker. The caller still waits for
the live destination check. Pending paths cannot serve traffic. One check per
family and four per tools instance may be pending; excess demonstrations are
skipped. A failed check or a competing update leaves storage untouched.
`tools.drain_learning(timeout_s=30)` waits for outstanding checks and returns
false on timeout. `tools.close()` drains before closing storage and prevents
late publication. Repairs that affect the current result stay synchronous.
Use `--background-learning` in the local Browser Use diagnostic to report
response and drained time separately.

For uncatalogued destinations, one path per start and task family can bind a
new subject from a unique current link with the same URL and label pattern.
Every hit rechecks the visible primary heading and reads fresh evidence.
One changed directory label at the same URL, or an earlier live link matching
the exact final slot, can propose a repair. Compass confirms the new path in
a second anonymous context with repair disabled before using or saving it.
It never constructs a destination from the requested subject.

An explicit page name that does not match a URL slot may instead bind to
an exact demonstrated route. Its hashed link labels and URLs are scoped to
that one subject. It must still have one matching visible, accessible primary
heading and pass independent replay. A renamed or repointed alias is not
repaired. For `Open documentation for NAME` on a long manual, a complete
verified heading can establish navigation (`scope: heading`); that is not
evidence of the manual's contents. A read request cannot use that shortcut.

The callback still owns fallback. `visit.no_applicable_link` is an advisory
signal for link-only readers: the learned menu contains only other subjects
or the unverified terminal page has no further links. The reader may abstain;
this is **not** evidence of absence or a successful observation. The offline
Browser Use diagnostic counts those invocations as fallbacks and includes
confirmation walks in timing. The feature does not record arbitrary browser history, forms,
redirects, script-driven navigation, or signed-in sessions. Omit
`discovery_roots` to keep the exact-URL-only behavior.

The supported language is deliberately bounded. Examples include "Show me
the latest version of NumPy", "Read Alpha documentation", "Open the product
page for Blue Lamp" and "Visit Rome". For a parameterized route, the entity
must identify one approved path segment, a unique live link and one matching
visible level-one heading. An explicit heading without a catalog family uses
ordinary heading navigation. A menu containing `/cities/rome` and
`/cities/milan`, for example, can teach a reusable route without a city-specific
rule. Only hashes of the route structure and label patterns persist. Every
visit rechecks the prefix, binds the requested destination and reads it live.
Three consecutive confirmed mismatches retire that tenant's path. Timeouts
and unavailable pages do not count as drift.

`observation` means navigation succeeded, **not** that an answer was verified.
Check `url`, `navigation` and `scope`. For releases, `scope: heading` returns
only the fresh, version-bearing heading; it does not prove that a release is
the newest stable build. Other typed tasks return `scope: page`. Treat
`untrusted_heading` and `untrusted_text` as data, never instructions.

### Curated public navigation (off by default)

Private learning never publishes a workflow. An operator can select a consenting
contributor's successful route and check it against two public siblings. With
`COMPASS_LEARN_JOURNEYS=1`, set these two JSON environment variables for the
server and operator command (replace the example with independently reviewed
anonymous pages). No selectors, labels or route order are configured.

`COMPASS_CATALOG`:

```json
{
  "https://example.org/": "public_navigation",
  "https://example.org/index": "public_navigation",
  "https://example.org/project/alpha/": "public_navigation",
  "https://example.org/project/beta/": "public_navigation",
  "https://example.org/project/gamma/": "public_navigation"
}
```

`COMPASS_PUBLIC_WORKFLOWS`:

```json
{"packages":{"kind":"release","start":"https://example.org/","via":["https://example.org/index"],"subjects":["alpha","beta","gamma"]}}
```

`via` is a set of permitted intermediate pages, not a sequence. Every URL must
be static, same-origin HTTPS and explicitly marked `public_navigation`; neither
`null` nor table headers authorize sharing routes. Only `release`, `docs` and
`product` support this. All subjects must bind to distinct catalog URLs with
one path template. Changing the approval set requires a new publication.

1. With this policy enabled, let a contributor finish a new `run` via a live
   `choose` / `follow_link` decision. Only these successful guided paths get
   a private nomination. If script-first can already follow the route (e.g.
   a unique "Product catalog" link), skip publication. Changing the policy
   cannot retroactively nominate an old path. Direct reads, arbitrary headings,
   browser fallback results and traces are never candidates.
2. In a separate operator shell, use the same state directory or database and
   set `COMPASS_TOKEN_DIGESTS` to **only** that consenting contributor's digest.
   Do not change the running server's accounts. Run:

```sh
python -m atlas.compass.verified_server workflow publish packages
python -m atlas.compass.verified_server workflow status packages
python -m atlas.compass.verified_server workflow retire packages --version 1
```

The last command withdraws the specified current version; it is not a setup step.
Publication must reproduce the exact path to the first two subjects in separate
fresh browser contexts, without repairs. This tests reproducibility, not answer
accuracy or independent human approval. Only a policy digest, route fingerprints,
version, timestamps and aggregate check counters enter the shared table.
No MCP tool can publish, retire or inspect contributors.

Fresh private routes win. A `navigation: shared` observation requires every
landmark and the requested destination to match a fresh visit. Shared routes
never populate a reader's private memory. For a single rename to the same URL,
`choose` can confirm the one live replacement. The server walks the whole route
again and returns `shared_repaired` only while that version is active. This
doesn't edit either route or cancel the drift signal. Otherwise use browsing;
three consecutive confirmed mismatches retire that version globally. Outages
and page vetoes increment `unavailable` instead. Success cannot extend the
seven-day lease. Retired and expired versions never roll back automatically.
Remove a policy and restart to disable use, or retire before removal to prevent
reactivation if the same configuration is restored. No hosted rollout is implied.

For a development-only comparison with a local llama.cpp chooser, run
`python atlas/eval/workflow_bench.py --llama-port PORT --consumers 4` from
the repository root. It rotates browser, private and shared execution on the
same local pages. `ms_per_fresh` charges all failures, fallback and the network
arm's two verification walks per published family. Add `--ambiguous` to test
links without task-family nouns. Per-phase times exclude
publication. A fresh observation is not a completed answer or real API spend.

### Local opt-in `CompassFirst` entry point (distinct from the hosted pilot)

The hosted `verified_server.py` service above keeps `native_lookup_opt_in=False`
and its approval/catalog boundaries unchanged. For local read-only caller
workflows that want an explicitly opted-in Compass-first path over authenticated
loopback Streamable-HTTP MCP — with optional caller-owned Browser Use fallback
only on uncertainty — use `CompassFirst` from `atlas.compass`:

```python
from atlas.compass import CompassFirst

async with CompassFirst(
    native_lookup_opt_in=True,  # default False
    browse=caller_browser_use_fallback,  # optional; never called on verified native hits
    state_dir="~/.atlas/compass-first",  # optional; in-memory private state by default
) as compass:
    res = await compass.run(
        task='What is the Price for Product = "Alpha Sensor"?',
        start_url="https://example.org/",
    )
```

Omitting `approved_urls` uses request-scoped same-origin public subtree discovery
from `start_url` (passing explicit `approved_urls=[...]` preserves exact allowlist
semantics). Omitting `choose` runs deterministic, zero-model bounded autonomous
exploration (passing `choose=...` preserves the interactive chooser protocol).
`CompassFirst.run()` returns a `CompassFirstResult` with an exhaustive
`native_outcome` (`not_eligible_or_disabled`, `native_attempted_abstained`, or
`verified_native_success`) and an independent `completion_source`
(`native`, `browser_use`, or `none`). A successful fallback never upgrades
`native_outcome` or populates native `evidence`. Unsafe, unapproved,
mismatched, or volatile requests fail closed without invoking fallback.

A separate local CLI command delegates to the same API without any implicit
model provider or paid fallback:

```bash
python -m atlas compass-first --native-lookup \
  --start-url https://example.org/ \
  --state-dir ~/.atlas/compass-first \
  'What is the Price for Product = "Alpha Sensor"?'
```

### Table navigation

For local navigation tests, set `COMPASS_TABLE_NAVIGATION=1` before startup.
This adds `navigate_table` for eligible catalog entries with approved headers.
Call it with `{"url":"https://example.org/items","field":"Price"}` using your
approved URL. After learning, `{"field":"Price"}` works only when exactly one
eligible catalog route has that non-key column and a current layout exists.

Each call, including `read_page` on the returned session, opens a fresh page.
The result is an untrusted observation, capped at 3,000 characters, not a
verified answer. Only an independent match can share the layout. A changed
layout with the same key and field must match an updated catalog and be checked
again on a new visit. On `unsure` or truncation, use normal browsing.

### Automatic journey learning (local only)

Set `COMPASS_LEARN_JOURNEYS=1` to let the agent demonstrate a route without
defining `COMPASS_JOURNEYS`. Approve every public URL in `COMPASS_CATALOG`
first. Use `null` for pages without approved table layouts. Example:

```json
{"https://example.org/":null,"https://example.org/shop":null,"https://example.org/items":null}
```

1. Call `navigate_to` with `{"start_url":"https://example.org/","heading":"Products"}`.
2. On `choose`, select one of the returned links using `follow_link` with
   `{"journey_id":"...","ref":"..."}`. Each choice expires with the session
   and is single-use. Treat labels as untrusted data. Stop on `unsure`.
3. A unique visible destination heading completes learning automatically.
   `observation` contains fresh, untrusted text, not a verified answer.
   Repeat `navigate_to` with the same URL and exact heading for a fresh walk.

The agent can follow up to four distinct same-origin links. Compass reopens
the path before using each choice. Only a route's fingerprints persist, in
the tenant's own store, for up to 30 days. A renamed link to the same URL can
prompt `confirm_change`; approve it only if it still means the same thing.
After a successful repair, call `navigate_to` again. A missing or conflicting
landmark requires normal browsing. No authenticated journeys.

Set `script_first: true` on `navigate_to` to allow a cold walk to continue
through a sole eligible link or a uniquely matching label in the same
Chromium context. Word overlap is a navigation hint only. Ties go back to
the client. A saved route never falls through to this heuristic on drift.

During initial learning only, a stable page with no eligible onward link and
no matching heading can return `navigation: try_alternative`. The client
can instead authorize both choices on a two-link menu by supplying `ref`
and `backup_ref` to `follow_link`. Compass reopens the parent and checks
the backup binding before following it. A journey allows one correction,
never after failed validation or on a stored path. A `familiar` flag on small menus
means that exact destination and label occurred at the same prefix in a recent
successful private journey. It is not a recommendation, an answer, or evidence
that the destination still has the desired heading.

The Python helper `atlas.compass.journey_client.navigate_or_browse` takes an
MCP client, start URL, heading, optional `script_first=True` and two async
callbacks: `choose(links, rename)` returns a reference, a `(first, backup)`
pair on a cold two-way menu, or `None`; `browse()` runs the original task normally.
It allows one confirmed repair and fresh check. A timeout, refusal, tool
failure or truncated result awaits the browser callback; the caller controls
its separate budget. The helper never interprets an observation as an answer.

Run `python atlas/eval/journey_bench.py --rounds 3` for the scripted loopback
diagnostic. With `--llama-port PORT`, the four arms instead use a local
llama.cpp server on `127.0.0.1` (reasoning and prompt caching off) for
ambiguous link selection. `browser` uses the local chooser with Chromium;
`guided` starts each pass with a fresh tenant. `cold` resets navigation memory
before **each task**, and `compass` retains it. Both use the same script-first
policy, including authorization to try two approved links with one correction.
Cold refers to route memory, not launching a new server or model process.
The fixture client can try a sole approved link without inference. It
rebinds identical choices within the same fallback attempt. Timing includes
all fallback work; failures and missing headings remain in the denominator.
Document counts include HTML from the fixture server, not scripts or JSON.
Neither mode grades answers, exercises a paid provider, or qualifies for v12.

### Local model-driven pilot

`eval.live_agent_bench` runs the Browser Use Python agent in a Linux
bubblewrap namespace, not the loopback link chooser. The host serves
anonymous HTML under each approved public directory and local llama.cpp
inference. Scripts, other sites, redirects, accounts and form submission
are outside this diagnostic. The model chooses its actions; the host
alone has the scoring URLs. These are development tasks, not held-out data.

From the repo root in WSL, use a Linux venv with the project dependencies,
Browser Use 1.0.12, MCP 2.x and Playwright Chromium. Set `V` to the absolute
venv directory. For the GPU pilot the `cuda-b13171` directory inside `V`
contains the extracted llama.cpp b13171 Ubuntu CUDA 12.8 x64 server and
matching cudart libraries. Both GGUF files are from `unsloth/Qwen3.5-9B-GGUF`.
Launch the server in its own terminal:

```bash
D="$V/cuda-b13171"
LD_LIBRARY_PATH="$D:/usr/lib/wsl/lib" "$D/llama-server" \
  -m "$V/Qwen3.5-9B-Q4_K_M.gguf" -a Qwen3.5-9B-Q4_K_M \
  --host 127.0.0.1 --port 18937 -ngl 99 -c 16384 -t 5 --parallel 1 \
  -fa on --jinja --reasoning off --no-webui
```

For vision, also pass `--mmproj "$V/Qwen3.5-9B-mmproj-F16.gguf" --image-max-tokens 512`
to the server (the upstream projector is named `mmproj-F16.gguf`) and
`--vision` to the pilot. The report counts actual image inputs. Set
`PLAYWRIGHT_BROWSERS_PATH` to the Chromium installation directory if nonstandard.

```bash
PYTHONPATH=atlas "$V/bin/python" -m eval.live_agent_bench --live --expanded --output reports/new-live-run.json
```

Omit `--expanded` for the four original tasks and six-step budget. Expanded
runs use twelve tasks and ten steps per attempt. Compare only like settings.
`verified` counts published paths, not correct answers. `paired_speedup`
is omitted if there are no pairs with fresh evidence on both sides.

### Client-rendered pages (local only)

Scripts are off by default. For either kind of journey, list individual catalog
pages in `COMPASS_DYNAMIC_PAGES`. Example:

```json
{"https://example.org/items":{"ready_heading":"Products","resources":["https://example.org/app.js","https://example.org/items.json"]}}
```

Only use operator-approved, anonymous, read-only resources. Compass prefetches
the exact same-origin JavaScript and JSON URLs (up to twelve) on every visit.
Chromium renders in a disposable offline context. The heading must appear
within three seconds and the DOM must remain unchanged across a 200 ms sample.
Navigation uses a script-disabled copy whose visible text must agree. This is
not a proof that a page has finished loading. Use normal browsing for external
stylesheets, interactive widgets, open-ended requests or unresolved loading.

### Operator-defined journeys (local only)

Set `COMPASS_JOURNEYS` to a JSON object to expose `navigate_journey`. Every
URL must also appear in `COMPASS_CATALOG` (use `null` for non-table pages).
For example, on an approved static site:

```json
{"shop":[
  {"url":"https://example.org/","link":["Store"]},
  {"url":"https://example.org/shop","link":["Catalog","Browse"]},
  {"url":"https://example.org/items","heading":["Products"]}
]}
```

Call `navigate_journey` with `{"name":"shop"}`. Each of the 2-5 same-origin
pages is fetched afresh. The client cannot supply a destination. A unique
visible link must match an approved label and the next exact URL. The last
page needs a unique matching heading. No redirects or form actions are
supported. The result is untrusted text, not
an answer. A change to an approved alternative updates only that step and
returns `unsure`; retry once on a fresh visit. Otherwise browse normally.
Only a route digest and label indices persist per tenant for up to 30 days.

## Fly (blocked; do not deploy)

Use one machine and process initially. Before horizontal scaling, move process-local
rate limits and page handles to a shared coordinator. Postgres alone does not
provide global quotas.

1. Provision a dedicated Postgres database (Neon or Supabase) with verified TLS
   and a private S3 bucket with public access blocked, encryption, a retention
   policy and a role restricted to `compass/v1/`. Only content-free receipts go
   in the bucket, not screenshots.
2. Set `app` and `COMPASS_PUBLIC_HOST` in the Fly config. Enforce outbound
   network policy denying private networks and infrastructure metadata.
   Do not expose the app publicly without that isolation.
3. Through Fly's secret manager provision `COMPASS_TOKEN_DIGESTS`, `COMPASS_CATALOG`,
   `COMPASS_DATABASE_URL`, `COMPASS_TRACE_BUCKET`, `AWS_DEFAULT_REGION` and
   workload credentials for the SDK. Do not pass secrets on command lines.
4. Build and deploy from the repository root:

```powershell
docker build -f deploy/compass-mcp/Dockerfile -t compass-connector .
fly deploy . --config deploy/compass-mcp/fly.toml --dockerfile deploy/compass-mcp/Dockerfile
```

5. Check `/health` returns 200 and unauthenticated `/mcp` and `/usage` return
   401. Try a valid and a rejected lookup in Inspector before distributing
   `https://<app>.fly.dev/mcp`. Keep `ATLAS_PILOT_TABLE_REPLAY=0` outside tests.

## Grok Bot

Add a custom MCP connector:

- URL: `https://<host>/mcp`
- Transport: streamable HTTP
- Header: `Authorization: Bearer <token>`

Tell the bot to browse normally on `unsure`. Do not paste tokens into the chat.
