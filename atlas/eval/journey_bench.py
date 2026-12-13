"""Loopback navigation diagnostic. Use --llama-port for a local link chooser, never release grading."""
from __future__ import annotations

import argparse
import asyncio
import json
import logging
import math
import re
import runpy
import secrets
import statistics
import sys
import threading
import time
from contextlib import AsyncExitStack
from dataclasses import dataclass
from http.server import ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

import httpx
import httpx2
from mcp import Client
from mcp.client.streamable_http import streamable_http_client
from playwright.async_api import async_playwright

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from atlas.compass.journey_client import Compass, navigate_or_browse  # noqa: E402
from atlas.compass.journeys import parse_dynamic_pages  # noqa: E402
from atlas.compass.layout_store import LayoutStore  # noqa: E402
from atlas.compass.memory_store import MemoryStore  # noqa: E402
from atlas.compass.pageweb import BrowserThread  # noqa: E402
from atlas.compass.private_traces import PrivateTraces  # noqa: E402
from atlas.compass.verified_e2e import serving  # noqa: E402
from atlas.compass.verified_mcp import VerifiedTools, build_verified_app, tenant_id  # noqa: E402

FIXTURES = ROOT / "tests" / "fixtures"
SITE = runpy.run_path(str(FIXTURES / "real_tasks" / "server.py"))
ARMS = ("browser", "guided", "cold", "compass")


@dataclass(frozen=True)
class Task:
    name: str
    risk: str
    start: str
    links: tuple[str, ...]
    heading: str
    end: str
    evidence: str | None
    prompt: str | None = None


def tasks(version):
    return [
        Task("spec", "low", "/docs", ("Spec",), "CommonMark Spec", "/docs/spec", "2024-01-28"),
        Task("package", "low", "/docs", ("Package",), "nginx 1.30.7-1", "/docs/package", "IMAP/POP3 proxy"),
        Task("router", "medium", "/", ("Alpha Router", "Compare with the other router"),
             "Beta Router", "/compare/b", "12.50"),
        Task("delayed-app", "medium", "/", ("Nebula Speaker application",), "Nebula Speaker", "/spa",
             "Nebula Speaker portable audio"),
        Task("book-ab", "medium", "/books", ("Browse" if version else "Catalog",), "Sharp Objects",
             "/book", f"{47 + version}.82"),
        Task("missing", "medium", "/docs", ("Spec",), "Missing section", "/docs/spec", None),
        Task("feed", "high", "/feed", ("Item",), "Alpha Widget", "/items/alpha-widget", "AW-11"),
        Task("personalized", "high", "/selection", ("Item",), "Beta Gadget", "/items/beta-gadget", "BG-22"),
    ]


class Pages(SITE["FixtureHandler"]):
    def send_html(self, body, status=200):
        self.server.documents += 1
        super().send_html(body, status)

    def send_text(self, text, status=200, ctype="text/plain; charset=utf-8"):
        if ctype.startswith("text/html"):
            self.server.documents += 1
        super().send_text(text, status, ctype)

    def do_GET(self):
        version = self.server.version
        if self.path == "/docs":
            links = ['<a href="/docs/spec">Spec</a>', '<a href="/docs/package">Package</a>']
            self.send_text(" ".join(reversed(links) if version % 2 else links), ctype="text/html")
        elif self.path in ("/docs/spec", "/docs/package"):
            name = "spec_versions" if self.path.endswith("spec") else "pkg_details"
            self.send_html((FIXTURES / "http" / f"{name}.html").read_bytes())
        elif self.path == "/books":
            label = "Browse" if version else "Catalog"
            self.send_text(f'<a href="/book">{label}</a>', ctype="text/html")
        elif self.path == "/book":
            name = ("book_v1", "book_v2_ab", "book_banner")[version % 3]
            self.send_html((FIXTURES / f"{name}.html").read_bytes().replace(b"47.82", f"{47 + version}.82".encode()))
        elif self.path == "/feed":
            self.send_text('<a href="/items/alpha-widget">Item</a>', ctype="text/html")
        elif self.path == "/selection":
            self.send_text('Recommended for you <a href="/items/beta-gadget">Item</a>', ctype="text/html")
        else:
            super().do_GET()


