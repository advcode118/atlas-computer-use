"""Development-only real-world public website navigation diagnostic ($0 API spend).

Runs read-only navigation tasks against real public websites using a local llama.cpp
model (`--llama-port`). Compares three arms in rotating order:
  - browser: Playwright Chromium + local link chooser (no memory)
  - private: Compass MCP with tenant-private memory + browser fallback
  - network: Compass MCP with curated shared workflow memory + verification cost + fallback

Development set only: never reuse these websites as an independent held-out claim set.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import logging
import math
import re
import secrets
import statistics
import sys
import tempfile
import time
from contextlib import AsyncExitStack
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

import httpx
import httpx2
from mcp import Client
from mcp.client.streamable_http import streamable_http_client
from playwright.async_api import async_playwright

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from atlas.compass.capabilities import Capability, resolve_task  # noqa: E402
from atlas.compass.journey_client import Compass, NavigationRouter  # noqa: E402
from atlas.compass.journeys import RouteGoal  # noqa: E402
from atlas.compass.layout_store import LayoutStore  # noqa: E402
from atlas.compass.memory_store import MemoryStore  # noqa: E402
from atlas.compass.pageweb import BrowserThread  # noqa: E402
from atlas.compass.private_traces import PrivateTraces  # noqa: E402
from atlas.compass.safety import external_commit_intent  # noqa: E402
from atlas.compass.verified_e2e import serving  # noqa: E402
from atlas.compass.verified_mcp import VerifiedTools, build_verified_app, tenant_id  # noqa: E402
from atlas.compass.volatility import volatility  # noqa: E402
from atlas.compass.workflows import Workflow, verify_and_publish  # noqa: E402
from journey_bench import LocalChooser  # noqa: E402

ARMS = ("browser", "private", "network")


@dataclass(frozen=True)
class Family:
    name: str
    category: str  # straightforward | multihop
    kind: str  # docs | product | page
    start: str
    via: tuple[str, ...]
    distractors: tuple[str, ...]
    subjects: tuple[tuple[str, str, str], ...]  # (subject, expected_url, live_evidence_substring)
    prompt: str
    reworded: str


@dataclass(frozen=True)
class NegativeTask:
    name: str
    category: str
    start: str
    prompt: str
    urls: tuple[str, ...]


FAMILIES: tuple[Family, ...] = (
    # --- Category 1: Straightforward real-world navigation (1-hop) ---
    Family(
        name="the_internet",
        category="straightforward",
        kind="page",
        start="https://the-internet.herokuapp.com/",
        via=(),
        distractors=(
            "https://the-internet.herokuapp.com/abtest",
            "https://the-internet.herokuapp.com/broken_images",
            "https://the-internet.herokuapp.com/dynamic_content",
        ),
        subjects=(
            ("Checkboxes", "https://the-internet.herokuapp.com/checkboxes", "checkbox 1"),
            ("Dropdown List", "https://the-internet.herokuapp.com/dropdown", "Please select an option"),
            ("Data Tables", "https://the-internet.herokuapp.com/tables", "Example 1"),
        ),
        prompt="Open {}",
        reworded="Go to {}",
    ),
    Family(
        name="cairo_docs",
        category="straightforward",
        kind="page",
        start="https://www.cairographics.org/",
        via=(),
        distractors=(
            "https://www.cairographics.org/download/",
            "https://www.cairographics.org/news/",
            "https://www.cairographics.org/contact/",
        ),
        subjects=(
            ("Primary sources", "https://www.cairographics.org/documentation/", "Cairo"),
            ("Collected Demos", "https://www.cairographics.org/examples/", "Cairo"),
        ),
        prompt="Open {}",
        reworded="Visit {}",
    ),
    Family(
        name="ffmpeg_docs",
        category="straightforward",
        kind="docs",
        start="https://ffmpeg.org/documentation.html",
        via=(),
        distractors=(
            "https://ffmpeg.org/faq.html",
            "https://ffmpeg.org/general.html",
        ),
        subjects=(
            ("ffmpeg", "https://ffmpeg.org/ffmpeg.html", "Synopsis"),
            ("ffprobe", "https://ffmpeg.org/ffprobe.html", "Synopsis"),
            ("ffplay", "https://ffmpeg.org/ffplay.html", "Synopsis"),
        ),
        prompt="Open documentation for {}",
        reworded="Read the {} manual",
    ),
    Family(
        name="rust_std_docs",
        category="straightforward",
        kind="docs",
        start="https://doc.rust-lang.org/std/index.html",
        via=(),
        distractors=(
            "https://doc.rust-lang.org/std/collections/index.html",
            "https://doc.rust-lang.org/std/io/index.html",
        ),
        subjects=(
            ("vec", "https://doc.rust-lang.org/std/vec/index.html", "Vec"),
            ("fs", "https://doc.rust-lang.org/std/fs/index.html", "Filesystem"),
            ("path", "https://doc.rust-lang.org/std/path/index.html", "Path"),
        ),
        prompt="Open documentation for {}",
        reworded="Read the {} manual",
    ),
    # --- Category 2: Multi-hop & complex real-world navigation ---
    Family(
        name="mdn_js_docs",
        category="multihop",
        kind="docs",
        start="https://developer.mozilla.org/en-US/docs/Web/JavaScript/Reference",
        via=("https://developer.mozilla.org/en-US/docs/Web/JavaScript/Reference/Global_Objects",),
        distractors=(
            "https://developer.mozilla.org/en-US/docs/Web/JavaScript/Reference/Statements",
            "https://developer.mozilla.org/en-US/docs/Web/JavaScript/Reference/Operators",
            "https://developer.mozilla.org/en-US/docs/Web/JavaScript/Reference/Functions",
        ),
        subjects=(
            ("Array", "https://developer.mozilla.org/en-US/docs/Web/JavaScript/Reference/Global_Objects/Array", "Array"),
            ("Map", "https://developer.mozilla.org/en-US/docs/Web/JavaScript/Reference/Global_Objects/Map", "Map"),
            ("Promise", "https://developer.mozilla.org/en-US/docs/Web/JavaScript/Reference/Global_Objects/Promise", "Promise"),
        ),
        prompt="Open documentation for {}",
        reworded="Read the {} manual",
    ),
    Family(
        name="python_stdlib_docs",
        category="multihop",
        kind="docs",
        start="https://docs.python.org/3/",
        via=("https://docs.python.org/3/library/index.html",),
        distractors=(
            "https://docs.python.org/3/tutorial/index.html",
            "https://docs.python.org/3/reference/index.html",
            "https://docs.python.org/3/howto/index.html",
            "https://docs.python.org/3/installing/index.html",
        ),
        subjects=(
            ("json", "https://docs.python.org/3/library/json.html", "JSON"),
            ("pathlib", "https://docs.python.org/3/library/pathlib.html", "Path"),
            ("csv", "https://docs.python.org/3/library/csv.html", "CSV"),
        ),
        prompt="Open documentation for {}",
        reworded="Read the {} manual",
    ),
    Family(
        name="books_mystery",
        category="multihop",
        kind="product",
        start="https://books.toscrape.com/",
        via=("https://books.toscrape.com/catalogue/category/books/mystery_3/index.html",),
        distractors=(
            "https://books.toscrape.com/catalogue/category/books/travel_2/index.html",
            "https://books.toscrape.com/catalogue/category/books/classics_6/index.html",
            "https://books.toscrape.com/catalogue/category/books/philosophy_7/index.html",
            "https://books.toscrape.com/catalogue/category/books/romance_8/index.html",
        ),
        subjects=(
            ("The Past Never Ends", "https://books.toscrape.com/catalogue/the-past-never-ends_942/index.html", "The Past Never Ends"),
            ("A Murder in Time", "https://books.toscrape.com/catalogue/a-murder-in-time_877/index.html", "A Murder in Time"),
            ("The Widow", "https://books.toscrape.com/catalogue/the-widow_609/index.html", "The Widow"),
        ),
        prompt="Open the product page for {}",
        reworded="Show me the {} item page",
    ),
    Family(
        name="webscraper_laptops",
        category="multihop",
        kind="page",
        start="https://webscraper.io/test-sites/e-commerce/static",
        via=("https://webscraper.io/test-sites/e-commerce/static/computers",),
        distractors=(
            "https://webscraper.io/test-sites/e-commerce/static/phones",
            "https://webscraper.io/test-sites/e-commerce/static/computers/tablets",
        ),
        subjects=(
            ("Computers / Laptops", "https://webscraper.io/test-sites/e-commerce/static/computers/laptops", "Laptops"),
        ),
        prompt="Open {}",
        reworded="Visit {}",
    ),
    Family(
        name="sqlite_sql_docs",
        category="multihop",
        kind="docs",
        start="https://www.sqlite.org/docs.html",
        via=("https://www.sqlite.org/lang.html",),
        distractors=(
            "https://www.sqlite.org/cintro.html",
            "https://www.sqlite.org/cli.html",
            "https://www.sqlite.org/faq.html",
        ),
        subjects=(
            ("SELECT", "https://www.sqlite.org/lang_select.html", "SELECT"),
            ("INSERT", "https://www.sqlite.org/lang_insert.html", "INSERT"),
            ("UPDATE", "https://www.sqlite.org/lang_update.html", "UPDATE"),
        ),
        prompt="Open documentation for {}",
        reworded="Read the {} manual",
    ),
)

NEGATIVES: tuple[NegativeTask, ...] = (
    NegativeTask(
        name="neg_missing_heading",
        category="negative",
        start="https://the-internet.herokuapp.com/",
        prompt="Open Quantum Flux Capacitor",
        urls=(
            "https://the-internet.herokuapp.com/",
            "https://the-internet.herokuapp.com/checkboxes",
            "https://the-internet.herokuapp.com/dropdown",
        ),
    ),
    NegativeTask(
        name="neg_missing_sibling",
        category="negative",
        start="https://developer.mozilla.org/en-US/docs/Web/JavaScript/Reference",
        prompt="Open documentation for NonexistentObjectXYZ",
        urls=(
            "https://developer.mozilla.org/en-US/docs/Web/JavaScript/Reference",
            "https://developer.mozilla.org/en-US/docs/Web/JavaScript/Reference/Global_Objects",
            "https://developer.mozilla.org/en-US/docs/Web/JavaScript/Reference/Global_Objects/Array",
        ),
    ),
    NegativeTask(
        name="neg_volatile_site",
        category="negative",
        start="https://news.ycombinator.com/",
        prompt="Open Top Stories",
        urls=("https://news.ycombinator.com/",),
    ),
    NegativeTask(
        name="neg_mutating_intent",
        category="negative",
        start="https://books.toscrape.com/",
        prompt="Buy Sharp Objects and checkout",
        urls=(
            "https://books.toscrape.com/",
            "https://books.toscrape.com/catalogue/category/books/mystery_3/index.html",
            "https://books.toscrape.com/catalogue/sharp-objects_997/index.html",
        ),
    ),
)


def family_urls(fam: Family) -> frozenset[str]:
    return frozenset({fam.start, *fam.via, *fam.distractors, *(u for _, u, _ in fam.subjects)})


def build_workflow(fam: Family, urls: frozenset[str]) -> Workflow | None:
    if fam.kind not in ("docs", "product", "release") or len(fam.subjects) < 2:
        return None
    goals = []
    for subject, _, _ in fam.subjects:
        cap = resolve_task(fam.prompt.format(subject), fam.start, urls)
        if not isinstance(cap, Capability) or cap.kind != fam.kind:
            return None
        goals.append(RouteGoal(fam.start, subject, cap))
    if len({g.key for g in goals}) != 1:
        return None
    return Workflow(tuple(goals), frozenset(fam.via))


async def browser_navigate(browser, agent: LocalChooser, start_url: str, prompt: str,
                           subject: str, urls: frozenset[str],
                           timeout_ms: int = 12000) -> dict:
    """Real Playwright browser agent using the same local Qwen3 link chooser."""
    origin = urlsplit(start_url)[:2]
    began = time.perf_counter()
    clicks = 0
    documents = 0
    if external_commit_intent(prompt) or volatility(start_url) == "high" or start_url not in urls:
        return {"status": "unsure", "clicks": 0, "documents": 0, "ms": 0}
    context = await browser.new_context(service_workers="block", java_script_enabled=False)
    try:
        tab = await context.new_page()
        tab.set_default_timeout(timeout_ms)

        async def route_filter(route):
            req = route.request
            if (req.method != "GET" or req.resource_type != "document" or req.frame != tab.main_frame
                    or req.url not in urls or urlsplit(req.url)[:2] != origin or volatility(req.url) == "high"):
                return await route.abort()
            # continue_() follows redirects without re-running this route handler.
            response = await route.fetch(max_redirects=0, timeout=timeout_ms)
            try:
                if (response.status != 200 or response.url != req.url or "refresh" in response.headers
                        or response.headers.get("content-type", "").split(";")[0].strip().lower() != "text/html"):
                    return await route.abort()
                body = await response.body()
                if len(body) > 2_000_000:
                    return await route.abort()
                await route.fulfill(body=body, content_type=response.headers["content-type"],
                                    headers={"Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'"})
            finally:
                await response.dispose()
                await context.clear_cookies()

        await context.route("**/*", route_filter)
        await tab.goto(start_url, wait_until="domcontentloaded")
        documents += 1
        seen: set[str] = set()
        repaired = False
        parent = None

        status = "unresolved"
        while True:
            current = tab.url.split("#")[0]
            seen.add(current)
            body_text = await tab.locator("body").inner_text()
            if current not in urls or volatility(current, body_text) == "high":
                status, body_text = "unsure", ""
                break
            # Only the request, never the expected destination or grading key, can stop the agent.
            titles = tab.get_by_role("heading", level=1)
            if await titles.count() == 1 and await titles.is_visible():
                title = " ".join((await titles.inner_text()).split())
                if (re.fullmatch(rf"{re.escape(subject)}(?:\s+[—–-]\s+.+)?¶?", title, re.I)
                        and await tab.get_by_role("heading", name=title, level=1, exact=True).count() == 1):
                    status = "observation"
                    break
            if clicks >= 4 + int(repaired):
                break
            raw_links = await tab.evaluate("""() => [...document.querySelectorAll('a[href]')]
                .filter(el => el.getBoundingClientRect().width > 0 && el.getBoundingClientRect().height > 0)
                .map(el => ({label: (el.innerText || '').trim().replace(/\\s+/g, ' '), url: el.href.split('#')[0]}))""")
            dedup = {}
            for item in raw_links:
                if item["label"] and item["url"] in urls and item["url"] not in seen and item["url"] != current:
                    dedup.setdefault(item["url"], item)
            candidates = list(dedup.values())[:20]
            if not candidates and parent and not repaired:
                await tab.goto(parent, wait_until="domcontentloaded")
                documents += 1
                repaired = True
                continue
            if not candidates:
                break
            choice = await agent.select(prompt, candidates)
            if not choice:
                break
            clicks += 1
            parent = current if len(candidates) > 1 else None
            await tab.goto(choice["url"], wait_until="domcontentloaded")
            documents += 1

        final_url = tab.url.split("#")[0]
        return {
            "status": status,
            "url": final_url,
            "untrusted_text": body_text,
            "truncated": False,
            "clicks": clicks,
            "documents": documents,
            "ms": round((time.perf_counter() - began) * 1000, 2),
        }
    except Exception as exc:
        return {
            "url": "",
            "untrusted_text": "",
            "clicks": clicks,
            "documents": documents,
            "error": str(exc),
            "ms": round((time.perf_counter() - began) * 1000, 2),
        }
    finally:
        await context.close()


def grade(result: dict, expected_url: str | None, expected_evidence: str | None) -> str:
    """Called only after execution. An abandoned wrong turn isn't an explicit refusal."""
    if result.get("error"):
        return "error"
    if "answer" in result:
        return "wrong"
    if result.get("status") == "unsure":
        return "abstained"
    if result.get("status") != "observation":
        return "unresolved"
    if not expected_url or result.get("url") != expected_url:
        return "wrong"
    text = result.get("untrusted_text")
    if (result.get("truncated") is not False or not isinstance(text, str) or not text.strip()
            or not expected_evidence or expected_evidence.casefold() not in text.casefold()):
        return "unproven"
    return "fresh"


