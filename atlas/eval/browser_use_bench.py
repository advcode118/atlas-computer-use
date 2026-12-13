"""Offline development diagnostic. With the browser_use extra and llama.cpp on
127.0.0.1:18937, run from the repo root (set PYTHONPATH=atlas):

    python -m eval.browser_use_bench --output reports/new-run.json

Three new loopback origins, changing menus and evidence, one anonymous tab
per request. Only the grader sees the expected URL and evidence. Both arms
use the same constrained Browser Use controller, not free-form Python.
Wall time includes per-request startup and context teardown, not the shared
Chromium, Browser Use daemon or model server startup. Extra handoff time is
the paired difference to first agent invocation, not total fallback cost.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import socket
import statistics
import sys
import threading
import time
from contextlib import ExitStack, closing, contextmanager
from http.server import ThreadingHTTPServer
from pathlib import Path

import httpx
from playwright.sync_api import sync_playwright

os.environ["ANONYMIZED_TELEMETRY"] = "false"
os.environ["BROWSER_USE_LOGGING_LEVEL"] = "error"

from atlas.compass.layout_store import LayoutStore  # noqa: E402
from atlas.compass.memory_store import MemoryStore  # noqa: E402
from atlas.compass.private_traces import PrivateTraces  # noqa: E402
from atlas.compass.verified_mcp import VerifiedTools, tenant_id  # noqa: E402
from eval.browser_use_reader import BROWSER_USE_VERSION, attached_reader  # noqa: E402
from eval.journey_bench import LocalChooser, Pages  # noqa: E402
from eval.real_web_bench import grade  # noqa: E402

ARMS = ("browser_use", "compass")
SITES = {
    "docs": ("docs", (), ("Ruby", "Kotlin", "Python", "Rust"), ("Read {} docs", "Open documentation for {}")),
    "product": ("items", ("Products",), ("Oak Chair", "Pine Desk", "Blue Lamp", "Red Sofa"),
                ("Open product {}", "Show me the {} item page")),
    "release": ("project", ("Software packages", "Package directory"), ("numpy", "scipy", "pandas", "flask"),
                ("Find latest release of {}", "What is the current {} version?")),
}


class Site(Pages):
    def do_GET(self):
        self.send_text(self.server.pages.get(self.path, "Not found"),
                       status=200 if self.path in self.server.pages else 404, ctype="text/html")


@contextmanager
def origin():
    with ThreadingHTTPServer(("127.0.0.1", 0), Site) as site:
        thread = threading.Thread(target=site.serve_forever, daemon=True)
        thread.start()
        try:
            yield site
        finally:
            site.shutdown()
            thread.join()


def scenario(kind, turn):
    prefix, directories, names, prompts = SITES[kind]
    pages = {"/press": "<h1>News</h1>", "/about": "<h1>About us</h1>"}
    current = "/"
    for depth, label in enumerate(directories):
        target = f"/section-{depth}"
        if turn >= 7 and depth == len(directories) - 1:
            label = "Product catalog" if kind == "product" else "Package listing"
        options = [f'<a href="{target}">{label}</a>', '<a href="/press">News</a>', '<a href="/about">About us</a>']
        shift = (turn + depth) % 3
        pages[current] = " | ".join(options[shift:] + options[:shift])
        current = target
    subject = "Missing" if turn == 5 else names[turn % len(names)]
    links = []
    expected = evidence = None
    # The second subject is absent during the demonstration.
    for number, name in enumerate(names):
        if turn == 0 and number == 1:
            continue
        path = "/" + prefix + "/" + name.lower().replace(" ", "-")
        links.append(f'<a href="{path}">{name}</a>')
        title = "Other" if turn == 10 and name == subject else name
        value = f"{number + 1}.{turn}.0" if kind == "release" else f"Edition {turn}-{number}."
        heading = f"{title} {value}" if kind == "release" else title
        pages[path] = f"<h1>{heading}</h1><p>{value}</p>"
        if name == subject and turn != 10:
            expected, evidence = path, value
    if turn % 2:
        links.reverse()
    pages[current] = " | ".join(links)
    return pages, prompts[turn % 2].format(subject), expected, evidence


def measure(arm, browser, read, tools, site, start, task, port):
    site.documents = 0
    metrics = {"clicks": 0, "agent_steps": 0, "model_calls": 0, "tokens": 0, "fallback": False,
               "handoff_ms": None, "verification_ms": 0, "verification_documents": 0}
    returned = None

    def elapsed():
        return round((time.perf_counter() - began) * 1000, 2)

    async def choose(prompt, menu):
        async with httpx.AsyncClient(base_url=f"http://127.0.0.1:{port}", trust_env=False, timeout=20) as client:
            chooser = LocalChooser(client)
            try:
                return await chooser.select(prompt, menu)
            finally:
                metrics["model_calls"] += chooser.calls
                metrics["tokens"] += chooser.tokens
                if chooser.model:
                    metrics["model"] = chooser.model

    def browse(task, start, visit):
        nonlocal returned
        metrics["fallback"] = True
        metrics["handoff_ms"] = elapsed()
        metrics["no_applicable_link"] = visit.no_applicable_link
        result = read(visit.page, task, start, choose, metrics, no_applicable_link=visit.no_applicable_link)
        returned = elapsed(), site.documents
        return result

    began = time.perf_counter()
    previous = tools.learning_stats.copy()
    try:
        if arm == "compass":
            result = tools.run_in_browser(browser, task, start, browse=browse)
        else:
            with closing(browser.new_context(java_script_enabled=False, service_workers="block")) as context:
                # This server serves only static in-memory documents and cannot redirect.
                context.route("**/*", lambda r: r.continue_() if r.request.method == "GET"
                              and r.request.resource_type == "document" and r.request.url.startswith(start) else r.abort())
                page = context.new_page()
                page.goto(start, timeout=12000)
                metrics["handoff_ms"] = elapsed()
                result = read(page, task, start, choose, metrics)
    except Exception as exc:
        print(f"{arm}: {type(exc).__name__}: {exc}", file=sys.stderr)
        result = {"error": type(exc).__name__}
    metrics.update(ms=elapsed(), documents=site.documents, navigation=result.get("navigation", "browser"))
    if arm == "compass" and tools.background_learning:
        if not tools.drain_learning():
            raise TimeoutError("Background check did not finish before the fixture changed")
        metrics["drain_ms"] = round(elapsed() - metrics["ms"], 2)
        metrics["documents"] = site.documents
    if "verification_ms" in result:
        metrics["verification_ms"] = result["verification_ms"]
        metrics["verification_documents"] = site.documents - result["steps"]
    if returned and site.documents > returned[1]:
        metrics["verification_ms"] = (round(tools.learning_stats["verification_ms"] - previous["verification_ms"], 2)
                                      if tools.background_learning else round(metrics["ms"] - returned[0], 2))
        metrics["verification_documents"] = site.documents - returned[1]
    return result, metrics


def summary(rows):
    def timings(values):
        return {"mean": round(statistics.mean(values), 2), "median": round(statistics.median(values), 2),
                "p90": sorted(values)[math.ceil(.9 * len(values)) - 1]} if values else {}

    data = {}
    for arm in ARMS:
        items = [r[arm] for r in rows]
        data[arm] = {
            "wall_ms": timings([x["ms"] for x in items]),
            "including_drain_ms": round(sum(x["ms"] + x.get("drain_ms", 0) for x in items), 2),
            **{k: round(sum(x[k] for x in items), 2) for k in
               ("ms", "documents", "agent_steps", "clicks", "model_calls", "tokens", "fallback",
                "verification_ms", "verification_documents")},
            **{k: sum(x["outcome"] == k for x in items) for k in
               ("fresh", "abstained", "unproven", "wrong", "unresolved", "error")},
            "incorrect_abstentions": sum(r["positive"] and r[arm]["outcome"] == "abstained" for r in rows),
        }
    base, opt = (data[a] for a in ARMS)
    hits = sum(r["positive"] and r["compass"]["navigation"] == "matched"
               and r["compass"]["outcome"] == "fresh" for r in rows)
    data["repaired_fresh"] = sum(r["compass"]["navigation"] in ("renamed", "shortened")
                                 and r["compass"]["outcome"] == "fresh" for r in rows)
    pairs = [(r["compass"]["handoff_ms"], r["browser_use"]["handoff_ms"]) for r in rows
             if r["compass"]["fallback"] and r["browser_use"]["handoff_ms"] is not None]
    data.update(native_fresh=hits, positives=sum(r["positive"] for r in rows),
                handoff_ms=timings([a for a, _ in pairs]),
                extra_handoff_ms=timings([round(a - b, 2) for a, b in pairs]),
                speedup=round(base["ms"] / opt["ms"], 3) if opt["ms"] else None)
    for key in ("model_calls", "tokens"):
        data[key + "_saved_pct"] = round(100 * (1 - opt[key] / base[key]), 2) if base[key] else None
    return data


def run(port, background_learning=False):
    rows = []
    digest = hashlib.sha256()
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        debug_port = sock.getsockname()[1]
    with ExitStack() as stack:
        pw = stack.enter_context(sync_playwright())
        browser = stack.enter_context(closing(pw.chromium.launch(args=[f"--remote-debugging-port={debug_port}"])))
        browser.new_page()
        read = stack.enter_context(attached_reader(debug_port))
        sites = {kind: stack.enter_context(origin()) for kind in SITES}
        starts = {k: f"http://127.0.0.1:{site.server_port}/" for k, site in sites.items()}
        roots = frozenset(starts.values())
        owner = tenant_id("offline")
        tools = stack.enter_context(closing(VerifiedTools(
            LayoutStore(":memory:", owner), PrivateTraces(owner, local=MemoryStore(":memory:")),
            urls=roots, allow_local=True, learn_journeys=True, discovery_roots=roots,
            background_learning=background_learning)))
        for turn in range(14):
            for kind, site in sites.items():
                case = scenario(kind, turn)
                digest.update(json.dumps(case).encode())
                site.pages, task, path, proof = case
                start = starts[kind]
                row = {"kind": kind, "turn": turn, "positive": path is not None}
                for arm in ARMS if len(rows) % 2 == 0 else reversed(ARMS):
                    result, metrics = measure(arm, browser, read, tools, site, start, task, port)
                    metrics["outcome"] = grade(result, start + path[1:] if path else None, proof)
                    row[arm] = metrics
                rows.append(row)
                print(kind, turn, *(f"{row[a]['outcome']} {row[a]['ms']}ms" for a in ARMS), flush=True)
                if any(row[a]["outcome"] == "error" for a in ARMS):
                    raise RuntimeError("Agent or fixture error; refusing to score a partial run")
    return {"development_only": True, "browser_use_version": BROWSER_USE_VERSION,
            "background_learning": background_learning, "learning": tools.learning_stats,
            "workload_sha256": digest.hexdigest(), "summary": summary(rows),
            "warm": summary([r for r in rows if r["turn"] != 0]), "rows": rows}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=18937)
    parser.add_argument("--background-learning", action="store_true")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    report = run(args.port, args.background_learning)
    with args.output.open("x", encoding="utf-8") as out:
        json.dump(report, out, indent=2)
        out.write("\n")
    print(json.dumps(report["summary"], indent=2))