class LocalChooser:
    """Select from a live menu without access to the fixture route or grading key."""

    def __init__(self, http):
        self.http = http
        self.model = None
        self.calls = self.tokens = self.errors = 0
        self.decisions = {}

    async def select(self, heading, options, *, repair=False, probe_pair=False):
        if not options or len(options) > 23:
            return None
        # Only for this attempt: on fallback bind the same decision to a
        # freshly enumerated identical menu. No ref or page data is replayed.
        key = (heading, tuple((item["label"], item["url"]) for item in options))
        if key in self.decisions:
            return options[self.decisions[key]]
        if len(options) == 1 and not repair:
            return options[0]
        # We can cover a previously walked two-way fork in one try and one
        # correction. This is a navigation choice, never proof of the goal.
        if probe_pair or len(options) <= 2 and all(item.get("familiar") for item in options):
            self.decisions[key] = 0
            return options[0]
        choices = dict(zip("ABCDEFGHIJKLMNOPQRSTUVW", options))
        menu = "\n".join(f"{letter}: {item['label']} {urlsplit(item['url']).path}"
                         for letter, item in choices.items())
        request = {
            "messages": [
                {"role": "system", "content": "Which category is the best place to look? The page may be one or "
                 "more links deeper. Select the closest topic. Return only the letter."},
                {"role": "user", "content": f"{menu}\nWhere can I find {heading}?"},
            ],
            "temperature": 0, "seed": 0, "max_tokens": 6, "cache_prompt": False,
            "grammar": "root ::= " + " | ".join(f'"{letter}"' for letter in choices),
        }
        if len(options) == 1:
            request["messages"][0]["content"] = (
                "Decide whether this link could lead to the requested page. A for a plausible route, X to decline.")
            request["grammar"] = 'root ::= "A" | "X"'
        self.calls += 1
        try:
            response = await self.http.post("/v1/chat/completions", json=request)
            data = response.raise_for_status().json()
            self.model = data["model"]
            self.tokens += data["usage"]["total_tokens"]
            letter = data["choices"][0]["message"]["content"].strip()
            if letter == "X":
                return None
            selected = choices[letter]
            self.decisions[key] = options.index(selected)
            return selected
        except Exception:
            self.errors += 1
            raise


async def browser_route(tab, agent, goal, heading, urls):
    seen = set()
    clicks = 0
    repaired = False
    parent = None
    while clicks < 4 + int(repaired):
        seen.add(tab.url)
        if await tab.locator("#spa-root").count():
            await tab.locator("#spa-ready").wait_for()
        if await heading.count():
            break
        links = await tab.get_by_role("link").evaluate_all("els => els.map(el => ({label: el.innerText, url: el.href}))")
        candidates = [link for link in links if link["url"] in urls and link["url"] not in seen]
        if not candidates and parent and not repaired:
            await tab.goto(parent)
            repaired = True
            continue
        choice = await agent.select(goal, candidates)
        if not choice:
            break
        link = tab.get_by_role("link", name=choice["label"], exact=True)
        if await link.count() != 1 or await link.evaluate("el => el.href") != choice["url"]:
            break
        clicks += 1
        parent = tab.url if len(candidates) > 1 else None
        await link.click()
    return clicks