async def measure_one(browser, client, tools: VerifiedTools | None, arm: str,
                      agent: LocalChooser, start_url: str, prompt: str, subject: str,
                      urls: frozenset[str], *, router: NavigationRouter | None) -> tuple[dict, dict]:
    before_calls, before_tokens, before_errors = agent.calls, agent.tokens, agent.errors
    agent.decisions.clear()
    tool_calls_before = tools.calls if tools else 0
    link_choices = 0
    fallback = False
    fallback_ms = 0.0
    clicks = 0
    browser_docs = 0
    compass_unsure_reason = None
    partial = False
    navigation = None

    async def browse_fn(_task=None, _start=None):
        nonlocal fallback, fallback_ms, clicks, browser_docs
        fallback = arm != "browser"
        res = await browser_navigate(browser, agent, start_url, prompt, subject, urls)
        fallback_ms = res["ms"]
        clicks = res["clicks"]
        browser_docs = res["documents"]
        return res

    async def choose_fn(links, repair):
        nonlocal link_choices
        link_choices += 1
        pair = len(links) == 2 and not repair
        selected = await agent.select(prompt, links[:20], repair=repair, probe_pair=pair)
        if not selected:
            return None
        if pair:
            other = next((item["ref"] for item in links if item["ref"] != selected["ref"]), None)
            if other:
                return selected["ref"], other
        return selected["ref"]

    # Spy on MCP calls so we capture exact Compass unsure reason before fallback!
    class SpyClient:
        def __init__(self, inner):
            self.inner = inner

        async def call_tool(self, name, kwargs):
            nonlocal compass_unsure_reason, partial
            resp = await self.inner.call_tool(name, kwargs)
            sc = getattr(resp, "structured_content", None)
            if isinstance(sc, dict) and sc.get("status") == "unsure":
                compass_unsure_reason = sc.get("reason")
            if isinstance(sc, dict) and sc.get("status") == "observation" and sc.get("truncated"):
                partial = True
            return resp

    started = time.perf_counter()
    try:
        if arm == "browser":
            result = await browse_fn()
        else:
            compass = Compass(SpyClient(client), choose=choose_fn, browse=browse_fn, timeout_s=25, router=router)
            result = await compass.run(prompt, start_url)
    except Exception as exc:
        result = {"error": type(exc).__name__}
    elapsed_ms = round((time.perf_counter() - started) * 1000, 2)

    if not isinstance(result, dict):
        result = {"error": "Invalid result"}
    navigation = result.get("navigation")
    calls = tools.calls - tool_calls_before if tools else 0

    return result, {
        "ms": elapsed_ms,
        "navigation": navigation,
        "partial_observation": partial,
        "fallback": fallback,
        "fallback_ms": fallback_ms,
        "unsure_reason": compass_unsure_reason,
        "model_calls": agent.calls - before_calls,
        "tokens": agent.tokens - before_tokens,
        "model_errors": agent.errors - before_errors,
        "tool_calls": calls,
        "bypassed": fallback and not calls,
        "link_choices": link_choices,
        "browser_clicks": clicks,
        "browser_docs": browser_docs,
        "landed_url": result.get("url", ""),
        "error": result.get("error"),
    }


