"""Local cross-account navigation diagnostic, including contributor and curation costs. Not a release gate."""
from __future__ import annotations

import argparse
import asyncio
import json
import logging
import secrets
import tempfile
import threading
import time
from contextlib import AsyncExitStack
from http.server import ThreadingHTTPServer
from pathlib import Path

import httpx
import httpx2
from journey_bench import LocalChooser, Pages, Task, measure, summarize
from mcp import Client
from mcp.client.streamable_http import streamable_http_client
from playwright.async_api import async_playwright

from atlas.compass.capabilities import resolve_task
from atlas.compass.journeys import RouteGoal
from atlas.compass.layout_store import LayoutStore
from atlas.compass.memory_store import MemoryStore
from atlas.compass.pageweb import BrowserThread
from atlas.compass.private_traces import PrivateTraces
from atlas.compass.verified_e2e import serving
from atlas.compass.verified_mcp import VerifiedTools, build_verified_app, tenant_id
from atlas.compass.workflows import Workflow, verify_and_publish

ARMS = ("browser", "private", "network")
FAMILIES = {
    "release": (("numpy", "scipy", "pandas"), "Find the latest release of {}", "What is the current {} version?"),
    "docs": (("Python", "Rust", "Kotlin"), "Open the documentation for {}", "Read the {} manual"),
    "product": (("Oak Chair", "Pine Desk", "Beech Table"), "Open the product page for {}", "Show me the {} item page"),
}


def destination(kind, subject):
    prefix = {"product": "items", "docs": "docs", "release": "project"}[kind]
    return "/" + prefix + "/" + subject.lower().replace(" ", "-")


class Site(Pages):
    def do_GET(self):
        if self.path not in self.server.pages:
            self.send_error(404)
            return
        self.send_text(self.server.pages[self.path], ctype="text/html")


def fixture(version, drift=False, ambiguous=False):
    pages = {"/news": "News", "/contact": "Contact us"}
    for kind, (subjects, _, _) in FAMILIES.items():
        menu = []
        for subject in subjects:
            path = destination(kind, subject)
            title = subject + (f" 2.{version}.0" if kind == "release" else "")
            pages[path] = f"<h1>{title}</h1>Edition {version}"
            menu.append(f'<a href="{path}">{subject}</a>')
        if version % 2:
            menu.reverse()
        if kind == "docs":
            pages["/docs"] = " ".join(menu)
            continue
        label = "Software packages" if kind == "release" else "Furniture catalog"
        if ambiguous:
            label = "Registry" if kind == "release" else "Furniture"
        choice = f'<a href="/{kind}/browse">{"Browse" if drift else label}</a>'
        options = [choice, '<a href="/news">News</a>', '<a href="/contact">Contact</a>']
        pages["/" + kind] = " ".join(options[version % 3:] + options[:version % 3])
        pages[f"/{kind}/browse"] = " ".join(menu)
    return pages


def totals(rows, checks):
    stats = summarize(rows, ARMS)
    for arm, data in stats.items():
        verification = sum(c["ms"] for c in checks) if arm == "network" else 0
        data["verification_ms"] = round(verification, 2)
        data["verification_documents"] = sum(c["documents"] for c in checks) if arm == "network" else 0
        data["shared_hits"] = sum(row[arm]["navigation"] == "shared" for row in rows)
        data["shared_repairs"] = sum(row[arm]["navigation"] == "shared_repaired" for row in rows)
        elapsed = sum(row[arm]["ms"] for row in rows) + verification
        for unit, value in (("ms", elapsed), ("tokens", data["tokens"]), ("model_calls", data["model_calls"])):
            data[unit + "_per_fresh"] = round(value / data["fresh"], 3) if data["fresh"] else None
    return stats