async def measure(browser, client, tools, base, task, arm, agent, urls, site):
    decisions, calls = 0, tools.calls
    fallback = completed = False
    browser_ms = clicks = 0
    documents = site.documents
    navigation = None
    before = (agent.calls, agent.tokens, agent.errors) if agent else (0, 0, 0)
    if agent:
        agent.decisions.clear()

    async def browse():
        nonlocal fallback, completed, browser_ms, clicks
        fallback = arm != "browser"
        began = time.perf_counter()
        context = await browser.new_context(service_workers="block")
        try:
            await context.route("**/*", lambda r: r.continue_() if r.request.url.startswith(base + "/")
                                and r.request.method == "GET" else r.abort())
            tab = await context.new_page()
            tab.set_default_timeout(3000)
            await tab.goto(base + task.start)
            if task.prompt and task.name == "release":
                heading = tab.get_by_role("heading", name=re.compile(rf"^{re.escape(task.heading)} \d+(?:\.\d+)+$"))
            else:
                heading = tab.get_by_role("heading", name=task.heading, exact=True)
            if agent:
                clicks = await browser_route(tab, agent, task.prompt or task.heading, heading, urls)
            else:
                for label in task.links:
                    clicks += 1
                    await tab.get_by_role("link", name=label, exact=True).click()
                if task.end == "/spa":
                    await tab.locator("#spa-ready").wait_for()
            text = await tab.locator("body").inner_text() if await heading.count() == 1 else None
            completed = True
            return {"url": tab.url, "untrusted_text": text}
        finally:
            await context.close()
            browser_ms = round(1000 * (time.perf_counter() - began), 2)

    async def choose(links, repair):
        nonlocal decisions
        decisions += 1
        if agent:
            pair = arm in ("cold", "compass") and len(links) == 2 and not repair
            selected = await agent.select(task.prompt or task.heading, links, repair=repair, probe_pair=pair)
            if pair:
                return selected["ref"], next(item["ref"] for item in links if item != selected)
            return selected["ref"] if selected else None
        matches = [link["ref"] for link in links if link["label"] in task.links]
        return matches[0] if len(matches) == 1 else None

    start = time.perf_counter()
    try:
        if arm == "browser":
            result = await browse()
        elif task.prompt:
            compass = Compass(client, choose=choose, browse=lambda *_: browse())
            result = await compass.run(task.prompt, base + task.start)
        else:
            result = await navigate_or_browse(client, base + task.start, task.heading, choose=choose, browse=browse,
                                              script_first=arm in ("cold", "compass"))
        text = result.get("untrusted_text")
        navigation = result.get("navigation")
        if "answer" in result:
            outcome = "wrong"
        elif not text:
            outcome = "abstained"
        elif result["url"] != base + task.end or task.evidence is None or task.evidence not in text:
            outcome = "wrong"
        else:
            outcome = "fresh"
    except Exception as exc:
        outcome = "error:" + type(exc).__name__
    return {"outcome": outcome, "ms": round(1000 * (time.perf_counter() - start), 2),
            "navigation": navigation, "documents": site.documents - documents,
            "model_calls": agent.calls - before[0] if agent else 0,
            "tokens": agent.tokens - before[1] if agent else 0,
            "model_errors": agent.errors - before[2] if agent else 0,
            "tool_calls": tools.calls - calls, "link_choices": decisions, "browser_clicks": clicks, "fallback": fallback,
            "fallback_complete": fallback and completed, "fallback_ms": browser_ms if fallback else 0}


def summarize(rows, arms=ARMS):
    summary = {}
    for arm in arms:
        results = [row[arm] for row in rows]
        times = sorted(item["ms"] for item in results)
        summary[arm] = {
            "n": len(results), "mean_ms": round(statistics.mean(times), 2),
            "p90_ms": times[math.ceil(0.9 * len(times)) - 1],
            **{k: sum(item["outcome"] == k for item in results) for k in ("fresh", "abstained", "wrong")},
            "errors": sum(item["outcome"].startswith("error:") for item in results),
            **{k: sum(item[k] for item in results)
               for k in ("tool_calls", "link_choices", "browser_clicks", "documents", "fallback", "fallback_complete",
                         "model_calls", "tokens", "model_errors")},
            "matched": sum(item["navigation"] == "matched" for item in results),
            "fallback_ms": round(sum(item["fallback_ms"] for item in results), 2),
        }
        for kind in ("wrong", "abstained"):
            summary[arm][kind + "_rate"] = summary[arm][kind] / len(results)
    return summary