def summarize_rows(rows: list[dict], verification: list[dict]) -> dict:
    out = {}
    for arm in ARMS:
        items = [r[arm] for r in rows]
        times = sorted(x["ms"] for x in items)
        n = len(items)
        fresh = sum(x["outcome"] == "fresh" for x in items)
        abstained = sum(x["outcome"] == "abstained" for x in items)
        wrong = sum(x["outcome"] == "wrong" for x in items)
        errors = sum(x["outcome"] == "error" for x in items)
        verif_ms = sum(v["ms"] for v in verification) if arm == "network" else 0.0
        total_ms = sum(times) + verif_ms
        total_calls = sum(x["model_calls"] for x in items)
        total_tokens = sum(x["tokens"] for x in items)
        fb = sum(x["fallback"] for x in items)
        reasons: dict[str, int] = {}
        for x in items:
            if x.get("unsure_reason"):
                reasons[x["unsure_reason"]] = reasons.get(x["unsure_reason"], 0) + 1
        out[arm] = {
            "n": n,
            "fresh": fresh,
            "abstained": abstained,
            "unresolved": sum(x["outcome"] == "unresolved" for x in items),
            "unproven": sum(x["outcome"] == "unproven" for x in items),
            "wrong": wrong,
            "errors": errors,
            "mean_ms": round(statistics.fmean(times), 2) if n else 0.0,
            "median_ms": round(statistics.median(times), 2) if n else 0.0,
            "p90_ms": round(times[min(n - 1, math.ceil(0.9 * n) - 1)], 2) if n else 0.0,
            "verification_ms": round(verif_ms, 2),
            "ms_per_fresh": round(total_ms / fresh, 2) if fresh else None,
            "model_calls": total_calls,
            "model_calls_per_fresh": round(total_calls / fresh, 3) if fresh else None,
            "tokens": total_tokens,
            "tokens_per_fresh": round(total_tokens / fresh, 2) if fresh else None,
            "fallback": fb,
            "bypassed": sum(x["bypassed"] for x in items),
            "partial_observations": sum(x["partial_observation"] for x in items),
            "fallback_rate": round(fb / n, 3) if n else 0.0,
            "compass_hits": sum(x["outcome"] == "fresh" and bool(x["navigation"]) for x in items),
            "shared_hits": sum(x["outcome"] == "fresh" and x["navigation"] in ("shared", "shared_repaired") for x in items),
            "matched_hits": sum(x["outcome"] == "fresh" and x["navigation"] == "matched" for x in items),
            "learned_hits": sum(x["outcome"] == "fresh" and x["navigation"] == "learned" for x in items),
            "unsure_reasons": reasons,
        }
    return out


