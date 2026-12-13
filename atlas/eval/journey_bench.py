"""Offline paired browser vs MCP navigation. No model, live sites, answer grading or release evidence."""
from __future__ import annotations

import argparse
import asyncio
import json
import logging
import math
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

import httpx2
from mcp import Client
from mcp.client.streamable_http import streamable_http_client
from playwright.async_api import async_playwright

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from atlas.compass.journey_client import navigate_or_browse  # noqa: E402
from atlas.compass.journeys import parse_dynamic_pages  # noqa: E402
from atlas.compass.layout_store import LayoutStore  # noqa: E402
from atlas.compass.memory_store import MemoryStore  # noqa: E402
from atlas.compass.pageweb import BrowserThread  # noqa: E402
from atlas.compass.private_traces import PrivateTraces  # noqa: E402
from atlas.compass.verified_e2e import serving  # noqa: E402
from atlas.compass.verified_mcp import VerifiedTools, build_verified_app, tenant_id  # noqa: E402

FIXTURES = ROOT / "tests" / "fixtures"
SITE = runpy.run_path(str(FIXTURES / "real_tasks" / "server.py"))
ARMS = ("browser", "guided", "compass")


@dataclass(frozen=True)
class Task:
    name: str
    risk: str
    start: str
    links: tuple[str, ...]
    heading: str
    end: str
    evidence: str | None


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


async def measure(browser, client, tools, base, task, arm):
    decisions, calls = 0, tools.calls
    fallback = completed = False
    browser_ms = clicks = 0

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
            for label in task.links:
                clicks += 1
                await tab.get_by_role("link", name=label, exact=True).click()
            if task.end == "/spa":
                await tab.locator("#spa-ready").wait_for()
            heading = tab.get_by_role("heading", name=task.heading, exact=True)
            text = await tab.locator("body").inner_text() if await heading.count() == 1 else None
            completed = True
            return {"url": tab.url, "untrusted_text": text}
        finally:
            await context.close()
            browser_ms = round(1000 * (time.perf_counter() - began), 2)

    async def choose(links, repair):
        nonlocal decisions
        decisions += 1
        matches = [link["ref"] for link in links if link["label"] in task.links]
        return matches[0] if len(matches) == 1 else None

    start = time.perf_counter()
    try:
        result = (await browse() if arm == "browser" else
                  await navigate_or_browse(client, base + task.start, task.heading, choose=choose, browse=browse))
        text = result.get("untrusted_text")
        if "answer" in result or result["url"] != base + task.end:
            outcome = "wrong"
        elif not text:
            outcome = "abstained"
        elif task.evidence is None or task.evidence not in text:
            outcome = "wrong"
        else:
            outcome = "fresh"
    except Exception as exc:
        outcome = "error:" + type(exc).__name__
    return {"outcome": outcome, "ms": round(1000 * (time.perf_counter() - start), 2),
            "tool_calls": tools.calls - calls, "link_choices": decisions, "browser_clicks": clicks, "fallback": fallback,
            "fallback_complete": fallback and completed, "fallback_ms": browser_ms if fallback else 0}


def summarize(rows):
    summary = {}
    for arm in ARMS:
        results = [row[arm] for row in rows]
        times = sorted(item["ms"] for item in results)
        summary[arm] = {
            "n": len(results), "mean_ms": round(statistics.mean(times), 2),
            "p90_ms": times[math.ceil(0.9 * len(times)) - 1],
            **{k: sum(item["outcome"] == k for item in results) for k in ("fresh", "abstained", "wrong")},
            "errors": sum(item["outcome"].startswith("error:") for item in results),
            **{k: sum(item[k] for item in results)
               for k in ("tool_calls", "link_choices", "browser_clicks", "fallback", "fallback_complete")},
            "fallback_ms": round(sum(item["fallback_ms"] for item in results), 2),
        }
        for kind in ("wrong", "abstained"):
            summary[arm][kind + "_rate"] = summary[arm][kind] / len(results)
    return summary


async def run(site, rounds):
    base = f"http://127.0.0.1:{site.server_port}"
    paths = {path for task in tasks(0) for path in (task.start, task.end)} | {"/compare/a"}
    urls = frozenset(base + path for path in paths)
    assets = [base + "/static/spa.js", base + "/api/spa"]
    dynamic = parse_dynamic_pages(json.dumps({base + "/spa": {"ready_heading": "Nebula Speaker",
                                                              "resources": assets}}), urls)
    # The guided control uses the identical MCP stack but a new tenant on
    # every pass. Only the Compass tenant can benefit from a previous visit.
    tokens = [secrets.token_urlsafe(32) for _ in range(rounds + 2)]
    tenants = {}
    for token in tokens:
        owner = tenant_id(token)
        tenants[owner] = VerifiedTools(LayoutStore(":memory:", owner), PrivateTraces(owner, local=MemoryStore(":memory:")),
                                       urls=urls, allow_local=True, learn_journeys=True, dynamic_pages=dynamic)
    rows = []
    with serving(build_verified_app(tenants, per_minute=1000)) as endpoint:
        async with async_playwright() as pw, AsyncExitStack() as stack:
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
                        client, tools = clients[version + 1 if arm == "guided" else 0]
                        row[arm] = await measure(browser, client, tools, base, task, arm)
                    row["expected"] = "fresh" if task.evidence is not None else "abstained"
                    rows.append(row)
            await browser.close()
    repeated = [row for row in rows if row["visit"]]
    return {"scope": "loopback scripted navigation, not agent accuracy", "release_evidence": False,
            "model_calls": 0, "usd": 0, "first": summarize([row for row in rows if not row["visit"]]),
            "repeat": summarize(repeated), "by_class": {
                level: summarize([r for r in repeated if r["volatility"] == level])
                for level in ("low", "medium", "high")}, "rows": rows}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--rounds", type=int, choices=range(1, 21), default=3)
    args = parser.parse_args()
    logging.getLogger("httpx2").setLevel(logging.WARNING)
    with ThreadingHTTPServer(("127.0.0.1", 0), Pages) as site:
        site.state = SITE["FixtureState"]()
        thread = threading.Thread(target=site.serve_forever, daemon=True)
        thread.start()
        try:
            report = asyncio.run(run(site, args.rounds))
        finally:
            site.shutdown()
            thread.join(timeout=3)
    print(json.dumps(report, indent=2))
    raise SystemExit(int(any(row[arm]["outcome"] != row["expected"]
                             or row[arm]["fallback"] != row[arm]["fallback_complete"]
                             for row in report["rows"] for arm in ARMS)))