async def run(site, rounds, llama_port=None):
    site.documents = 0
    base = f"http://127.0.0.1:{site.server_port}"
    paths = {path for task in tasks(0) for path in (task.start, task.end)} | {"/compare/a"}
    urls = frozenset(base + path for path in paths)
    assets = [base + "/static/spa.js", base + "/api/spa"]
    dynamic = parse_dynamic_pages(json.dumps({base + "/spa": {"ready_heading": "Nebula Speaker",
                                                              "resources": assets}}), urls)
    # Keep the guided control's per-pass tenancy. Cold starts with empty
    # navigation memory even if another task just visited the same menu.
    tokens = [secrets.token_urlsafe(32) for _ in range(rounds + 3)]
    tenants = {}
    for token in tokens:
        owner = tenant_id(token)
        tenants[owner] = VerifiedTools(LayoutStore(":memory:", owner), PrivateTraces(owner, local=MemoryStore(":memory:")),
                                       urls=urls, allow_local=True, learn_journeys=True, dynamic_pages=dynamic)
    rows = []
    with serving(build_verified_app(tenants, per_minute=1000)) as endpoint:
        async with async_playwright() as pw, AsyncExitStack() as stack:
            agent = None
            if llama_port is not None:
                http = await stack.enter_async_context(httpx.AsyncClient(
                    base_url=f"http://127.0.0.1:{llama_port}", trust_env=False, timeout=15))
                agent = LocalChooser(http)
            browser = await pw.chromium.launch()
            # Both browser processes start before timing; no page or layout is preloaded.
            worker = BrowserThread.shared()
            try:
                worker.run(lambda _: None)
            finally:
                worker.done()
            clients = []
            for token in tokens:
                http = await stack.enter_async_context(httpx2.AsyncClient(headers={"Authorization": f"Bearer {token}"}))
                client = await stack.enter_async_context(Client(streamable_http_client(endpoint, http_client=http), cache=None))
                clients.append((client, tenants[tenant_id(token)]))
            for version in range(rounds + 1):
                site.version = version
                for i, task in enumerate(tasks(version)):
                    row = {"task": task.name, "volatility": task.risk, "visit": version}
                    offset = (i + version) % len(ARMS)
                    for arm in ARMS[offset:] + ARMS[:offset]:
                        client, tools = clients[version + 1 if arm == "guided" else -1 if arm == "cold" else 0]
                        if arm == "cold":
                            tools.layouts.close()
                            tools.layouts = LayoutStore(":memory:", tenant_id(tokens[-1]))
                            tools.guides.clear()
                        row[arm] = await measure(browser, client, tools, base, task, arm, agent, urls, site)
                    row["expected"] = "fresh" if task.evidence is not None else "abstained"
                    rows.append(row)
            await browser.close()
    repeated = [row for row in rows if row["visit"]]
    return {"scope": "loopback local link choice" if agent else "loopback scripted navigation",
            "rounds": rounds, "browser_version": browser.version,
            "release_evidence": False, "model": agent.model if agent else None,
            "model_calls": agent.calls if agent else 0, "usd": 0, "first": summarize([row for row in rows if not row["visit"]]),
            "repeat": summarize(repeated), "by_class": {
                level: summarize([r for r in repeated if r["volatility"] == level])
                for level in ("low", "medium", "high")}, "rows": rows}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--rounds", type=int, choices=range(1, 21), default=3)
    parser.add_argument("--llama-port", type=int, help="Local llama.cpp server on 127.0.0.1 with reasoning disabled")
    args = parser.parse_args()
    logging.getLogger("httpx2").setLevel(logging.WARNING)
    logging.getLogger("httpx").setLevel(logging.WARNING)
    with ThreadingHTTPServer(("127.0.0.1", 0), Pages) as site:
        site.state = SITE["FixtureState"]()
        thread = threading.Thread(target=site.serve_forever, daemon=True)
        thread.start()
        try:
            report = asyncio.run(run(site, args.rounds, args.llama_port))
        finally:
            site.shutdown()
            thread.join(timeout=3)
    print(json.dumps(report, indent=2))
    raise SystemExit(int(any(row[arm]["outcome"] != row["expected"] or row[arm]["model_errors"]
                             or row[arm]["documents"] < 1
                             or (arm == "cold" and row[arm]["navigation"] == "matched")
                             or (arm != "browser" and row["volatility"] == "high" and not row[arm]["fallback_complete"])
                             or row[arm]["fallback"] != row[arm]["fallback_complete"]
                             for row in report["rows"] for arm in ARMS)))