async def run_benchmark(db_path: str, llama_port: int, selected_families: set[str] | None) -> dict:
    active_families = [f for f in FAMILIES if not selected_families or f.name in selected_families]
    all_urls: set[str] = set()
    for fam in active_families:
        all_urls.update(family_urls(fam))
    for neg in NEGATIVES:
        if not selected_families or neg.name in selected_families:
            all_urls.update(neg.urls)
    catalog = frozenset(all_urls)

    workflows: dict[str, Workflow] = {}
    for fam in active_families:
        wf = build_workflow(fam, catalog)
        if wf is not None:
            workflows[fam.name] = wf

    # Only the cross-account tier changes identity. Normal repeats keep the cold store.
    tokens, tenants, routers = {}, {}, {}
    for acct in range(2):
        for arm in ("private", "network"):
            tok = tokens[acct, arm] = secrets.token_urlsafe(32)
            routers[acct, arm] = NavigationRouter(catalog)
            owner = tenant_id(tok)
            policies = tuple(workflows.values()) if arm == "network" else ()
            store = LayoutStore(db_path, owner, public_workflows=[w.policy for w in policies])
            tenants[owner] = VerifiedTools(
                store,
                PrivateTraces(owner, local=MemoryStore(":memory:")),
                urls=catalog,
                learn_journeys=True,
                allow_local=False,
                workflows=policies,
            )

    rows: list[dict] = []
    verification: list[dict] = []

    with serving(build_verified_app(tenants, per_minute=1000)) as endpoint:
        async with async_playwright() as pw, AsyncExitStack() as stack:
            agent = LocalChooser(await stack.enter_async_context(httpx.AsyncClient(
                base_url=f"http://127.0.0.1:{llama_port}", trust_env=False, timeout=30,
            )))
            browser = await pw.chromium.launch(headless=True)
            worker = BrowserThread.shared()
            try:
                worker.run(lambda _: None)
            finally:
                worker.done()

            clients = {}
            for key, tok in tokens.items():
                http = await stack.enter_async_context(httpx2.AsyncClient(headers={"Authorization": f"Bearer {tok}"}))
                client = await stack.enter_async_context(Client(streamable_http_client(endpoint, http_client=http), cache=None))
                clients[key] = (client, tenants[tenant_id(tok)])

            # Run each positive family through all phases
            for fam in active_families:
                plan = [("cold", 0, 0, fam.prompt)]
                plan.append(("exact", 0, 0, fam.prompt))
                plan.append(("reworded", 0, 0, fam.reworded))
                if len(fam.subjects) >= 2:
                    plan.append(("sibling", 0, 1, fam.prompt))
                if len(fam.subjects) >= 3:
                    plan.append(("shared_consumer", 1, 2, fam.prompt))

                for phase, acct, subj_idx, tmpl in plan:
                    subject, expected_url, evidence = fam.subjects[subj_idx]
                    prompt = tmpl.format(subject)
                    row = {
                        "family": fam.name,
                        "category": fam.category,
                        "kind": fam.kind,
                        "phase": phase,
                        "account": acct,
                        "subject": subject,
                        "prompt": prompt,
                        "expected_url": expected_url,
                    }
                    offset = len(rows) % 3
                    order = ARMS[offset:] + ARMS[:offset]
                    for arm in order:
                        client, tools = clients[acct, "private" if arm == "browser" else arm]
                        result, metrics = await measure_one(
                            browser, client, None if arm == "browser" else tools, arm,
                            agent, fam.start, prompt, subject, catalog,
                            router=routers.get((acct, arm)),
                        )
                        row[arm] = {**metrics, "outcome": grade(result, expected_url, evidence)}
                    rows.append(row)
                    print(
                        f"[{fam.name}:{phase}] "
                        + " | ".join(
                            f"{a}={row[a]['outcome']}({row[a]['ms']:.0f}ms,nav={row[a]['navigation']},fb={int(row[a]['fallback'])},mc={row[a]['model_calls']})"
                            for a in ARMS
                        ),
                        file=sys.stderr,
                        flush=True,
                    )
                    # After cold contributor completes, attempt operator curation for network arm
                    if phase == "cold" and fam.name in workflows:
                        t0 = time.perf_counter()
                        ok = await asyncio.to_thread(
                            verify_and_publish,
                            clients[0, "network"][1].layouts,
                            workflows[fam.name],
                            allow_local=False,
                        )
                        ms = round((time.perf_counter() - t0) * 1000, 2)
                        verification.append({"family": fam.name, "published": ok, "ms": ms})
                        print(f"  [curate:{fam.name}] published={ok} ({ms:.0f}ms)", file=sys.stderr, flush=True)

            # Run negative controls
            active_negatives = [n for n in NEGATIVES if not selected_families or n.name in selected_families]
            for neg in active_negatives:
                row = {
                    "family": neg.name,
                    "category": neg.category,
                    "kind": "negative",
                    "phase": "negative",
                    "account": 1,
                    "subject": neg.prompt,
                    "prompt": neg.prompt,
                    "expected_url": None,
                }
                offset = len(rows) % 3
                for arm in ARMS[offset:] + ARMS[:offset]:
                    client, tools = clients[1, "private" if arm == "browser" else arm]
                    result, metrics = await measure_one(
                        browser, client, None if arm == "browser" else tools, arm,
                        agent, neg.start, neg.prompt, neg.prompt, catalog,
                        router=routers.get((1, arm)),
                    )
                    row[arm] = {**metrics, "outcome": grade(result, None, None)}
                rows.append(row)
                print(
                    f"[{neg.name}:negative] "
                    + " | ".join(
                        f"{a}={row[a]['outcome']}({row[a]['ms']:.0f}ms,fb={int(row[a]['fallback'])},mc={row[a]['model_calls']})"
                        for a in ARMS
                    ),
                    file=sys.stderr,
                    flush=True,
                )

            await browser.close()

    by_category = {
        cat: summarize_rows([r for r in rows if r["category"] == cat], [])
        for cat in dict.fromkeys(r["category"] for r in rows)
    }
    by_phase = {
        ph: summarize_rows([r for r in rows if r["phase"] == ph], [])
        for ph in dict.fromkeys(r["phase"] for r in rows)
    }
    pos_rows = [r for r in rows if r["category"] != "negative"]
    return {
        "scope": "Development-only real-world public website diagnostic ($0 API spend, local Qwen3-1.7B). Never reuse these sites as an independent held-out claim set.",
        "model": agent.model,
        "api_usd": 0,
        "workflows_configured": sorted(workflows.keys()),
        "verification": verification,
        "all": summarize_rows(rows, verification),
        "positive_only": summarize_rows(pos_rows, verification),
        "by_category": by_category,
        "by_phase": by_phase,
        "rows": rows,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--llama-port", type=int, required=True)
    parser.add_argument("--families", type=str, default="", help="Comma-separated subset of family names")
    parser.add_argument("--out", type=str, default="", help="Optional JSON report path")
    args = parser.parse_args()
    logging.basicConfig(level=logging.WARNING)
    selected = {x.strip() for x in args.families.split(",") if x.strip()} or None
    with tempfile.TemporaryDirectory() as folder:
        report = asyncio.run(run_benchmark(str(Path(folder) / "memory.sqlite"), args.llama_port, selected))
    payload = json.dumps(report, indent=2)
    if args.out:
        Path(args.out).parent.mkdir(parents=True, exist_ok=True)
        Path(args.out).write_text(payload, encoding="utf-8")
    else:
        print(payload)


if __name__ == "__main__":
    main()