async def run(site, db, count, port, ambiguous):
    base = f"http://127.0.0.1:{site.server_port}"
    site.documents = 0
    site.pages = fixture(0)
    urls = frozenset(base + path for path in site.pages)
    workflows = {}
    for kind, (subjects, prompt, _) in FAMILIES.items():
        start = base + "/" + kind
        goals = tuple(RouteGoal(start, s, resolve_task(prompt.format(s), start, urls)) for s in subjects)
        workflows[kind] = Workflow(goals, frozenset({start + "/browse"} & urls))
    tokens, tenants = {}, {}
    for i in range(count + 1):
        for arm in ("private", "network"):
            token = tokens[i, arm] = secrets.token_urlsafe(32)
            owner = tenant_id(token)
            policies = tuple(workflows.values()) if arm == "network" else ()
            store = LayoutStore(db, owner, public_workflows=[w.policy for w in policies])
            tenants[owner] = VerifiedTools(store, PrivateTraces(owner, local=MemoryStore(":memory:")),
                                          urls=urls, learn_journeys=True, allow_local=True, workflows=policies)
    rows, checks = [], []
    with serving(build_verified_app(tenants, per_minute=1000)) as endpoint:
        async with async_playwright() as pw, AsyncExitStack() as stack:
            agent = LocalChooser(await stack.enter_async_context(httpx.AsyncClient(
                base_url=f"http://127.0.0.1:{port}", trust_env=False, timeout=20)))
            browser = await pw.chromium.launch()
            worker = BrowserThread.shared()
            try:
                worker.run(lambda _: None)
            finally:
                worker.done()
            clients = {}
            for key, token in tokens.items():
                http = await stack.enter_async_context(httpx2.AsyncClient(headers={"Authorization": f"Bearer {token}"}))
                client = await stack.enter_async_context(Client(streamable_http_client(endpoint, http_client=http), cache=None))
                clients[key] = (client, tenants[tenant_id(token)])
            for i in range(count + 1):
                phases = ["exact", "reworded", "sibling"] if i else ["cold"]
                if i == count:
                    phases += ["rename", "missing"]
                for phase in phases:
                    for kind, (subjects, prompt, rewrite) in FAMILIES.items():
                        if phase == "rename" and kind == "docs":
                            continue
                        version = len(rows) + 1
                        site.pages = fixture(version, phase == "rename", ambiguous)
                        subject = subjects[2 if phase in ("sibling", "missing") else 0]
                        end = destination(kind, subject)
                        evidence = f"2.{version}.0" if kind == "release" else f"Edition {version}"
                        if phase == "missing":
                            site.pages[end] = "<h1>Unavailable</h1>"
                            evidence = None
                        task = Task(kind, "medium", "/" + kind, (), subject, end, evidence,
                                    (rewrite if phase == "reworded" else prompt).format(subject))
                        row = {"family": kind, "account": i, "phase": phase, "expected": "fresh" if evidence else "abstained"}
                        offset = version % 3
                        for arm in ARMS[offset:] + ARMS[:offset]:
                            client, tools = clients[i, "private" if arm == "browser" else arm]
                            row[arm] = await measure(browser, client, tools, base, task, arm, agent, urls, site)
                        rows.append(row)
                        if not i:
                            before, started = site.documents, time.perf_counter()
                            ok = await asyncio.to_thread(verify_and_publish, clients[i, "network"][1].layouts,
                                                         workflows[kind], allow_local=True)
                            checks.append({"family": kind, "published": ok, "documents": site.documents - before,
                                           "ms": round((time.perf_counter() - started) * 1000, 2)})
            await browser.close()
    return {"scope": "Loopback fixtures, local link chooser, no answer grading or external accuracy claim",
            "model": agent.model, "api_usd": 0, "consumers": count, "ambiguous": ambiguous, "verification": checks,
            "all": totals(rows, checks), "by_phase": {
                phase: totals([r for r in rows if r["phase"] == phase], [])
                for phase in dict.fromkeys(r["phase"] for r in rows)}, "rows": rows}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--consumers", type=int, choices=range(1, 11), default=4)
    parser.add_argument("--llama-port", type=int, required=True)
    parser.add_argument("--ambiguous", action="store_true", help="Use menu labels without a task-family noun")
    args = parser.parse_args()
    logging.basicConfig(level=logging.WARNING)
    with ThreadingHTTPServer(("127.0.0.1", 0), Site) as server, tempfile.TemporaryDirectory() as folder:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            print(json.dumps(asyncio.run(run(server, str(Path(folder) / "memory.sqlite"),
                                             args.consumers, args.llama_port, args.ambiguous)), indent=2))
        finally:
            server.shutdown()
            thread.join(timeout=5)
