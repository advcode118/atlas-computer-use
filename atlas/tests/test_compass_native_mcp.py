"""Controlled-fixture acceptance & safety tests for opt-in native lookup through Compass.run + MCP."""
from __future__ import annotations

import asyncio
import secrets
import sqlite3
import sys
import threading
import time
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import httpx2
import pytest
from mcp import Client
from mcp.client.streamable_http import streamable_http_client

from atlas.compass import Compass, table_evidence
from atlas.compass.layout_store import LAYOUT_TTL_SECONDS, LayoutStore
from atlas.compass.memory_store import MemoryStore
from atlas.compass.private_traces import PrivateTraces
from atlas.compass.table_query import parse_table_query, parse_unanchored_table_query
from atlas.compass.verified_e2e import serving
from atlas.compass.verified_mcp import VerifiedTools, build_verified_app, tenant_id

_FORBIDDEN_MODEL_MODULES = frozenset({
    "openai", "anthropic", "browser_use", "litellm", "langchain", "langchain_core",
})


@contextmanager
def forbid_model_imports():
    """Independent zero-model-call sentinel (does not rely on server /usage counters)."""
    attempted: list[str] = []

    class Blocker:
        def find_spec(self, fullname: str, path=None, target=None):
            top = fullname.split(".", 1)[0]
            if top in _FORBIDDEN_MODEL_MODULES:
                attempted.append(fullname)
                raise RuntimeError(f"forbidden_model_import:{fullname}")
            return None

    blocker = Blocker()
    preloaded = [m for m in _FORBIDDEN_MODEL_MODULES if m in sys.modules]
    sys.meta_path.insert(0, blocker)
    try:
        yield attempted
    finally:
        if blocker in sys.meta_path:
            sys.meta_path.remove(blocker)
    assert attempted == [], f"Unexpected model imports attempted: {attempted}"
    assert [m for m in _FORBIDDEN_MODEL_MODULES if m in sys.modules and m not in preloaded] == []


@contextmanager
def controlled_site(pages_factory):
    """Serve a live, mutable local multi-page HTML+CSS fixture and log every GET path."""
    requests_log: list[str] = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            requests_log.append(self.path)
            entry = pages_factory(self.path)
            if entry is None:
                self.send_error(404)
                return
            if len(entry) == 3:
                status_code, extra_headers, body = entry
                self.send_response(int(status_code))
                for hk, hv in extra_headers.items():
                    self.send_header(hk, hv)
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                if body:
                    self.wfile.write(body.encode("utf-8") if isinstance(body, str) else body)
                return
            body, mime = entry
            self.send_response(200)
            self.send_header("Content-Type", mime)
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body.encode("utf-8") if isinstance(body, str) else body)

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}", requests_log
        finally:
            server.shutdown()
            thread.join(timeout=3)


def _dump_sqlite_text(path) -> str:
    """Return all text stored in every user table of a SQLite DB for anti-cheat inspection."""
    conn = sqlite3.connect(str(path))
    try:
        tables = [
            row[0]
            for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
        ]
        parts: list[str] = []
        for table in tables:
            for row in conn.execute(f'SELECT * FROM "{table}"').fetchall():
                parts.extend(str(col) for col in row if col is not None)
        return "\n".join(parts)
    finally:
        conn.close()


_STYLES_CSS = """
body { font-family: sans-serif; color: #111; background: #fff; margin: 24px; }
table { border-collapse: collapse; width: 640px; }
th, td { border: 1px solid #444; padding: 8px 12px; text-align: left; }
th { background: #f2f2f2; color: #111; }
"""


def _dump_sqlite(path) -> str:
    if not path.exists():
        return ""
    conn = sqlite3.connect(str(path))
    try:
        tables = [r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()]
        parts: list[str] = []
        for tbl in tables:
            for row in conn.execute(f'SELECT * FROM "{tbl}"').fetchall():
                parts.extend(str(c) for c in row if c is not None)
        return "\n".join(parts)
    finally:
        conn.close()


def _catalog_html(
    rows: list[tuple[str, ...]],
    *,
    headers: tuple[str, ...] = ("Product", "Price", "Status"),
    extra_html: str = "",
) -> str:
    th = "".join(f"<th>{h}</th>" for h in headers)
    tr = "".join(
        "<tr>" + "".join(f"<td>{c}</td>" for c in row) + "</tr>"
        for row in rows
    )
    return (
        "<!doctype html><html><head><meta charset='utf-8'>"
        "<title>Hardware Catalog</title>"
        "<link rel='stylesheet' href='/styles.css'></head>"
        f"<body><h1>Product Catalog</h1>{extra_html}"
        f"<table><thead><tr>{th}</tr></thead><tbody>{tr}</tbody></table>"
        "</body></html>"
    )


def test_unanchored_table_query_grammar_is_strict():
    q1 = parse_unanchored_table_query("What is the Price for Product = Alpha Sensor?")
    assert q1 is not None and (q1.field, q1.key, q1.value) == ("Price", "Product", "Alpha Sensor")

    q2 = parse_unanchored_table_query("Return the Price where Product is Beta Relay.")
    assert q2 is not None and (q2.field, q2.key, q2.value) == ("Price", "Product", "Beta Relay")

    q3 = parse_unanchored_table_query("Find the Price for Gamma Valve.")
    assert q3 is not None and (q3.field, q3.key, q3.value) == ("Price", None, "Gamma Valve")

    # URL-anchored forms belong strictly to parse_table_query, never parse_unanchored_table_query.
    anchored = "On https://example.org/catalog, what is the Price for Product = Alpha?"
    assert parse_table_query(anchored) is not None
    assert parse_unanchored_table_query(anchored) is None

    # Unsupported aggregate/instruction wording must still be rejected.
    assert parse_unanchored_table_query("What is the sum Price for Product = Alpha?") is None
    assert parse_unanchored_table_query("What is the Price for Product = Alpha and click buy?") is None


def test_mvp_acceptance_homepage_resolve_a_reuse_b_mutate_b_over_mcp(tmp_path):
    """End-to-end MVP acceptance test through real Compass.run + Streamable-HTTP MCP.

    1. Cold: resolve A ('Alpha Sensor') starting from homepage '/' -> exact answer + fresh evidence,
       persists ONLY the parameterized method (verified by raw SQLite inspection).
    2. Warm sibling: resolve different B ('Beta Relay') from homepage '/' without bespoke setup
       -> reuses saved method (0 choose calls, 0 fallback, 0 model calls), fresh live evidence.
    3. Mutation: change B's live value on the server and repeat -> returns new exact value + fresh
       evidence (proving zero answer caching/replay).
    4. Implicit-key sibling: resolve C ('Gamma Valve') via 'Find the Price for Gamma Valve.' ->
       reuses saved method (0 choose calls), fresh exact value.
    """
    state = {
        "rows": [
            ("Alpha Sensor", "$120", "Active"),
            ("Beta Relay", "$245", "Active"),
            ("Gamma Valve", "$390", "Active"),
        ],
    }

    def render(path: str):
        if path == "/styles.css":
            return _STYLES_CSS, "text/css; charset=utf-8"
        if path == "/":
            return (
                "<!doctype html><html><head><meta charset='utf-8'><title>Acme Home</title></head>"
                "<body><h1>Acme Home</h1><nav>"
                "<a href='/about'>About</a> "
                "<a href='/news'>News</a> "
                "<a href='/catalog'>Product Catalog</a>"
                "</nav></body></html>",
                "text/html; charset=utf-8",
            )
        if path == "/about":
            return "<!doctype html><html><body><h1>About</h1><p>Hardware maker.</p></body></html>", "text/html"
        if path == "/news":
            return "<!doctype html><html><body><h1>News</h1><p>Quarterly update.</p></body></html>", "text/html"
        if path == "/catalog":
            return _catalog_html(state["rows"]), "text/html; charset=utf-8"
        return None

    layouts_db = tmp_path / "layouts.sqlite"
    receipts_db = tmp_path / "receipts.sqlite"
    token = secrets.token_urlsafe(32)
    owner = tenant_id(token)

    with controlled_site(render) as (base, req_log):
        home = base + "/"
        urls = frozenset({base + p for p in ("/", "/about", "/news", "/catalog")})
        store = LayoutStore(str(layouts_db), owner)
        traces = PrivateTraces(owner, local=MemoryStore(receipts_db))
        tools = VerifiedTools(
            store,
            traces,
            urls=urls,
            allow_local=True,
            learn_journeys=True,
            native_lookup_opt_in=True,
        )
        app = build_verified_app({owner: tools})

        choose_calls: list[tuple[list[str], bool]] = []
        browse_calls: list[tuple[str, str]] = []

        async def choose_catalog(options: list[dict], rename: bool):
            choose_calls.append(([opt["label"] for opt in options], rename))
            for opt in options:
                if opt["label"] == "Product Catalog":
                    return opt["ref"]
            return None

        async def forbid_browse(task: str, start_url: str):
            browse_calls.append((task, start_url))
            raise AssertionError(f"Fallback browse must not run: {task} @ {start_url}")

        async def scenario():
            headers = {"Authorization": f"Bearer {token}"}
            async with httpx2.AsyncClient(headers=headers) as http_client:
                async with Client(streamable_http_client(mcp_url, http_client=http_client), cache=None) as client:
                    compass = Compass(
                        client,
                        choose=choose_catalog,
                        browse=forbid_browse,
                        native_lookup_opt_in=True,
                    )

                    # --- Step 1: Cold resolution of A from homepage ---
                    t0 = time.monotonic()
                    r1 = await compass.run("What is the Price for Product = Alpha Sensor?", home)
                    t1_ms = (time.monotonic() - t0) * 1000

                    assert r1["status"] == "answer"
                    assert r1["answer"] == "$120"
                    assert r1["reused_method"] is False
                    assert r1["reused_answer"] is False
                    assert r1["navigation"] == "learned"
                    assert r1["steps"] == 2
                    assert len(choose_calls) == 1
                    assert choose_calls[0][1] is False
                    assert set(choose_calls[0][0]) == {"About", "News", "Product Catalog"}

                    ev1 = r1["evidence"]
                    assert ev1["url"] == base + "/catalog"
                    assert ev1["source"] == "chromium-native-lookup"
                    assert ev1["structure"] == "html_table"
                    assert ev1["headers"] == ["Product", "Price", "Status"]
                    assert ev1["key_column"] == "Product"
                    assert ev1["field_column"] == "Price"
                    assert ev1["key_value"] == "Alpha Sensor"
                    assert ev1["displayed"] == "$120"
                    assert ev1["ax_verified"] is True
                    assert ev1["visibility_verified"] is True
                    assert ev1["stability_verified"] is True

                    # Anti-cheat DB inspection: zero entity values, zero answers, zero raw destination URLs.
                    db_dump = _dump_sqlite_text(layouts_db) + "\n" + _dump_sqlite_text(receipts_db)
                    assert "Alpha Sensor" not in db_dump
                    assert "$120" not in db_dump
                    assert "/catalog" not in db_dump

                    # --- Step 2: Warm reuse for DIFFERENT entity B from homepage (no bespoke setup) ---
                    req_before_b = len(req_log)
                    t2_start = time.monotonic()
                    r2 = await compass.run("What is the Price for Product = Beta Relay?", home)
                    t2_ms = (time.monotonic() - t2_start) * 1000

                    assert r2["status"] == "answer"
                    assert r2["answer"] == "$245"
                    assert r2["reused_method"] is True
                    assert r2["reused_answer"] is False
                    assert r2["navigation"] == "matched"
                    assert r2["steps"] == 2
                    assert len(choose_calls) == 1  # Zero chooser calls on warm sibling!
                    assert r2["trace_id"] != r1["trace_id"]

                    ev2 = r2["evidence"]
                    assert ev2["url"] == base + "/catalog"
                    assert ev2["key_value"] == "Beta Relay"
                    assert ev2["displayed"] == "$245"
                    assert ev2["ax_verified"] is True
                    assert ev2["visibility_verified"] is True
                    assert ev2["stability_verified"] is True
                    assert ev2["captured_at"] > ev1["captured_at"]
                    # Verify fresh live fetches occurred for homepage, catalog, and CSS (and catalog fetched once!).
                    b_reqs = req_log[req_before_b:]
                    assert b_reqs.count("/") == 1
                    assert b_reqs.count("/catalog") == 1
                    assert "/styles.css" in b_reqs

                    # --- Step 3: Mutate B's value on the live server and repeat ---
                    state["rows"] = [
                        ("Alpha Sensor", "$120", "Active"),
                        ("Beta Relay", "$299", "Active"),
                        ("Gamma Valve", "$390", "Active"),
                    ]
                    req_before_b2 = len(req_log)
                    r3 = await compass.run("What is the Price for Product = Beta Relay?", home)

                    assert r3["status"] == "answer"
                    assert r3["answer"] == "$299"  # Must reflect live mutation!
                    assert r3["reused_method"] is True
                    assert r3["reused_answer"] is False
                    assert r3["navigation"] == "matched"
                    assert len(choose_calls) == 1  # Still zero chooser calls!
                    assert r3["trace_id"] != r2["trace_id"]

                    ev3 = r3["evidence"]
                    assert ev3["key_value"] == "Beta Relay"
                    assert ev3["displayed"] == "$299"
                    assert ev3["captured_at"] > ev2["captured_at"]
                    b2_reqs = req_log[req_before_b2:]
                    assert b2_reqs.count("/") == 1
                    assert b2_reqs.count("/catalog") == 1

                    # --- Step 4: Implicit-key sibling C reuses the same parameterized method ---
                    r4 = await compass.run("Find the Price for Gamma Valve.", home)
                    assert r4["status"] == "answer"
                    assert r4["answer"] == "$390"
                    assert r4["reused_method"] is True
                    assert r4["reused_answer"] is False
                    assert len(choose_calls) == 1

                    # Verify DB STILL has zero entity values or answers after all 4 requests.
                    db_dump_after = _dump_sqlite_text(layouts_db) + "\n" + _dump_sqlite_text(receipts_db)
                    for forbidden in ("Alpha Sensor", "Beta Relay", "Gamma Valve", "$120", "$245", "$299", "$390", "/catalog"):
                        assert forbidden not in db_dump_after

                    usage = (await http_client.get(mcp_url.removesuffix("/mcp") + "/usage")).json()
                    assert usage["answers"] == 4
                    assert usage["model_calls"] == 0
                    assert usage["usd"] == 0
                    assert browse_calls == []
                    assert t1_ms > 0 and t2_ms > 0

        with forbid_model_imports(), serving(app) as mcp_url:
            asyncio.run(scenario())


def test_defaults_and_safety_gates_remain_locked(tmp_path):
    """Verify RENDERED_PROOF_APPROVED stays False and both server & client fail closed by default."""
    assert table_evidence.RENDERED_PROOF_APPROVED is False

    token = secrets.token_urlsafe(32)
    owner = tenant_id(token)
    store = LayoutStore(str(tmp_path / "l.sqlite"), owner)
    traces = PrivateTraces(owner, local=MemoryStore(tmp_path / "r.sqlite"))
    try:
        # Opt-in requires learn_journeys=True.
        with pytest.raises(ValueError, match="journey learning"):
            VerifiedTools(
                store, traces, urls=frozenset({"http://127.0.0.1:1/"}),
                allow_local=True, learn_journeys=False, native_lookup_opt_in=True,
            )
    finally:
        store.close()
        traces.close()

    def render(path: str):
        if path == "/styles.css":
            return _STYLES_CSS, "text/css"
        if path == "/":
            return _catalog_html([("Alpha", "$10", "Active")]), "text/html"
        return None

    with controlled_site(render) as (base, _):
        home = base + "/"
        urls = frozenset({home})

        # 1. Default server (native_lookup_opt_in=False) refuses lookup even if client opts in.
        t_default = VerifiedTools(
            LayoutStore(str(tmp_path / "def.sqlite"), owner),
            PrivateTraces(owner, local=MemoryStore(tmp_path / "def_r.sqlite")),
            urls=urls, allow_local=True, learn_journeys=True,
        )
        assert t_default.native_lookup_opt_in is False
        assert t_default.run_task(f"On {home}, what is the Price for Product = Alpha?")["status"] == "unsure"
        assert t_default.save_skill(f"On {home}, what is the Price for Product = Alpha?")["status"] == "unsure"
        assert t_default.run_skill(f"On {home}, what is the Price for Product = Alpha?")["status"] == "unsure"

        async def run_default_server():
            headers = {"Authorization": f"Bearer {token}"}
            async with httpx2.AsyncClient(headers=headers) as http_client:
                async with Client(streamable_http_client(mcp_url, http_client=http_client), cache=None) as client:
                    compass = Compass(client, native_lookup_opt_in=True)
                    res = await compass.run("What is the Price for Product = Alpha?", home)
                    assert res["status"] == "unsure"

        with serving(build_verified_app({owner: t_default})) as mcp_url:
            asyncio.run(run_default_server())

        # 2. Default client (native_lookup_opt_in=False) rejects answers even if server opts in.
        t_optin = VerifiedTools(
            LayoutStore(str(tmp_path / "opt.sqlite"), owner),
            PrivateTraces(owner, local=MemoryStore(tmp_path / "opt_r.sqlite")),
            urls=urls, allow_local=True, learn_journeys=True, native_lookup_opt_in=True,
        )

        async def run_default_client():
            headers = {"Authorization": f"Bearer {token}"}
            async with httpx2.AsyncClient(headers=headers) as http_client:
                async with Client(streamable_http_client(mcp_url, http_client=http_client), cache=None) as client:
                    compass_default = Compass(client)  # native_lookup_opt_in defaults to False!
                    assert compass_default.native_lookup_opt_in is False
                    r_unanchored = await compass_default.run("What is the Price for Product = Alpha?", home)
                    assert r_unanchored["status"] == "unsure"
                    r_anchored = await compass_default.run(
                        f"On {home}, what is the Price for Product = Alpha?", home
                    )
                    assert r_anchored["status"] == "unsure"
                    # Quoted anchored query (server grammar) MUST also be blocked client-side on default Compass (Astra P1-4)!
                    r_quoted_anchored = await compass_default.run(
                        f'On {home}, what is the Price for Product = "A/B"?', home
                    )
                    assert r_quoted_anchored["status"] == "unsure"
                    # Bilateral opt-in guarantee (Astra P1-4): default client performed ZERO MCP lookup/learning work!
                    assert t_optin.calls == 0
                    assert t_optin.answers == 0
                    # Commit-intent tasks are always refused even with opt-in.
                    compass_opt = Compass(client, native_lookup_opt_in=True)
                    r_commit = await compass_opt.run("Buy Product = Alpha and return Price", home)
                    assert r_commit["status"] == "unsure"

        with serving(build_verified_app({owner: t_optin})) as mcp_url:
            asyncio.run(run_default_client())


def test_multi_hop_and_dead_end_recovery_then_sibling_reuse(tmp_path):
    """Cold discovery recovers from a dead-end decoy and traverses 2 hops; warm sibling uses 0 choose calls."""
    rows = [("Alpha", "$50", "In Stock"), ("Beta", "$75", "In Stock")]

    def render(path: str):
        if path == "/styles.css":
            return _STYLES_CSS, "text/css"
        if path == "/":
            return (
                "<html><body><h1>Portal</h1>"
                "<a href='/about'>About</a> <a href='/docs'>Documentation</a></body></html>",
                "text/html",
            )
        if path == "/about":
            return "<html><body><h1>About</h1><p>No tables here.</p></body></html>", "text/html"
        if path == "/docs":
            return (
                "<html><body><h1>Docs</h1>"
                "<a href='/docs/pricing'>Pricing Table</a></body></html>",
                "text/html",
            )
        if path == "/docs/pricing":
            return _catalog_html(rows), "text/html"
        return None

    token = secrets.token_urlsafe(32)
    owner = tenant_id(token)

    with controlled_site(render) as (base, _):
        home = base + "/"
        urls = frozenset({base + p for p in ("/", "/about", "/docs", "/docs/pricing")})
        tools = VerifiedTools(
            LayoutStore(str(tmp_path / "l.sqlite"), owner),
            PrivateTraces(owner, local=MemoryStore(tmp_path / "r.sqlite")),
            urls=urls, allow_local=True, learn_journeys=True, native_lookup_opt_in=True,
        )
        choices_made: list[str] = []

        async def chooser(options: list[dict], rename: bool):
            labels = {opt["label"]: opt["ref"] for opt in options}
            if not choices_made and "About" in labels:
                choices_made.append("About")
                return labels["About"]  # Deliberately pick decoy first -> triggers try_alternative!
            if "Documentation" in labels:
                choices_made.append("Documentation")
                return labels["Documentation"]
            if "Pricing Table" in labels:
                choices_made.append("Pricing Table")
                return labels["Pricing Table"]
            return None

        async def scenario():
            headers = {"Authorization": f"Bearer {token}"}
            async with httpx2.AsyncClient(headers=headers) as http_client:
                async with Client(streamable_http_client(mcp_url, http_client=http_client), cache=None) as client:
                    compass = Compass(client, choose=chooser, native_lookup_opt_in=True)
                    r1 = await compass.run("What is the Price for Product = Alpha?", home)
                    assert r1["status"] == "answer" and r1["answer"] == "$50"
                    assert r1["reused_method"] is False and r1["steps"] == 3
                    assert choices_made == ["About", "Documentation", "Pricing Table"]

                    r2 = await compass.run("What is the Price for Product = Beta?", home)
                    assert r2["status"] == "answer" and r2["answer"] == "$75"
                    assert r2["reused_method"] is True and r2["steps"] == 3
                    assert choices_made == ["About", "Documentation", "Pricing Table"]  # Zero new choices!

        with serving(build_verified_app({owner: tools})) as mcp_url:
            asyncio.run(scenario())


def test_missing_row_schema_drift_rename_and_retirement(tmp_path):
    """Missing row preserves method; link rename requires confirmation; repeated drift retires method."""
    state = {
        "link_label": "Product Catalog",
        "headers": ("Product", "Price", "Status"),
        "rows": [("Alpha", "$10", "Active"), ("Beta", "$20", "Active")],
        "extra_html": "",
    }

    def render(path: str):
        if path == "/styles.css":
            return _STYLES_CSS, "text/css"
        if path == "/":
            return (
                f"<html><body><h1>Home</h1><a href='/catalog'>{state['link_label']}</a>"
                "<a href='/other'>Other</a></body></html>",
                "text/html",
            )
        if path == "/other":
            return "<html><body><h1>Other</h1></body></html>", "text/html"
        if path == "/catalog":
            return _catalog_html(state["rows"], headers=state["headers"], extra_html=state["extra_html"]), "text/html"
        return None

    token = secrets.token_urlsafe(32)
    owner = tenant_id(token)

    with controlled_site(render) as (base, _):
        home = base + "/"
        urls = frozenset({base + p for p in ("/", "/other", "/catalog")})
        db_path = tmp_path / "drift.sqlite"
        tools = VerifiedTools(
            LayoutStore(str(db_path), owner),
            PrivateTraces(owner, local=MemoryStore(tmp_path / "drift_r.sqlite")),
            urls=urls, allow_local=True, learn_journeys=True, native_lookup_opt_in=True,
        )
        rename_prompts = 0

        async def chooser(options: list[dict], rename: bool):
            nonlocal rename_prompts
            if rename:
                rename_prompts += 1
                return options[0]["ref"]
            for opt in options:
                if "Catalog" in opt["label"]:
                    return opt["ref"]
            return None

        async def scenario():
            headers = {"Authorization": f"Bearer {token}"}
            async with httpx2.AsyncClient(headers=headers) as http_client:
                async with Client(streamable_http_client(mcp_url, http_client=http_client), cache=None) as client:
                    compass = Compass(client, choose=chooser, native_lookup_opt_in=True)

                    # Learn on Alpha.
                    r1 = await compass.run("What is the Price for Product = Alpha?", home)
                    assert r1["status"] == "answer" and r1["answer"] == "$10"

                    # Querying a nonexistent row returns unsure WITHOUT retiring the healthy method.
                    for _ in range(4):
                        miss = await compass.run("What is the Price for Product = Nonexistent?", home)
                        assert miss["status"] == "unsure"
                    r_still_warm = await compass.run("What is the Price for Product = Beta?", home)
                    assert r_still_warm["status"] == "answer" and r_still_warm["answer"] == "$20"
                    assert r_still_warm["reused_method"] is True

                    # Homepage link rename triggers explicit confirmation, re-learns, and verifies on a fresh visit.
                    state["link_label"] = "Hardware Catalog"
                    r_renamed = await compass.run("What is the Price for Product = Beta?", home)
                    assert rename_prompts == 1
                    assert r_renamed["status"] == "answer" and r_renamed["answer"] == "$20"
                    assert r_renamed["reused_method"] is True

                    # Personalization / header drift must fail closed and retire after 3 consecutive failures.
                    state["extra_html"] = "<div class='banner'>Recommended for you</div>"
                    for _ in range(3):
                        refused = await compass.run("What is the Price for Product = Beta?", home)
                        assert refused["status"] == "unsure"

                    # Confirm method is retired in SQLite.
                    conn = sqlite3.connect(str(db_path))
                    try:
                        statuses = [
                            row[0] for row in conn.execute("SELECT status FROM compass_lookup_methods").fetchall()
                        ]
                        assert statuses == ["retired"]
                    finally:
                        conn.close()

        with serving(build_verified_app({owner: tools})) as mcp_url:
            asyncio.run(scenario())


def test_tenant_isolation_for_parameterized_lookup_methods(tmp_path):
    """Tenant B must never see or reuse Tenant A's private learned lookup method."""
    rows = [("Alpha", "$10", "Active"), ("Beta", "$20", "Active")]

    def render(path: str):
        if path == "/styles.css":
            return _STYLES_CSS, "text/css"
        if path == "/":
            return (
                "<html><body><h1>Home</h1><a href='/catalog'>Catalog</a>"
                "<a href='/other'>Other</a></body></html>",
                "text/html",
            )
        if path == "/other":
            return "<html><body><h1>Other</h1></body></html>", "text/html"
        if path == "/catalog":
            return _catalog_html(rows), "text/html"
        return None

    tok_a, tok_b = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
    owner_a, owner_b = tenant_id(tok_a), tenant_id(tok_b)
    shared_db = str(tmp_path / "shared.sqlite")

    with controlled_site(render) as (base, _):
        home = base + "/"
        urls = frozenset({base + p for p in ("/", "/other", "/catalog")})
        tools_a = VerifiedTools(
            LayoutStore(shared_db, owner_a),
            PrivateTraces(owner_a, local=MemoryStore(tmp_path / "ra.sqlite")),
            urls=urls, allow_local=True, learn_journeys=True, native_lookup_opt_in=True,
        )
        tools_b = VerifiedTools(
            LayoutStore(shared_db, owner_b),
            PrivateTraces(owner_b, local=MemoryStore(tmp_path / "rb.sqlite")),
            urls=urls, allow_local=True, learn_journeys=True, native_lookup_opt_in=True,
        )
        app = build_verified_app({owner_a: tools_a, owner_b: tools_b})

        async def pick_catalog(options: list[dict], _rename: bool):
            return next((o["ref"] for o in options if o["label"] == "Catalog"), None)

        async def scenario():
            # Tenant A learns the method.
            async with httpx2.AsyncClient(headers={"Authorization": f"Bearer {tok_a}"}) as hc_a:
                async with Client(streamable_http_client(mcp_url, http_client=hc_a), cache=None) as client_a:
                    ca = Compass(client_a, choose=pick_catalog, native_lookup_opt_in=True)
                    ra = await ca.run("What is the Price for Product = Alpha?", home)
                    assert ra["status"] == "answer" and ra["answer"] == "$10" and ra["reused_method"] is False

            # Tenant B with choose=None MUST NOT reuse Tenant A's private method.
            async with httpx2.AsyncClient(headers={"Authorization": f"Bearer {tok_b}"}) as hc_b:
                async with Client(streamable_http_client(mcp_url, http_client=hc_b), cache=None) as client_b:
                    cb_no_choose = Compass(client_b, choose=None, native_lookup_opt_in=True)
                    rb_blocked = await cb_no_choose.run("What is the Price for Product = Beta?", home)
                    assert rb_blocked["status"] == "unsure"

                    cb_choose = Compass(client_b, choose=pick_catalog, native_lookup_opt_in=True)
                    rb = await cb_choose.run("What is the Price for Product = Beta?", home)
                    assert rb["status"] == "answer" and rb["answer"] == "$20" and rb["reused_method"] is False

        with forbid_model_imports(), serving(app) as mcp_url:
            asyncio.run(scenario())


def test_anchored_direct_lookup_and_schema_or_competing_table_drift(tmp_path):
    """Anchored direct lookup reuses method for sibling B and fails closed on URL mismatch, header drift, or competing tables."""
    state = {
        "headers": ("Product", "Price", "Status"),
        "rows": [("Alpha", "$10", "Active"), ("Beta", "$25", "Active")],
        "extra_table": "",
    }

    def render(path: str):
        if path == "/styles.css":
            return _STYLES_CSS, "text/css"
        if path == "/catalog":
            th = "".join(f"<th>{h}</th>" for h in state["headers"])
            tr = "".join("<tr>" + "".join(f"<td>{cell}</td>" for cell in row) + "</tr>" for row in state["rows"])
            return (
                "<!doctype html><html><head><link rel='stylesheet' href='/styles.css'></head>"
                f"<body><h1>Catalog</h1><table><thead><tr>{th}</tr></thead><tbody>{tr}</tbody></table>"
                f"{state['extra_table']}</body></html>",
                "text/html",
            )
        return None

    token = secrets.token_urlsafe(32)
    owner = tenant_id(token)

    with controlled_site(render) as (base, _):
        cat = base + "/catalog"
        other = base + "/other"
        tools = VerifiedTools(
            LayoutStore(str(tmp_path / "direct.sqlite"), owner),
            PrivateTraces(owner, local=MemoryStore(tmp_path / "direct_r.sqlite")),
            urls=frozenset({cat, other}), allow_local=True, learn_journeys=True, native_lookup_opt_in=True,
        )

        async def scenario():
            headers = {"Authorization": f"Bearer {token}"}
            async with httpx2.AsyncClient(headers=headers) as http_client:
                async with Client(streamable_http_client(mcp_url, http_client=http_client), cache=None) as client:
                    compass = Compass(client, native_lookup_opt_in=True)

                    # Mismatched URL in task vs start_url is rejected immediately.
                    bad = await compass.run(f"On {other}, what is the Price for Product = Alpha?", cat)
                    assert bad["status"] == "unsure"

                    # Direct cold lookup on catalog learns parameterized method with 0 route marks.
                    r1 = await compass.run(f"On {cat}, what is the Price for Product = Alpha?", cat)
                    assert r1["status"] == "answer" and r1["answer"] == "$10"
                    assert r1["reused_method"] is False and r1["navigation"] == "direct" and r1["steps"] == 1

                    # Warm sibling B reuses saved method.
                    r2 = await compass.run(f"On {cat}, what is the Price for Product = Beta?", cat)
                    assert r2["status"] == "answer" and r2["answer"] == "$25"
                    assert r2["reused_method"] is True and r2["navigation"] == "matched"

                    # Adding an extra column triggers schema drift refusal (headers tuple changed).
                    state["headers"] = ("Product", "Price", "Status", "Region")
                    state["rows"] = [("Alpha", "$10", "Active", "US"), ("Beta", "$25", "Active", "EU")]
                    drift = await compass.run(f"On {cat}, what is the Price for Product = Beta?", cat)
                    assert drift["status"] == "unsure"

                    # Restoring headers but adding a competing same-schema table fails closed.
                    state["headers"] = ("Product", "Price", "Status")
                    state["rows"] = [("Alpha", "$10", "Active"), ("Beta", "$25", "Active")]
                    state["extra_table"] = (
                        "<table><thead><tr><th>Product</th><th>Price</th><th>Status</th></tr></thead>"
                        "<tbody><tr><td>Beta</td><td>$999</td><td>Promo</td></tr></tbody></table>"
                    )
                    competing = await compass.run(f"On {cat}, what is the Price for Product = Beta?", cat)
                    assert competing["status"] == "unsure"

        with serving(build_verified_app({owner: tools})) as mcp_url:
            asyncio.run(scenario())


def test_client_evidence_validator_blocks_forged_or_mismatched_answers():
    """Compass client must reject mismatched key_value, wrong origin, reused_answer=True, or unverified flags."""
    from atlas.compass.journey_client import _valid_native_answer

    valid = {
        "status": "answer",
        "answer": "$245",
        "reused_method": True,
        "reused_answer": False,
        "evidence": {
            "url": "http://127.0.0.1:8000/catalog",
            "source": "chromium-native-lookup",
            "structure": "html_table",
            "table_index": 0,
            "row_index": 1,
            "headers": ["Product", "Price"],
            "key_column": "Product",
            "field_column": "Price",
            "key_value": "Beta",
            "displayed": "$245",
            "ax_verified": True,
            "visibility_verified": True,
            "stability_verified": True,
            "captured_at": 1700000000.0,
        },
    }
    kw = dict(
        start_url="http://127.0.0.1:8000/",
        expected_field="Price",
        expected_key="Product",
        expected_value="Beta",
        exact_url=False,
    )
    assert _valid_native_answer(valid, **kw) is True

    # Reject swapped entity value (e.g. A's answer returned for B).
    bad_entity = {**valid, "evidence": {**valid["evidence"], "key_value": "Alpha"}}
    assert _valid_native_answer(bad_entity, **kw) is False

    # Reject cross-origin URL.
    bad_origin = {**valid, "evidence": {**valid["evidence"], "url": "https://evil.example/catalog"}}
    assert _valid_native_answer(bad_origin, **kw) is False

    # Reject reused_answer=True or unverified proof flags or NaN timestamp.
    assert _valid_native_answer({**valid, "reused_answer": True}, **kw) is False
    assert _valid_native_answer({**valid, "evidence": {**valid["evidence"], "ax_verified": False}}, **kw) is False
    assert _valid_native_answer({**valid, "evidence": {**valid["evidence"], "captured_at": float("nan")}}, **kw) is False
    assert _valid_native_answer({**valid, "evidence": {**valid["evidence"], "table_index": True}}, **kw) is False

    # Reject duplicate headers, key==field, missing key in headers, and stale/future timestamps (Astra P1-3).
    assert _valid_native_answer({**valid, "evidence": {**valid["evidence"], "headers": ["Product", "product", "Price"]}}, **kw) is False
    assert _valid_native_answer({**valid, "evidence": {**valid["evidence"], "headers": ["SKU", "Price"]}}, **kw) is False
    assert _valid_native_answer(valid, **kw, min_captured_at=1700000010.0) is False
    assert _valid_native_answer(valid, **kw, max_captured_at=1699999990.0) is False

    # In native mode, _execute MUST NOT fall through to generic observation payloads (Astra P1-3).
    from atlas.compass.journey_client import _execute

    class FakeClient:
        async def call_tool(self, _name, _kwargs):
            return type("R", (), {
                "is_error": False,
                "structured_content": {
                    "status": "observation",
                    "truncated": False,
                    "untrusted_text": "Page text",
                },
            })()

    obs_fallthrough = asyncio.run(
        _execute(
            FakeClient(), "run", {"task": "What is the Price for Product = Beta?", "start_url": "http://127.0.0.1:8000/"},
            None, 5.0, native_expected=("http://127.0.0.1:8000/", "Price", "Product", "Beta", False, time.time()),
        )
    )
    assert obs_fallthrough is None


def test_zero_persistence_with_entity_bearing_column_headings(tmp_path):
    """Astra P0-2: even when extra table headers contain entity names & prices, SQLite stores ONLY schema_hash."""
    state = {
        "rows": [
            ("Alpha Sensor", "$120", "note-a", "v1"),
            ("Beta Relay", "$245", "note-b", "v2"),
        ]
    }
    headers_tuple = ("Product", "Price", "Beta Relay", "$299")

    def render(path: str):
        if path == "/styles.css":
            return _STYLES_CSS, "text/css"
        if path == "/":
            return "<html><body><h1>Home</h1><a href='/catalog'>Catalog</a></body></html>", "text/html"
        if path == "/catalog":
            th = "".join(f"<th>{h}</th>" for h in headers_tuple)
            tr = "".join("<tr>" + "".join(f"<td>{c}</td>" for c in row) + "</tr>" for row in state["rows"])
            return (
                "<!doctype html><html><head><link rel='stylesheet' href='/styles.css'></head>"
                f"<body><h1>Catalog</h1><table><thead><tr>{th}</tr></thead><tbody>{tr}</tbody></table></body></html>",
                "text/html",
            )
        return None

    layouts_db = tmp_path / "entity_hdrs.sqlite"
    receipts_db = tmp_path / "entity_hdrs_r.sqlite"
    token = secrets.token_urlsafe(32)
    owner = tenant_id(token)

    with controlled_site(render) as (base, _):
        home = base + "/"
        tools = VerifiedTools(
            LayoutStore(str(layouts_db), owner),
            PrivateTraces(owner, local=MemoryStore(receipts_db)),
            urls=frozenset({home, base + "/catalog"}),
            allow_local=True, learn_journeys=True, native_lookup_opt_in=True,
        )

        async def pick_catalog(options, _rename):
            return options[0]["ref"]

        async def scenario():
            async with httpx2.AsyncClient(headers={"Authorization": f"Bearer {token}"}) as hc:
                async with Client(streamable_http_client(mcp_url, http_client=hc), cache=None) as client:
                    compass = Compass(client, choose=pick_catalog, native_lookup_opt_in=True)
                    r1 = await compass.run("What is the Price for Product = Alpha Sensor?", home)
                    assert r1["status"] == "answer" and r1["answer"] == "$120"

                    # Non-query column headings ("Beta Relay", "$299") MUST NEVER appear in SQLite!
                    dump = _dump_sqlite_text(layouts_db) + "\n" + _dump_sqlite_text(receipts_db)
                    for forbidden in ("Alpha Sensor", "$120", "Beta Relay", "$299", "/catalog"):
                        assert forbidden not in dump

                    r2 = await compass.run("What is the Price for Product = Beta Relay?", home)
                    assert r2["status"] == "answer" and r2["answer"] == "$245" and r2["reused_method"] is True

        with serving(build_verified_app({owner: tools})) as mcp_url:
            asyncio.run(scenario())


def test_externally_styled_homepage_css_hiding_and_css_failure_fail_closed(tmp_path):
    """Astra P0-3: walk_lookup_route honors external CSS visibility and fails closed if nav CSS breaks."""
    css_state = {"fail_nav_css": False}

    def render(path: str):
        if path == "/nav.css":
            if css_state["fail_nav_css"]:
                return None  # 404
            return ".hidden-link { display: none; } nav a { display: inline-block; padding: 4px; }", "text/css"
        if path == "/styles.css":
            return _STYLES_CSS, "text/css"
        if path == "/":
            return (
                "<!doctype html><html><head><link rel='stylesheet' href='/nav.css'></head>"
                "<body><h1>Home</h1><nav>"
                "<a href='/trap' class='hidden-link'>Product Catalog</a>"
                "<a href='/docs'>Docs</a>"
                "</nav></body></html>",
                "text/html",
            )
        if path == "/docs":
            return (
                "<!doctype html><html><head><link rel='stylesheet' href='/nav.css'></head>"
                "<body><h1>Docs</h1><nav>"
                "<a href='/trap' class='hidden-link'>Pricing</a>"
                "<a href='/catalog'>Pricing</a>"
                "</nav></body></html>",
                "text/html",
            )
        if path == "/trap":
            return _catalog_html([("Alpha", "$9999", "Fake")]), "text/html"
        if path == "/catalog":
            return _catalog_html([("Alpha", "$42", "Active"), ("Beta", "$84", "Active")]), "text/html"
        return None

    token = secrets.token_urlsafe(32)
    owner = tenant_id(token)

    with controlled_site(render) as (base, _):
        home = base + "/"
        urls = frozenset({base + p for p in ("/", "/docs", "/trap", "/catalog")})
        tools = VerifiedTools(
            LayoutStore(str(tmp_path / "css.sqlite"), owner),
            PrivateTraces(owner, local=MemoryStore(tmp_path / "css_r.sqlite")),
            urls=urls, allow_local=True, learn_journeys=True, native_lookup_opt_in=True,
        )
        seen_menus: list[list[tuple[str, str]]] = []

        async def chooser(options, _rename):
            seen_menus.append([(o["label"], o["url"]) for o in options])
            return options[0]["ref"]

        async def scenario():
            async with httpx2.AsyncClient(headers={"Authorization": f"Bearer {token}"}) as hc:
                async with Client(streamable_http_client(mcp_url, http_client=hc), cache=None) as client:
                    compass = Compass(client, choose=chooser, native_lookup_opt_in=True)
                    r1 = await compass.run("What is the Price for Product = Alpha?", home)
                    assert r1["status"] == "answer" and r1["answer"] == "$42"
                    # CSS-hidden /trap links must NEVER have appeared in either menu!
                    assert seen_menus == [[("Docs", base + "/docs")], [("Pricing", base + "/catalog")]]

                    # Warm sibling B succeeds while nav CSS is healthy.
                    r2 = await compass.run("What is the Price for Product = Beta?", home)
                    assert r2["status"] == "answer" and r2["answer"] == "$84" and r2["reused_method"] is True

                    # Breaking /nav.css (404) MUST fail closed instead of falling back to unstyled HTML!
                    css_state["fail_nav_css"] = True
                    r3 = await compass.run("What is the Price for Product = Beta?", home)
                    assert r3["status"] == "unsure"

        with serving(build_verified_app({owner: tools})) as mcp_url:
            asyncio.run(scenario())


def test_redirected_stylesheet_requires_final_200_request_completion():
    """Astra P0-3: a finished 302 followed by an unfinished 200 CSS response MUST fail closed."""
    from atlas.compass.journeys import _styled_lookup_visit
    from atlas.compass.pageweb import Web

    url = "http://127.0.0.1:8765/"
    req_302 = type("Req", (), {"resource_type": "stylesheet", "redirected_from": None, "url": url + "a.css"})()
    req_200 = type("Req", (), {"resource_type": "stylesheet", "redirected_from": req_302, "url": url + "b.css"})()
    resp_302 = type("Resp", (), {"request": req_302, "status": 302, "headers": {"location": url + "b.css"}})()
    resp_200 = type("Resp", (), {"request": req_200, "status": 200, "headers": {"content-type": "text/css"}})()
    doc_req = type("Req", (), {"redirected_from": None})()
    doc_resp = type("Resp", (), {
        "request": doc_req,
        "status": 200,
        "url": url,
        "headers": {"content-type": "text/html"},
        "body": lambda self: b"<html><body><h1>Home</h1></body></html>",
    })()

    class FakeTab:
        def __init__(self, finish_final_200: bool):
            self.url = url
            self._finish_final_200 = finish_final_200
            self._handlers: dict[str, list] = {}

        def on(self, event, fn):
            self._handlers.setdefault(event, []).append(fn)

        def goto(self, _url, **_kwargs):
            for fn in self._handlers.get("response", []):
                fn(resp_302)
            for fn in self._handlers.get("requestfinished", []):
                fn(req_302)  # 302 finished, NOT the 200!
            for fn in self._handlers.get("response", []):
                fn(resp_200)
            if self._finish_final_200:
                for fn in self._handlers.get("requestfinished", []):
                    fn(req_200)
            return doc_resp

        def wait_for_timeout(self, _ms):
            pass

        def evaluate(self, js):
            if "occurrences" in str(js):
                return {"title": "Home", "fullText": "Home", "streamText": "Home", "occurrences": []}
            return [["Home", "Home", "Home"], [], True, False, False, "Home", False]

    class FakeContext:
        def __init__(self, finish_final_200: bool):
            self._finish_final_200 = finish_final_200

        def route(self, *_args, **_kwargs):
            pass

        def route_web_socket(self, *_args, **_kwargs):
            pass

        def new_page(self):
            return FakeTab(self._finish_final_200)

        def close(self):
            pass

    class FakeBrowser:
        def __init__(self, finish_final_200: bool):
            self._finish_final_200 = finish_final_200

        def new_context(self, **_kwargs):
            return FakeContext(self._finish_final_200)

    web = Web(url, read_only=True, deadline=time.monotonic() + 12)
    # 302 finished + 200 NOT finished -> MUST fail closed (None)!
    assert _styled_lookup_visit(
        FakeBrowser(finish_final_200=False), web, url,
        allow_local=True, urls=frozenset({url}), seen=set(), expected=None, collect_links=False,
    ) is None
    # 302 finished + 200 finished -> succeeds!
    ok = _styled_lookup_visit(
        FakeBrowser(finish_final_200=True), web, url,
        allow_local=True, urls=frozenset({url}), seen=set(), expected=None, collect_links=False,
    )
    assert ok is not None and ok[0].text == "Home"


def test_backup_ref_ambiguous_implicit_key_expiry_and_generation_isolation(tmp_path, monkeypatch):
    """Covers Astra P1-5 & P2: backup_ref recovery, ambiguous implicit key, TTL expiry, and generation CAS."""
    # 1. Unit tests for LayoutStore generation identity, expiry, and ambiguous implicit key.
    db_path = str(tmp_path / "gen.sqlite")
    store = LayoutStore(db_path, "tenant_a")
    try:
        start = "http://127.0.0.1:9000/"
        m1 = "a" * 128
        m2 = "b" * 128
        assert store.remember_lookup_method(start, "Product", "Price", (m1,), ("Product", "Price", "Status"))
        gen1 = store.lookup_method(start, "Price", "Product")
        assert gen1 is not None and gen1.generation == 1

        # Retire generation 1 via 3 consecutive failures.
        assert store.record_lookup_method_check(start, gen1, False) == "applied"
        assert store.record_lookup_method_check(start, gen1, False) == "applied"
        assert store.record_lookup_method_check(start, gen1, False) == "retired"
        assert store.lookup_method(start, "Price", "Product") is None

        # Re-learn exact same route/schema -> generation increments to 2.
        assert store.remember_lookup_method(start, "Product", "Price", (m1,), ("Product", "Price", "Status"))
        gen2 = store.lookup_method(start, "Price", "Product")
        assert gen2 is not None and gen2.generation == 2

        # Late check from retired generation 1 MUST be rejected as "stale" and never touch generation 2!
        assert store.record_lookup_method_check(start, gen1, False) == "stale"
        assert store.record_lookup_method_check(start, gen1, True) == "stale"
        still_gen2 = store.lookup_method(start, "Price", "Product")
        assert still_gen2 is not None and still_gen2.failures == 0 and still_gen2.successes == 0

        # Second active method for same (start, field="Price") with different key -> implicit key=None MUST fail closed!
        assert store.remember_lookup_method(start, "Plan", "Price", (m2,), ("Plan", "Price"))
        assert store.lookup_method(start, "Price", None) is None
        assert store.lookup_method(start, "Price", "Product") is not None
        assert store.lookup_method(start, "Price", "Plan") is not None

        # Expiry hides method and causes stale check.
        now = time.time()
        monkeypatch.setattr("atlas.compass.layout_store._now", lambda: now + LAYOUT_TTL_SECONDS + 10)
        assert store.lookup_method(start, "Price", "Product") is None
        assert store.record_lookup_method_check(start, gen2, True) == "stale"
    finally:
        store.close()

    # Restore clock before live backup_ref test.
    monkeypatch.undo()

    # 2. Live 2-link backup_ref cold recovery test over MCP.
    def render(path: str):
        if path == "/styles.css":
            return _STYLES_CSS, "text/css"
        if path == "/":
            return (
                "<html><body><h1>Home</h1><a href='/dead'>Dead End</a> <a href='/catalog'>Catalog</a></body></html>",
                "text/html",
            )
        if path == "/dead":
            return "<html><body><h1>Dead</h1><p>Nothing here.</p></body></html>", "text/html"
        if path == "/catalog":
            return _catalog_html([("Alpha", "$33", "Active"), ("Beta", "$66", "Active")]), "text/html"
        return None

    token = secrets.token_urlsafe(32)
    owner = tenant_id(token)
    with controlled_site(render) as (base, _):
        home = base + "/"
        tools = VerifiedTools(
            LayoutStore(str(tmp_path / "bak.sqlite"), owner),
            PrivateTraces(owner, local=MemoryStore(tmp_path / "bak_r.sqlite")),
            urls=frozenset({home, base + "/dead", base + "/catalog"}),
            allow_local=True, learn_journeys=True, native_lookup_opt_in=True,
        )

        async def pick_dead_with_backup(options, _rename):
            by_lbl = {o["label"]: o["ref"] for o in options}
            return (by_lbl["Dead End"], by_lbl["Catalog"])

        async def scenario():
            async with httpx2.AsyncClient(headers={"Authorization": f"Bearer {token}"}) as hc:
                async with Client(streamable_http_client(mcp_url, http_client=hc), cache=None) as client:
                    compass = Compass(client, choose=pick_dead_with_backup, native_lookup_opt_in=True)
                    r1 = await compass.run("What is the Price for Product = Alpha?", home)
                    assert r1["status"] == "answer" and r1["answer"] == "$33" and r1["reused_method"] is False
                    # Saved method must point straight to /catalog on warm sibling B (0 chooser calls).
                    compass_warm = Compass(client, choose=None, native_lookup_opt_in=True)
                    r2 = await compass_warm.run("What is the Price for Product = Beta?", home)
                    assert r2["status"] == "answer" and r2["answer"] == "$66" and r2["reused_method"] is True

        with serving(build_verified_app({owner: tools})) as mcp_url:
            asyncio.run(scenario())


def test_duplicate_visible_links_same_destination_vs_conflicting_destination(tmp_path):
    """Generic duplicate visible links to the SAME URL succeed (with reworded/mutated warm reuse);
    conflicting destinations or mismatched aria-label spoofs MUST still fail closed."""
    state = {
        "rows": [("Math", "plus, minus"), ("Date", "date, date_to_xmlschema")],
        "conflict": False,
        "aria_spoof": False,
    }

    def render(path: str):
        if path == "/nav.css":
            return ".css-hidden { display: none; } header a, footer a { display: inline-block; padding: 4px 8px; }", "text/css"
        if path == "/styles.css":
            return _STYLES_CSS, "text/css"
        if path == "/":
            second_href = "/other-filters" if state["conflict"] else "/filters"
            second_link = (
                f"<a href='{second_href}' aria-label='Filters'>Different Visible Text</a>"
                if state["aria_spoof"]
                else f"<a href='{second_href}'>Filters</a>"
            )
            return (
                "<!doctype html><html><head><meta charset='utf-8'><link rel='stylesheet' href='/nav.css'></head>"
                "<body><header><nav><a href='/about'>About</a> "
                "<a href='/trap' class='css-hidden'>Filters</a> "
                "<a href='/filters'>Filters</a></nav></header>"
                f"<main><h1>Docs Home</h1></main><footer>{second_link}</footer></body></html>",
                "text/html",
            )
        if path == "/about":
            return "<html><body><h1>About</h1><p>Overview.</p></body></html>", "text/html"
        if path in ("/other-filters", "/trap"):
            return _catalog_html([("Math", "WRONG")], headers=("Categories", "Filters")), "text/html"
        if path == "/filters":
            return _catalog_html(state["rows"], headers=("Categories", "Filters")), "text/html"
        return None

    token = secrets.token_urlsafe(32)
    owner = tenant_id(token)
    with controlled_site(render) as (base, _):
        home = base + "/"
        urls = frozenset(base + p for p in ("/", "/about", "/trap", "/filters", "/other-filters"))
        db_path = tmp_path / "dup_links.sqlite"
        receipts_path = tmp_path / "dup_receipts.sqlite"
        tools = VerifiedTools(
            LayoutStore(str(db_path), owner),
            PrivateTraces(owner, local=MemoryStore(receipts_path)),
            urls=urls, allow_local=True, learn_journeys=True, native_lookup_opt_in=True,
        )
        choose_calls = 0

        async def chooser(options, _rename):
            nonlocal choose_calls
            choose_calls += 1
            for opt in options:
                if opt["label"] == "Filters":
                    return opt["ref"]
            return None

        async def scenario():
            async with httpx2.AsyncClient(headers={"Authorization": f"Bearer {token}"}) as hc:
                async with Client(streamable_http_client(mcp_url, http_client=hc), cache=None) as client:
                    compass = Compass(client, choose=chooser, native_lookup_opt_in=True)

                    # 1. Cold A succeeds through duplicate visible same-target "Filters" links.
                    r1 = await compass.run('What is the Filters for Categories = "Math"?', home)
                    assert r1["status"] == "answer" and r1["answer"] == "plus, minus"
                    assert r1["reused_method"] is False and r1["reused_answer"] is False
                    assert choose_calls == 1

                    # 2. Warm reworded sibling B reuses method with ZERO chooser calls!
                    r2 = await compass.run('Return the Filters where Categories is "Date".', home)
                    assert r2["status"] == "answer" and r2["answer"] == "date, date_to_xmlschema"
                    assert r2["reused_method"] is True and r2["reused_answer"] is False
                    assert choose_calls == 1

                    # 3. Live mutation + implicit-key reworded repeat re-reads updated content with 0 chooser calls!
                    state["rows"] = [("Math", "plus, minus"), ("Date", "date, date_iso8601")]
                    r3 = await compass.run('Find the Filters for "Date".', home)
                    assert r3["status"] == "answer" and r3["answer"] == "date, date_iso8601"
                    assert r3["reused_method"] is True and r3["reused_answer"] is False
                    assert choose_calls == 1

                    # 4. Negative control: conflicting visible destinations for "Filters" MUST fail closed!
                    state["conflict"] = True
                    fallback_hit = False

                    async def fallback(_t, _u):
                        nonlocal fallback_hit
                        fallback_hit = True
                        return {"status": "fallback"}

                    compass_fb = Compass(client, choose=chooser, browse=fallback, native_lookup_opt_in=True)
                    r_conflict = await compass_fb.run('What is the Filters for Categories = "Math"?', home)
                    assert fallback_hit is True and r_conflict == {"status": "fallback"}

                    # 5. Negative control: mismatched aria-label spoof on same-URL link MUST fail closed!
                    state["conflict"] = False
                    state["aria_spoof"] = True
                    fallback_hit = False
                    r_spoof = await compass_fb.run('What is the Filters for Categories = "Math"?', home)
                    assert fallback_hit is True and r_spoof == {"status": "fallback"}

        with serving(build_verified_app({owner: tools})) as mcp_url:
            asyncio.run(scenario())

        # Verify ZERO entity values, answers, or raw destination URLs persisted in SQLite.
        dumped = _dump_sqlite(db_path) + "\n" + _dump_sqlite(receipts_path)
        for forbidden in ("Math", "Date", "plus, minus", "date_to_xmlschema", "date_iso8601", "/filters"):
            assert forbidden not in dumped, f"Unexpected persistence of {forbidden!r}"


def test_2hop_rate_limits_sticky_header_and_stretched_link_e2e_workflow(tmp_path):
    """Complete read-only workflow through Compass.run/MCP combining 2-hop duplicate-link nav,
    fixed sticky header, transparent same-row stretched link, rate units, rewording, and live mutation."""
    state = {
        "rows": [
            ("Starter", "100 req/min", "Email"),
            ("Growth", "2,500 req/min", "Chat"),
            ("Enterprise", "10,000 req/min", "24/7"),
        ],
    }

    def render(path: str):
        if path == "/site.css":
            return (
                "body { margin: 0; padding-top: 84px; font-family: sans-serif; color: #111; background: #fff; }\n"
                "header.sticky { position: fixed; top: 0; left: 0; right: 0; height: 72px; background: #1a1a1a; color: #fff; z-index: 100; padding: 16px; }\n"
                "header.sticky a, nav a, footer a { color: #0a58ca; display: inline-block; padding: 4px 8px; }\n"
                ".spacer { height: 700px; }\n"
                "table { border-collapse: collapse; width: 680px; margin: 24px; }\n"
                "th, td { border: 1px solid #444; padding: 10px 14px; text-align: left; }\n"
                "th { background: #f2f2f2; color: #111; }\n"
                "tr td:first-child { position: relative; }\n"
                "tr td:first-child a::before { content: ''; position: absolute; left: 0; top: 0; bottom: 0; width: 100vw; display: block; }\n"
            ), "text/css"
        if path == "/":
            return (
                "<!doctype html><html><head><meta charset='utf-8'><link rel='stylesheet' href='/site.css'></head>"
                "<body><header class='sticky'><a href='/docs'>Documentation</a> <a href='/blog'>Blog</a></header>"
                "<main><h1>Cloud Portal</h1></main>"
                "<footer><a href='/docs'>Documentation</a></footer></body></html>",
                "text/html",
            )
        if path == "/blog":
            return "<html><body><h1>Blog</h1><p>News.</p></body></html>", "text/html"
        if path == "/docs":
            return (
                "<!doctype html><html><head><meta charset='utf-8'><link rel='stylesheet' href='/site.css'></head>"
                "<body><header class='sticky'><a href='/docs/limits'>Rate Limits</a></header>"
                "<nav><a href='/docs/auth'>Authentication</a> <a href='/docs/limits'>Rate Limits</a></nav></body></html>",
                "text/html",
            )
        if path == "/docs/auth":
            return "<html><body><h1>Auth</h1><p>Tokens.</p></body></html>", "text/html"
        if path == "/docs/limits":
            tr_html = "".join(
                f"<tr><td><a href='/docs/auth'>{plan}</a></td><td>{limit}</td><td>{sup}</td></tr>"
                for plan, limit, sup in state["rows"]
            )
            return (
                "<!doctype html><html><head><meta charset='utf-8'><link rel='stylesheet' href='/site.css'></head>"
                "<body><header class='sticky'>Sticky Top Navbar</header>"
                "<div class='spacer'>Intro docs section</div>"
                "<h1>API Rate Limits</h1>"
                "<table><thead><tr><th>Plan</th><th>Rate Limit</th><th>Support</th></tr></thead>"
                f"<tbody>{tr_html}</tbody></table>"
                "<div class='spacer'>Footer section</div></body></html>",
                "text/html",
            )
        return None

    token = secrets.token_urlsafe(32)
    owner = tenant_id(token)
    with controlled_site(render) as (base, _):
        home = base + "/"
        urls = frozenset(base + p for p in ("/", "/blog", "/docs", "/docs/auth", "/docs/limits"))
        db_path = tmp_path / "rate2hop.sqlite"
        receipts_path = tmp_path / "rate2hop_r.sqlite"
        tools = VerifiedTools(
            LayoutStore(str(db_path), owner),
            PrivateTraces(owner, local=MemoryStore(receipts_path)),
            urls=urls, allow_local=True, learn_journeys=True, native_lookup_opt_in=True,
        )
        choices: list[str] = []

        async def chooser(options, _rename):
            by_lbl = {o["label"]: o["ref"] for o in options}
            for want in ("Documentation", "Rate Limits"):
                if want in by_lbl:
                    choices.append(want)
                    return by_lbl[want]
            return None

        async def scenario():
            async with httpx2.AsyncClient(headers={"Authorization": f"Bearer {token}"}) as hc:
                async with Client(streamable_http_client(mcp_url, http_client=hc), cache=None) as client:
                    compass = Compass(client, choose=chooser, native_lookup_opt_in=True)

                    # 1. Cold A: 2-hop nav + sticky header + stretched-link row + rate unit.
                    r1 = await compass.run('What is the "Rate Limit" for Plan = "Starter"?', home)
                    assert r1["status"] == "answer" and r1["answer"] == "100 req/min"
                    assert r1["reused_method"] is False and r1["reused_answer"] is False
                    assert r1["evidence"]["ax_verified"] is True
                    assert r1["evidence"]["visibility_verified"] is True
                    assert r1["evidence"]["stability_verified"] is True
                    assert choices == ["Documentation", "Rate Limits"]

                    # 2. Warm reworded sibling B: ZERO chooser calls!
                    r2 = await compass.run('Return the "Rate Limit" where Plan is "Enterprise".', home)
                    assert r2["status"] == "answer" and r2["answer"] == "10,000 req/min"
                    assert r2["reused_method"] is True and r2["reused_answer"] is False
                    assert choices == ["Documentation", "Rate Limits"]

                    # 3. Live mutation + implicit-key repeat: re-reads changed live value with 0 chooser calls!
                    state["rows"][2] = ("Enterprise", "25,000 req/min", "24/7")
                    r3 = await compass.run('Find the "Rate Limit" for "Enterprise".', home)
                    assert r3["status"] == "answer" and r3["answer"] == "25,000 req/min"
                    assert r3["reused_method"] is True and r3["reused_answer"] is False
                    assert choices == ["Documentation", "Rate Limits"]

        with serving(build_verified_app({owner: tools})) as mcp_url:
            asyncio.run(scenario())

        dumped = _dump_sqlite(db_path) + "\n" + _dump_sqlite(receipts_path)
        for forbidden in ("Starter", "Enterprise", "100 req/min", "10,000 req/min", "25,000 req/min", "/docs/limits"):
            assert forbidden not in dumped, f"Unexpected persistence of {forbidden!r}"

        # Regression: case-sensitive unit headers (MW vs mW) MUST NOT collide in LayoutStore!
        unit_store = LayoutStore(str(tmp_path / "units_case.sqlite"), "tenant_u")
        try:
            m_a = "c" * 128
            m_b = "d" * 128
            assert unit_store.remember_lookup_method(home, "Device", "Power (MW)", (m_a,), ("Device", "Power (MW)"))
            assert unit_store.remember_lookup_method(home, "Device", "Power (mW)", (m_b,), ("Device", "Power (mW)"))
            mw_big = unit_store.lookup_method(home, "Power (MW)", "Device")
            mw_small = unit_store.lookup_method(home, "Power (mW)", "Device")
            assert mw_big is not None and mw_small is not None
            assert mw_big.method_key != mw_small.method_key
            assert mw_big.route_marks == (m_a,) and mw_small.route_marks == (m_b,)
        finally:
            unit_store.close()


def test_compass_first_public_entry_point_e2e_persistence_ambiguity_and_disabled(tmp_path):
    """Astra's falsifiable offline acceptance test via the public `CompassFirst` entry point.

    Imports `CompassFirst` directly from `atlas.compass` (never constructing VerifiedTools or MCP
    transport manually), proves cross-session method reuse, live mutation freshness, ambiguity
    abstention, adversarial fallback non-spoofing, default-off isolation, and zero persistence.
    """
    from atlas.compass import CompassFirst, CompassFirstResult

    # Production URL policy rejects loopback unless allow_local_fixtures=True is explicit.
    with pytest.raises(ValueError, match="allow_local_fixtures"):
        CompassFirst(approved_urls=["http://127.0.0.1:9999/"], native_lookup_opt_in=True)

    state = {
        "rows": [
            ("Alpha Sensor", "$120", "Active"),
            ("Beta Relay", "$245", "Active"),
            ("Gamma Valve", "$390", "Active"),
        ],
    }

    def render(path: str):
        if path == "/nav.css":
            return ".css-hidden { display: none; } nav a { display: inline-block; padding: 6px 10px; }", "text/css"
        if path == "/styles.css":
            return _STYLES_CSS, "text/css"
        if path == "/":
            return (
                "<!doctype html><html><head><meta charset='utf-8'><link rel='stylesheet' href='/nav.css'></head>"
                "<body><h1>Acme Home</h1><nav>"
                "<a href='/about'>About</a> <a href='/news'>News</a> "
                "<a href='/trap' class='css-hidden'>Product Catalog</a> "
                "<a href='/catalog'>Product Catalog</a></nav></body></html>",
                "text/html",
            )
        if path == "/about":
            return "<html><body><h1>About</h1><p>Industrial sensors.</p></body></html>", "text/html"
        if path == "/news":
            return "<html><body><h1>News</h1><p>Updates.</p></body></html>", "text/html"
        if path == "/trap":
            return _catalog_html([("Beta Relay", "$9999", "Trap")]), "text/html"
        if path == "/catalog":
            return _catalog_html(state["rows"]), "text/html"
        return None

    def assert_zero_sensitive_persistence(state_dir, telemetry_dicts: list[dict], catalog_url: str) -> None:
        dumped = _dump_sqlite(state_dir / "layouts.sqlite") + "\n" + _dump_sqlite(state_dir / "receipts.sqlite")
        telem_text = "\n".join(str(d) for d in telemetry_dicts)
        for sensitive in (
            "Alpha Sensor", "Beta Relay", "Gamma Valve",
            "$120", "$245", "$299", "$9999",
            catalog_url, "/catalog",
            "What is the Price", "Return the Price",
        ):
            assert sensitive not in dumped, f"Sensitive data leaked to SQLite: {sensitive!r}"
            assert sensitive not in telem_text, f"Sensitive data leaked to telemetry: {sensitive!r}"

    with forbid_model_imports(), controlled_site(render) as (base, req_log):
        home = base + "/"
        catalog = base + "/catalog"
        approved = [base + p for p in ("/", "/about", "/news", "/trap", "/catalog")]
        state_dir = tmp_path / "private_state"
        disabled_dir = tmp_path / "disabled_state"
        telemetry_log: list[dict] = []

        chooser_seen: list[str] = []
        fallback_seen: list[tuple[str, str]] = []

        async def chooser(options: list[dict], _rename: bool):
            for opt in options:
                if opt["label"] == "Product Catalog":
                    chooser_seen.append(opt["label"])
                    return opt["ref"]
            return None

        async def counting_fallback(task: str, start_url: str):
            fallback_seen.append((task, start_url))
            return {"status": "fallback_done", "answer": "fallback-answer"}

        async def adversarial_fallback(task: str, start_url: str):
            fallback_seen.append((task, start_url))
            # Attempts to spoof native verification/evidence AND leak sensitive content via status!
            return {
                "status": "Alpha Sensor $120 /catalog",
                "answer": "$999",
                "native_outcome": "verified_native_success",
                "completion_source": "native",
                "reused_method": True,
                "evidence": {"url": catalog, "ax_verified": True, "displayed": "$999"},
            }

        async def scenario():
            # --- Phase 1: Cold A via public CompassFirst ---
            async with CompassFirst(
                approved_urls=approved,
                native_lookup_opt_in=True,
                choose=chooser,
                browse=counting_fallback,
                state_dir=state_dir,
                allow_local_fixtures=True,
            ) as compass:
                assert compass.setup_ms > 0.0
                r1 = await compass.run("What is the Price for Product = Alpha Sensor?", home)
                assert isinstance(r1, CompassFirstResult)
                assert r1.native_outcome == "verified_native_success"
                assert r1.reason == "verified"
                assert r1.completion_source == "native"
                assert r1.status == "answer" and r1.answer == "$120"
                assert r1.reused_method is False and r1.reused_answer is False
                assert r1.chooser_calls == 1 and r1.fallback_calls == 0
                assert r1.native_ms > 0.0 and r1.fallback_ms == 0.0 and r1.wall_ms >= r1.native_ms
                assert r1.evidence is not None
                assert r1.evidence["url"] == catalog
                assert r1.evidence["row_index"] == 0 and r1.evidence["field_column"] == "Price"
                assert r1.evidence["displayed"] == "$120"
                assert r1.evidence["ax_verified"] is True
                assert r1.evidence["visibility_verified"] is True
                assert r1.evidence["stability_verified"] is True
                telemetry_log.append(r1.to_telemetry_dict())

            assert_zero_sensitive_persistence(state_dir, telemetry_log, catalog)

            # --- Phase 2: Close & REOPEN CompassFirst with same state_dir; Reworded B ---
            # Proves real persisted method reuse across independent sessions (0 chooser, 0 fallback)!
            async with CompassFirst(
                approved_urls=approved,
                native_lookup_opt_in=True,
                choose=chooser,
                browse=counting_fallback,
                state_dir=state_dir,
                allow_local_fixtures=True,
            ) as compass2:
                r2 = await compass2.run("Return the Price where Product is Beta Relay.", home)
                assert r2.native_outcome == "verified_native_success"
                assert r2.reason == "verified" and r2.completion_source == "native"
                assert r2.status == "answer" and r2.answer == "$245"
                assert r2.reused_method is True and r2.reused_answer is False
                assert r2.chooser_calls == 0 and r2.fallback_calls == 0
                assert r2.evidence is not None and r2.evidence["row_index"] == 1
                assert r2.evidence["displayed"] == "$245" and r2.evidence["url"] == catalog
                telemetry_log.append(r2.to_telemetry_dict())
                assert_zero_sensitive_persistence(state_dir, telemetry_log, catalog)

                # --- Phase 3: Mutated B -> fresh read, newer captured_at, 0 chooser, 0 fallback ---
                req_before_mut = len(req_log)
                state["rows"][1] = ("Beta Relay", "$299", "Active")
                r3 = await compass2.run("Return the Price where Product is Beta Relay.", home)
                assert r3.native_outcome == "verified_native_success"
                assert r3.completion_source == "native" and r3.answer == "$299"
                assert r3.reused_method is True and r3.reused_answer is False
                assert r3.chooser_calls == 0 and r3.fallback_calls == 0
                assert r3.evidence is not None
                assert r3.evidence["captured_at"] > r2.evidence["captured_at"]
                assert r3.evidence["displayed"] == "$299"
                fresh_paths = req_log[req_before_mut:]
                assert "/" in fresh_paths and "/catalog" in fresh_paths
                telemetry_log.append(r3.to_telemetry_dict())
                assert_zero_sensitive_persistence(state_dir, telemetry_log, catalog)

                # --- Phase 4a: Ambiguity with counting fallback ---
                state["rows"].append(("Beta Relay", "$310", "Duplicate"))
                fallback_seen.clear()
                ambig_task = "Return the Price where Product is Beta Relay."
                r_ambig = await compass2.run(ambig_task, home)
                assert r_ambig.native_outcome == "native_attempted_abstained"
                assert r_ambig.reason == "uncertain"
                assert r_ambig.completion_source == "browser_use"
                assert r_ambig.fallback_calls == 1 and r_ambig.evidence is None
                assert r_ambig.reused_method is False
                assert fallback_seen == [(ambig_task, home)]
                telemetry_log.append(r_ambig.to_telemetry_dict())

            # --- Phase 4b: Ambiguity without fallback -> unsure ---
            async with CompassFirst(
                approved_urls=approved,
                native_lookup_opt_in=True,
                choose=chooser,
                browse=None,
                state_dir=state_dir,
                allow_local_fixtures=True,
            ) as compass_no_fb:
                r_ambig_none = await compass_no_fb.run("Return the Price where Product is Beta Relay.", home)
                assert r_ambig_none.native_outcome == "native_attempted_abstained"
                assert r_ambig_none.completion_source == "none"
                assert r_ambig_none.status == "unsure" and r_ambig_none.answer is None
                assert r_ambig_none.evidence is None and r_ambig_none.fallback_calls == 0

            # --- Phase 4c: Adversarial fallback returning answer+evidence dict MUST NOT spoof native ---
            fallback_seen.clear()
            async with CompassFirst(
                approved_urls=approved,
                native_lookup_opt_in=True,
                choose=chooser,
                browse=adversarial_fallback,
                state_dir=state_dir,
                allow_local_fixtures=True,
            ) as compass_adv:
                r_adv = await compass_adv.run("Return the Price where Product is Beta Relay.", home)
                assert r_adv.native_outcome == "native_attempted_abstained"
                assert r_adv.completion_source == "browser_use"
                assert r_adv.status == "fallback"
                assert r_adv.evidence is None and r_adv.reused_method is False
                assert r_adv.fallback_calls == 1 and r_adv.answer == "$999"
                adv_telem = r_adv.to_telemetry_dict()
                assert adv_telem["status"] == "fallback"
                telemetry_log.append(adv_telem)

            # --- Phase 5: Disabled (default-off) -> zero native calls, zero learning, zero fixture hits ---
            req_before_disabled = len(req_log)
            async with CompassFirst(
                approved_urls=approved,
                choose=chooser,
                browse=None,
                state_dir=disabled_dir,
                allow_local_fixtures=True,
            ) as compass_off:
                assert compass_off.native_lookup_opt_in is False
                for task_q, s_url in (
                    ("What is the Price for Product = Alpha Sensor?", home),
                    (f"On {catalog}, what is the Price for Product = Alpha Sensor?", catalog),
                ):
                    r_off = await compass_off.run(task_q, s_url)
                    assert r_off.native_outcome == "not_eligible_or_disabled"
                    assert r_off.reason == "not_enabled"
                    assert r_off.completion_source == "none"
                    assert r_off.status == "unsure"
                    assert r_off.mcp_calls == 0 and r_off.chooser_calls == 0 and r_off.fallback_calls == 0
            assert len(req_log) == req_before_disabled, "Disabled session must make zero fixture requests"
            assert not (disabled_dir / "layouts.sqlite").exists()

            # --- Phase 6: Safety/approval fail-closed even when browse is provided ---
            fallback_seen.clear()
            async with CompassFirst(
                approved_urls=approved,
                native_lookup_opt_in=True,
                choose=chooser,
                browse=counting_fallback,
                state_dir=state_dir,
                allow_local_fixtures=True,
            ) as compass_safe:
                for bad_task, bad_url, exp_reason in (
                    ("Buy Alpha Sensor and checkout", home, "unsafe_request"),
                    ("What is the Price for Product = Alpha Sensor?", base + "/unapproved", "unapproved_url"),
                    (f"On {catalog}, what is the Price for Product = Alpha Sensor?", home, "mismatched_url"),
                    (f"On {catalog}, summarize the page", home, "mismatched_url"),
                    (f"Compare prices at {catalog}.", home, "mismatched_url"),
                    (f"On {home}, compare with https://other.example/secret", home, "mismatched_url"),
                    ("On file:///etc/passwd, show lines", home, "mismatched_url"),
                ):
                    r_bad = await compass_safe.run(bad_task, bad_url)
                    assert r_bad.native_outcome == "not_eligible_or_disabled"
                    assert r_bad.reason == exp_reason
                    assert r_bad.completion_source == "none"
                    assert r_bad.status == "unsure"
                    assert r_bad.fallback_calls == 0 and r_bad.mcp_calls == 0
            assert fallback_seen == []

        asyncio.run(scenario())
        assert chooser_seen == ["Product Catalog"]
        assert_zero_sensitive_persistence(state_dir, telemetry_log, catalog)


def test_compass_first_cli_smoke(tmp_path, capsys):
    """Verify the separate `atlas compass-first` CLI entry point (disabled default + opted-in native)."""
    import argparse
    import json

    from atlas.compass.cli import add_compass_first_parser, run_compass_first

    def render(path: str):
        if path == "/styles.css":
            return _STYLES_CSS, "text/css"
        if path == "/catalog":
            return _catalog_html([("Alpha Sensor", "$120", "Active"), ("Beta Relay", "$245", "Active")]), "text/html"
        return None

    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    add_compass_first_parser(sub)

    with controlled_site(render) as (base, _):
        catalog = base + "/catalog"
        # 1. Default off (without --native-lookup): exit code 2, not_enabled
        args_off = ap.parse_args([
            "compass-first",
            "--start-url", catalog,
            "--approve-url", catalog,
            "--allow-local-fixtures",
            f"On {catalog}, what is the Price for Product = Alpha Sensor?",
        ])
        assert run_compass_first(args_off) == 2
        out_off = json.loads(capsys.readouterr().out)
        assert out_off["native_outcome"] == "not_eligible_or_disabled"
        assert out_off["reason"] == "not_enabled"

        # 2. Explicitly opted-in (--native-lookup): exit code 0, verified native answer
        args_on = ap.parse_args([
            "compass-first",
            "--native-lookup",
            "--start-url", catalog,
            "--approve-url", catalog,
            "--allow-local-fixtures",
            "--state-dir", str(tmp_path / "cli_state"),
            f"On {catalog}, what is the Price for Product = Alpha Sensor?",
        ])
        assert run_compass_first(args_on) == 0
        out_on = json.loads(capsys.readouterr().out)
        assert out_on["native_outcome"] == "verified_native_success"
        assert out_on["completion_source"] == "native"
        assert out_on["answer"] == "$120"


def test_compass_first_telemetry_allowlist_mismatched_urls_and_private_token_hardening(tmp_path, monkeypatch):
    """Focused regressions for Astra v1 blockers: content-free telemetry, URL binding, and private tokens."""
    import os
    import stat

    from atlas.compass import CompassFirst, CompassFirstResult
    from atlas.compass.compass_first import (
        _load_or_create_local_token,
        _windows_current_user_sid,
        _windows_set_private_acl,
    )
    from atlas.compass.journey_client import classify_lookup_request

    # 1. Telemetry strictly allowlists all string fields (no fallback status/entity/URL leakage).
    spoofed = CompassFirstResult(
        native_outcome="verified_native_success_spoof",
        reason="Alpha Sensor $120 /catalog",
        completion_source="evil_source",
        status="Alpha Sensor $120 /catalog",
        answer="$120",
    )
    telem = spoofed.to_telemetry_dict()
    assert telem["native_outcome"] == "not_eligible_or_disabled"
    assert telem["reason"] == "uncertain"
    assert telem["completion_source"] == "none"
    assert telem["status"] == "fallback"
    for secret in ("Alpha Sensor", "$120", "/catalog", "evil_source", "spoof"):
        assert secret not in str(telem)

    # 2. Unsupported tasks explicitly naming another URL fail closed (never reach fallback).
    home = "https://site.example/"
    other = "https://other.example/secret"
    approved = frozenset({home})
    for mismatched in (
        f"On {other}, summarize the page",
        f"From {other}, list the top items",
        f"Check {other} for Alpha Sensor.",
        f"On {home}, compare with {other}",
        "On file:///etc/passwd, read lines",
        "On javascript:alert(1), run",
        "On //other.example/secret, summarize",
    ):
        cls = classify_lookup_request(mismatched, home, native_lookup_opt_in=True, approved_urls=approved)
        assert cls.eligible is False and cls.reason == "mismatched_url", mismatched

    # Control: an unsupported safe task naming ONLY the exact approved start_url may still fall back.
    same_url_cls = classify_lookup_request(
        f"On {home}, summarize the page", home, native_lookup_opt_in=True, approved_urls=approved,
    )
    assert same_url_cls.eligible is False and same_url_cls.reason == "unsupported_task"

    fb_calls: list[tuple[str, str]] = []

    async def fb(task: str, url: str):
        fb_calls.append((task, url))
        return {"status": "Alpha Sensor $120 /catalog", "answer": "ok"}

    async def check_fallback_gate():
        async with CompassFirst(
            approved_urls=[home],
            native_lookup_opt_in=False,
            browse=fb,
        ) as cf:
            r_mismatch = await cf.run(f"On {other}, summarize the page", home)
            assert r_mismatch.reason == "mismatched_url"
            assert r_mismatch.completion_source == "none"
            assert r_mismatch.fallback_calls == 0
            assert fb_calls == []

            r_same = await cf.run(f"On {home}, summarize the page", home)
            assert r_same.reason == "unsupported_task"
            assert r_same.completion_source == "browser_use"
            assert r_same.fallback_calls == 1
            assert r_same.status == "fallback"
            assert r_same.to_telemetry_dict()["status"] == "fallback"
            assert "Alpha Sensor" not in str(r_same.to_telemetry_dict())

    asyncio.run(check_fallback_gate())

    # 3. Private token creation, reuse, permission validation, symlink refusal, and fail-closed cleanup.
    priv_dir = tmp_path / "tok_ok"
    tok1 = _load_or_create_local_token(priv_dir)
    tok2 = _load_or_create_local_token(priv_dir)
    assert tok1 == tok2 and len(tok1) >= 32
    tok_path = priv_dir / ".tenant_token"
    if os.name != "nt":
        assert (stat.S_IMODE(os.lstat(tok_path).st_mode) & 0o077) == 0

    # Pre-existing token with default/inherited (non-private) permissions MUST be rejected.
    insecure_dir = tmp_path / "tok_insecure"
    insecure_dir.mkdir()
    insecure_file = insecure_dir / ".tenant_token"
    insecure_file.write_text("A" * 48 + "\n", encoding="utf-8")
    if os.name != "nt":
        os.chmod(insecure_file, 0o644)
    with pytest.raises(PermissionError):
        _load_or_create_local_token(insecure_dir)

    # Corrupt token (even with valid private permissions) MUST fail closed, never silently overwrite.
    corrupt_dir = tmp_path / "tok_corrupt"
    corrupt_dir.mkdir()
    corrupt_file = corrupt_dir / ".tenant_token"
    corrupt_file.write_text("too-short\n", encoding="utf-8")
    if os.name == "nt":
        _windows_set_private_acl(corrupt_file, _windows_current_user_sid())
    else:
        os.chmod(corrupt_file, 0o600)
    with pytest.raises(ValueError, match="Corrupt or invalid"):
        _load_or_create_local_token(corrupt_dir)
    assert corrupt_file.read_text(encoding="utf-8").strip() == "too-short"

    # Symlink / non-regular token file MUST be rejected.
    sym_dir = tmp_path / "tok_sym"
    sym_dir.mkdir()
    sym_file = sym_dir / ".tenant_token"
    sym_file.write_text("B" * 48 + "\n", encoding="utf-8")
    real_lstat = os.lstat

    def fake_symlink_lstat(p):
        st = real_lstat(p)
        if str(p) == str(sym_file):
            return os.stat_result((stat.S_IFLNK | 0o777, *st[1:]))
        return st

    monkeypatch.setattr(os, "lstat", fake_symlink_lstat)
    with pytest.raises(PermissionError, match="symlink"):
        _load_or_create_local_token(sym_dir)
    monkeypatch.undo()

    # Reparse-point / symlinked state_dir MUST be rejected before touching files inside it.
    rp_dir = tmp_path / "tok_reparse_dir"
    rp_dir.mkdir()

    class _FakeReparseStat:
        st_mode = stat.S_IFDIR | 0o700
        st_file_attributes = 0x0400

    def fake_reparse_dir_lstat(p):
        if str(p) == str(rp_dir):
            return _FakeReparseStat()
        return real_lstat(p)

    monkeypatch.setattr(os, "lstat", fake_reparse_dir_lstat)
    with pytest.raises(PermissionError, match="reparse point"):
        _load_or_create_local_token(rp_dir)
    monkeypatch.undo()

    # If applying private permissions fails during creation, no token file is left behind.
    fail_dir = tmp_path / "tok_fail_acl"
    if os.name == "nt":
        monkeypatch.setattr(
            "atlas.compass.compass_first._windows_set_private_acl",
            lambda _p, _s: (_ for _ in ()).throw(PermissionError("acl denied")),
        )
    else:
        monkeypatch.setattr(os, "fchmod", lambda _fd, _m: (_ for _ in ()).throw(PermissionError("chmod denied")))
    with pytest.raises(PermissionError):
        _load_or_create_local_token(fail_dir)
    assert not (fail_dir / ".tenant_token").exists()


def test_compass_first_slice1_autonomous_discovery_gate_a_and_public_only_safety(tmp_path, monkeypatch):
    """Astra Gate A falsifiable offline acceptance test for Slice 1 autonomous discovery.

    Proves:
      - Cold A -> Close/Reopen -> Reworded B -> Mutated B over 2-hop randomized slugs
        with an attractive dead end, repeated same-target links, and hidden CSS traps,
        using ONLY `start_url + task` (no `approved_urls`, `choose=None`, zero model calls).
      - Competing branch (even with identical answer) fails closed on BOTH warm replay and cold.
      - Unresolved plausible competitor (broken stylesheet) prevents claiming uniqueness.
      - Policy refusals fail closed with zero fallback calls.
      - Connection-bound `fetch_public_only` blocks private/loopback DNS and non-HTTPS hops.
      - Zero sensitive persistence (no slugs, entities, answers, or prompts in SQLite/telemetry).
    """
    import socket

    from atlas.compass import CompassFirst
    from atlas.compass.journeys import LookupScope
    from atlas.compass.pagedoc import PageError
    from atlas.compass.pageweb import fetch_public_only

    # --- Safety prerequisite: connection-bound public-only enforcement (offline) ---
    with pytest.raises(PageError, match="Non-HTTPS"):
        fetch_public_only("http://example.com/")
    with pytest.raises(PageError, match="Credentials"):
        fetch_public_only("https://user:pass@example.com/")
    # Simulate DNS rebinding / private IP resolution to 127.0.0.1 and link-local 169.254.169.254.
    monkeypatch.setattr(
        socket, "getaddrinfo",
        lambda host, port, *a, **kw: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("169.254.169.254", port))],
    )
    with pytest.raises(PageError, match="not a public address"):
        fetch_public_only("https://rebind.example/")
    monkeypatch.undo()

    # Subtree scope boundary: segment-aware, rejects sibling prefix, cross-origin, action paths, queries.
    scope = LookupScope(start_url="https://docs.example.com/v2/", exact_urls=None, allow_local=False)
    assert scope.allows("https://docs.example.com/v2/")
    assert scope.allows("https://docs.example.com/v2/guide/tables")
    assert not scope.allows("https://docs.example.com/v20/evil")
    assert not scope.allows("https://docs.example.com/v2/admin/panel")
    assert not scope.allows("https://docs.example.com/v2/checkout")
    assert not scope.allows("https://docs.example.com/v2/guide?x=1")
    assert not scope.allows("https://other.example.com/v2/guide")

    # Randomized opaque slugs so ranking cannot rely on URL path cheating!
    hub_slug = "/h7k2m9"
    dead_slug = "/d4p8q1"
    leaf_slug = "/x9z3w5"
    comp_slug = "/c6v1n8"
    broken_slug = "/b2j5r7"
    trap_slug = "/t1m4y6"

    state = {
        "rows": [
            ("Alpha Sensor", "$120", "Active"),
            ("Beta Relay", "$245", "Active"),
            ("Gamma Valve", "$390", "Active"),
        ],
        "add_competing_branch": False,
        "add_broken_competitor": False,
    }

    def render(path: str):
        if path == "/nav.css":
            return ".css-hidden { display: none; } nav a { display: inline-block; padding: 6px 10px; }", "text/css"
        if path == "/styles.css":
            return _STYLES_CSS, "text/css"
        if path == "/broken.css":
            return None  # 404 triggers stylesheet_load_failed!
        if path == "/":
            extra = ""
            if state["add_competing_branch"]:
                extra += f" <a href='{comp_slug}'>Product Catalog Mirror</a>"
            if state["add_broken_competitor"]:
                extra += f" <a href='{broken_slug}'>Product Price Index</a>"
            return (
                "<!doctype html><html><head><meta charset='utf-8'><link rel='stylesheet' href='/nav.css'></head>"
                "<body><h1>Acme Portal</h1>"
                "<header><a href='/about'>About</a> <a href='/blog'>Blog</a> "
                f"<a href='{hub_slug}'>Documentation</a></header>"
                "<nav>"
                f"<a href='{dead_slug}'>Pricing Overview</a> "
                f"<a href='{trap_slug}' class='css-hidden'>Product Catalog</a> "
                f"<a href='{hub_slug}'>Documentation</a>"
                f"{extra} "
                "<a href='/checkout'>Checkout</a> "
                "<a href='https://evil.example/catalog'>External Catalog</a>"
                "</nav></body></html>",
                "text/html",
            )
        if path == "/about":
            return "<html><body><h1>About</h1><p>Industrial hardware.</p></body></html>", "text/html"
        if path == "/blog":
            return "<html><body><h1>Blog</h1><p>Release notes.</p></body></html>", "text/html"
        if path == dead_slug:
            # Attractive dead end with no matching table!
            return (
                "<!doctype html><html><head><meta charset='utf-8'><link rel='stylesheet' href='/nav.css'></head>"
                "<body><h1>Pricing Overview</h1><p>Contact sales for volume discounts.</p></body></html>",
                "text/html",
            )
        if path == hub_slug:
            return (
                "<!doctype html><html><head><meta charset='utf-8'><link rel='stylesheet' href='/nav.css'></head>"
                "<body><h1>Documentation</h1><nav>"
                "<a href='/news'>News</a> "
                f"<a href='{leaf_slug}'>Product Catalog</a>"
                "</nav></body></html>",
                "text/html",
            )
        if path == "/news":
            return "<html><body><h1>News</h1><p>Updates.</p></body></html>", "text/html"
        if path == trap_slug:
            return _catalog_html([("Alpha Sensor", "$9999", "Trap")]), "text/html"
        if path == leaf_slug:
            return _catalog_html(state["rows"]), "text/html"
        if path == comp_slug:
            # Competing destination with the EXACT SAME answer — must STILL abstain!
            return _catalog_html(state["rows"]), "text/html"
        if path == broken_slug:
            return (
                "<!doctype html><html><head><meta charset='utf-8'><link rel='stylesheet' href='/broken.css'></head>"
                "<body><h1>Broken Price Index</h1></body></html>",
                "text/html",
            )
        return None

    with forbid_model_imports(), controlled_site(render) as (base, req_log):
        home = base + "/"
        state_dir = tmp_path / "slice1_state"
        cold_comp_dir = tmp_path / "slice1_cold_comp"
        cold_broken_dir = tmp_path / "slice1_cold_broken"
        telemetry_log: list[dict] = []
        fallback_seen: list[tuple[str, str]] = []

        async def counting_fallback(task: str, start_url: str):
            fallback_seen.append((task, start_url))
            return {"status": "fallback", "answer": "fallback-answer"}

        async def scenario():
            # 1. Cold A: ONLY start_url + task! No approved_urls, choose=None, 2 hops + dead end!
            async with CompassFirst(
                native_lookup_opt_in=True,
                choose=None,
                browse=counting_fallback,
                state_dir=state_dir,
                explore_budget_s=8.0,
                allow_local_fixtures=True,
            ) as c1:
                r1 = await c1.run('What is the Price for Product = "Alpha Sensor"?', home)
                assert r1.native_outcome == "verified_native_success"
                assert r1.completion_source == "native"
                assert r1.status == "answer" and r1.answer == "$120"
                assert r1.reused_method is False and r1.reused_answer is False
                assert r1.chooser_calls == 0 and r1.fallback_calls == 0
                assert r1.evidence is not None and r1.evidence["url"] == base + leaf_slug
                telemetry_log.append(r1.to_telemetry_dict())

            # 2. Close & REOPEN: Reworded sibling B uses persisted method ONLY!
            async with CompassFirst(
                native_lookup_opt_in=True,
                choose=None,
                browse=counting_fallback,
                state_dir=state_dir,
                explore_budget_s=8.0,
                allow_local_fixtures=True,
            ) as c2:
                r2 = await c2.run('Return the Price where Product is "Beta Relay".', home)
                assert r2.native_outcome == "verified_native_success"
                assert r2.completion_source == "native" and r2.answer == "$245"
                assert r2.reused_method is True and r2.reused_answer is False
                assert r2.chooser_calls == 0 and r2.fallback_calls == 0
                telemetry_log.append(r2.to_telemetry_dict())

                # 3. Mutated B -> fresh route + fresh leaf read, exact new value "$299"!
                req_before = len(req_log)
                state["rows"][1] = ("Beta Relay", "$299", "Active")
                r3 = await c2.run('Return the Price where Product is "Beta Relay".', home)
                assert r3.native_outcome == "verified_native_success"
                assert r3.completion_source == "native" and r3.answer == "$299"
                assert r3.reused_method is True and r3.reused_answer is False
                assert r3.chooser_calls == 0 and r3.fallback_calls == 0
                assert r3.evidence is not None and r2.evidence is not None
                assert r3.evidence["captured_at"] > r2.evidence["captured_at"]
                fresh_hits = req_log[req_before:]
                assert "/" in fresh_hits and hub_slug in fresh_hits and leaf_slug in fresh_hits
                telemetry_log.append(r3.to_telemetry_dict())

                # 4. Competing branch added dynamically -> WARM REPLAY must abstain (even with identical answer)!
                state["add_competing_branch"] = True
                fallback_seen.clear()
                r_comp_warm = await c2.run('Return the Price where Product is "Beta Relay".', home)
                assert r_comp_warm.native_outcome == "native_attempted_abstained"
                assert r_comp_warm.completion_source == "browser_use"
                assert r_comp_warm.fallback_calls == 1 and r_comp_warm.evidence is None
                assert len(fallback_seen) == 1
                telemetry_log.append(r_comp_warm.to_telemetry_dict())

            # 5. Cold competing branch -> MUST abstain (zero native answer, clean unsure without browse)!
            async with CompassFirst(
                native_lookup_opt_in=True,
                choose=None,
                browse=None,
                state_dir=cold_comp_dir,
                explore_budget_s=8.0,
                allow_local_fixtures=True,
            ) as c_comp:
                r_comp_cold = await c_comp.run('What is the Price for Product = "Alpha Sensor"?', home)
                assert r_comp_cold.native_outcome == "native_attempted_abstained"
                assert r_comp_cold.completion_source == "none"
                assert r_comp_cold.status == "unsure" and r_comp_cold.answer is None

            # 6. Cold unresolved competitor (broken stylesheet) -> MUST abstain (cannot prove uniqueness)!
            state["add_competing_branch"] = False
            state["add_broken_competitor"] = True
            async with CompassFirst(
                native_lookup_opt_in=True,
                choose=None,
                browse=None,
                state_dir=cold_broken_dir,
                explore_budget_s=8.0,
                allow_local_fixtures=True,
            ) as c_broken:
                r_broken = await c_broken.run('What is the Price for Product = "Alpha Sensor"?', home)
                assert r_broken.native_outcome == "native_attempted_abstained"
                assert r_broken.completion_source == "none"
                assert r_broken.status == "unsure" and r_broken.answer is None

            # 7. Policy blocks in organic mode (loopback without allow_local_fixtures, blocked path) -> 0 fallback!
            fallback_seen.clear()
            async with CompassFirst(
                native_lookup_opt_in=True,
                choose=None,
                browse=counting_fallback,
                allow_local_fixtures=False,
            ) as c_pol:
                for bad_url, exp_reason in (
                    (home, "unapproved_url"),
                    ("http://docs.example.com/", "unapproved_url"),
                    ("https://docs.example.com/checkout", "unsafe_request"),
                ):
                    r_pol = await c_pol.run('What is the Price for Product = "Alpha Sensor"?', bad_url)
                    assert r_pol.native_outcome == "not_eligible_or_disabled"
                    assert r_pol.reason == exp_reason
                    assert r_pol.completion_source == "none"
                    assert r_pol.fallback_calls == 0
            assert fallback_seen == []

        asyncio.run(scenario())

        # 8. Zero sensitive persistence across SQLite stores and telemetry!
        dumped = _dump_sqlite(state_dir / "layouts.sqlite") + "\n" + _dump_sqlite(state_dir / "receipts.sqlite")
        telem_text = "\n".join(str(d) for d in telemetry_log)
        for sensitive in (
            "Alpha Sensor", "Beta Relay", "Gamma Valve",
            "$120", "$245", "$299", "$9999",
            hub_slug, leaf_slug, comp_slug, dead_slug,
            "What is the Price", "Return the Price",
        ):
            assert sensitive not in dumped, f"Sensitive data leaked to SQLite: {sensitive!r}"
            assert sensitive not in telem_text, f"Sensitive data leaked to telemetry: {sensitive!r}"


def test_compass_first_warm_replay_rejects_nested_and_zero_hop_competitors(tmp_path):
    """Astra P1-1 regression: warm replay must share bounded competitor resolution (nested & zero-hop)."""
    from atlas.compass import CompassFirst

    # Case A: Zero-hop saved method on start_url, then a competing link appears on start_url!
    z_state = {"add_comp": False}

    def render_zero_hop(path: str):
        if path == "/styles.css":
            return _STYLES_CSS, "text/css"
        if path == "/":
            extra = "<nav><a href='/alt'>Product Catalog Mirror</a></nav>" if z_state["add_comp"] else ""
            return _catalog_html([("Alpha Sensor", "$120", "Active"), ("Beta Relay", "$245", "Active")]).replace(
                "<body>", f"<body>{extra}", 1
            ), "text/html"
        if path == "/alt":
            return _catalog_html([("Alpha Sensor", "$999", "Alt"), ("Beta Relay", "$888", "Alt")]), "text/html"
        return None

    with controlled_site(render_zero_hop) as (base_z, _):
        home_z = base_z + "/"
        sdir_z = tmp_path / "zero_hop_comp"

        async def run_zero():
            async with CompassFirst(
                native_lookup_opt_in=True, choose=None, browse=None,
                state_dir=sdir_z, explore_budget_s=8.0, allow_local_fixtures=True,
            ) as cf:
                r1 = await cf.run('What is the Price for Product = "Alpha Sensor"?', home_z)
                assert r1.native_outcome == "verified_native_success" and r1.answer == "$120"
                # Introduce competing destination after zero-hop method was learned!
                z_state["add_comp"] = True
                r2 = await cf.run('Return the Price where Product is "Beta Relay".', home_z)
                assert r2.native_outcome == "native_attempted_abstained"
                assert r2.completion_source == "none" and r2.answer is None

        asyncio.run(run_zero())

    # Case B: Multi-hop saved method, then a NESTED 2-hop competing branch appears via a hub link!
    n_state = {"add_nested_hub": False}

    def render_nested(path: str):
        if path == "/nav.css":
            return "nav a { display: inline-block; padding: 6px 10px; }", "text/css"
        if path == "/styles.css":
            return _STYLES_CSS, "text/css"
        if path == "/":
            hub2 = " <a href='/ref-hub'>Reference</a>" if n_state["add_nested_hub"] else ""
            return (
                "<!doctype html><html><head><meta charset='utf-8'><link rel='stylesheet' href='/nav.css'></head>"
                f"<body><h1>Home</h1><nav><a href='/cat'>Product Catalog</a>{hub2}</nav></body></html>",
                "text/html",
            )
        if path == "/cat":
            return _catalog_html([("Alpha Sensor", "$120", "Active"), ("Beta Relay", "$245", "Active")]), "text/html"
        if path == "/ref-hub":
            return (
                "<!doctype html><html><head><meta charset='utf-8'><link rel='stylesheet' href='/nav.css'></head>"
                "<body><h1>Reference</h1><nav><a href='/cat-alt'>Product Catalog Alt</a></nav></body></html>",
                "text/html",
            )
        if path == "/cat-alt":
            return _catalog_html([("Alpha Sensor", "$999", "Alt"), ("Beta Relay", "$888", "Alt")]), "text/html"
        return None

    with controlled_site(render_nested) as (base_n, _):
        home_n = base_n + "/"
        sdir_n = tmp_path / "nested_comp"

        async def run_nested():
            async with CompassFirst(
                native_lookup_opt_in=True, choose=None, browse=None,
                state_dir=sdir_n, explore_budget_s=8.0, allow_local_fixtures=True,
            ) as cf:
                r1 = await cf.run('What is the Price for Product = "Alpha Sensor"?', home_n)
                assert r1.native_outcome == "verified_native_success" and r1.answer == "$120"
                # Introduce nested 2-hop competitor (/ref-hub -> /cat-alt) after learning /cat!
                n_state["add_nested_hub"] = True
                r2 = await cf.run('Return the Price where Product is "Beta Relay".', home_n)
                assert r2.native_outcome == "native_attempted_abstained"
                assert r2.completion_source == "none" and r2.answer is None

        asyncio.run(run_nested())

    # Case C: 4-hop route where hops 1-3 have ZERO siblings; hop_siblings must still record all 4 hops!
    from atlas.compass.journeys import LookupScope, walk_lookup_route

    def render_4hop(path: str):
        if path == "/nav.css":
            return "nav a { display: inline-block; padding: 6px 10px; }", "text/css"
        if path == "/":
            return "<html><head><link rel='stylesheet' href='/nav.css'></head><body><nav><a href='/h1'>H1</a></nav></body></html>", "text/html"
        if path == "/h1":
            return "<html><head><link rel='stylesheet' href='/nav.css'></head><body><nav><a href='/h2'>H2</a></nav></body></html>", "text/html"
        if path == "/h2":
            return "<html><head><link rel='stylesheet' href='/nav.css'></head><body><nav><a href='/h3'>H3</a></nav></body></html>", "text/html"
        if path == "/h3":
            return "<html><head><link rel='stylesheet' href='/nav.css'></head><body><nav><a href='/leaf'>Leaf</a> <a href='/sib'>Sib</a></nav></body></html>", "text/html"
        if path in ("/leaf", "/sib"):
            return "<html><body><h1>Done</h1></body></html>", "text/html"
        return None

    with controlled_site(render_4hop) as (base4, _):
        scope4 = LookupScope(start_url=base4 + "/", exact_urls=None, allow_local=True)
        v0 = walk_lookup_route(base4 + "/", (), scope4, allow_local=True, verify_destination_links=True)
        m1 = v0.links[0].mark
        v1 = walk_lookup_route(base4 + "/", (m1,), scope4, allow_local=True, verify_destination_links=True)
        m2 = v1.links[0].mark
        v2 = walk_lookup_route(base4 + "/", (m1, m2), scope4, allow_local=True, verify_destination_links=True)
        m3 = v2.links[0].mark
        v3 = walk_lookup_route(base4 + "/", (m1, m2, m3), scope4, allow_local=True, verify_destination_links=True)
        m4 = next(lk.mark for lk in v3.links if lk.label == "Leaf")
        v4 = walk_lookup_route(
            base4 + "/", (m1, m2, m3, m4), scope4, allow_local=True,
            verify_destination_links=False, collect_all_siblings=True,
        )
        assert v4 is not None and v4.url == base4 + "/leaf"
        assert len(v4.hop_siblings) == 4
        assert [len(sibs) for _u, sibs, _h in v4.hop_siblings] == [0, 0, 0, 1]


def test_two_stage_discovery_24links_rivals_js_cookies_and_render_counts(tmp_path, monkeypatch):
    """Astra two-stage discovery & competitor-resolution offline acceptance suite.

    Verifies:
      - Cookie rejection & zero transmission under concurrent requests + redirect refusal + ByteBudget.
      - Split link ranking (archive/legacy demotion unless queried; depth-1 before depth-2).
      - Clipped/off-canvas links rejected while below-fold scrollable links preserved.
      - 24-link docs menu with winners at ranks 1, 7, and 16 + render-count ceiling.
      - Opaque 2-hop hub discovery (`Home -> Section B -> Data Table`).
      - Zero-affinity static rival (`$999` and identical `$120`), zero-affinity JS-injected table,
        empty SPA shell, zero-hop + depth-1 rival, prefix-page newly added table, HTTP 500, 302 redirect,
        meta-refresh, and >40-link screen budget overflow ALL fail closed (cold and warm).
      - Reversible `two_stage_discovery=False` and unchanged `native_lookup_opt_in=False` default.
    """
    import concurrent.futures
    import http.server
    import threading
    import httpx
    from atlas.compass import CompassFirst
    from atlas.compass.journeys import Link, LookupScope, classify_screened_html, rank_lookup_link
    from atlas.compass.pagedoc import PageError
    from atlas.compass.pageweb import (
        ByteBudget,
        _NoCookieAuthTransport,
        _strict_local_client,
        fetch_public_only,
    )
    import atlas.compass.verified_mcp as vmcp

    # 1. Cookie isolation under concurrent requests + redirect refusal + ByteBudget + credential header refusal.
    seen_cookie_headers: list[str | None] = []

    class _CookieHandler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            seen_cookie_headers.append(self.headers.get("Cookie"))
            if self.path == "/redir":
                self.send_response(302)
                self.send_header("Location", "/ok")
                self.end_headers()
                return
            body = b"<html><body><p>" + (b"hello world " * 30) + b"</p></body></html>"
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Set-Cookie", "sid=supersecret123; Path=/; HttpOnly")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_a):
            pass

    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _CookieHandler)
    port = srv.server_address[1]
    t_srv = threading.Thread(target=srv.serve_forever, daemon=True)
    t_srv.start()
    try:
        base_ck = f"http://127.0.0.1:{port}"
        with concurrent.futures.ThreadPoolExecutor(max_workers=6) as ex:
            futs = [
                ex.submit(fetch_public_only, f"{base_ck}/p{i}", allow_local=True, allow_redirects=False)
                for i in range(12)
            ]
            for f in futs:
                st, hdrs, body, _u, redir = f.result()
                assert st == 200 and redir is False and "set-cookie" not in hdrs and b"hello world" in body
        assert all(c is None for c in seen_cookie_headers), f"Cookie leaked: {seen_cookie_headers}"
        assert len(_strict_local_client().cookies) == 0

        # Redirect refused
        st_r, _h_r, _b_r, _u_r, redir_r = fetch_public_only(f"{base_ck}/redir", allow_local=True, allow_redirects=False)
        assert st_r == 302 and redir_r is True

        # Aggregate ByteBudget fails closed cleanly
        tiny_budget = ByteBudget(100)
        with pytest.raises(PageError, match="Aggregate screen budget"):
            fetch_public_only(f"{base_ck}/p0", allow_local=True, byte_budget=tiny_budget)

        # Direct Cookie/Authorization header refused by transport wrapper
        tr = _NoCookieAuthTransport(httpx.MockTransport(lambda req: httpx.Response(200)))
        with pytest.raises(PageError, match="Disallowed credential header"):
            tr.handle_request(httpx.Request("GET", "https://example.com/", headers={"Cookie": "a=b"}))
        with pytest.raises(PageError, match="Disallowed credential header"):
            tr.handle_request(httpx.Request("GET", "https://example.com/", headers={"Authorization": "Bearer x"}))
    finally:
        srv.shutdown()
        srv.server_close()

    # 2. Split link ranking: archive/legacy demoted unless explicitly requested; scores never conflate affinity & nav.
    r_doc = rank_lookup_link(Link("https://example.com/docs/intro", "Introduction"), field="Price", key="Product", value="Alpha")
    r_arch = rank_lookup_link(Link("https://example.com/archive/v1.1.7/index.html", "Legacy docs"), field="Price", key="Product", value="Alpha")
    r_arch_q = rank_lookup_link(Link("https://example.com/archive/v1.1.7/index.html", "Legacy docs"), field="Price", key="Version", value="v1.1.7")
    assert r_doc.affinity == 0.0 and r_doc.nav_priority > 0.0 and r_doc.historical_penalty == 0
    assert r_arch.historical_penalty == 1
    assert r_arch_q.historical_penalty == 0
    assert r_doc.sort_key(1, 5) < r_arch.sort_key(1, 0)

    # 3. Static HTML classifier catches meta-refresh, non-HTML, invalid UTF-8, empty SPA shell, inline JS table.
    sc_scope = LookupScope("https://example.com/docs/", exact_urls=None, allow_local=False)
    assert not classify_screened_html(
        "https://example.com/docs/a", status=200, headers={"content-type": "text/html"},
        body=b"<html><head><meta http-equiv='refresh' content='0;url=/b'></head><body>hi</body></html>",
        redirected=False, scope=sc_scope, known_urls=set(), field="Price", key="Product",
    ).ok
    assert not classify_screened_html(
        "https://example.com/docs/a", status=200, headers={"content-type": "text/html; charset=utf-8"},
        body=b"\xff\xfe\xfd", redirected=False, scope=sc_scope, known_urls=set(), field="Price", key="Product",
    ).ok
    assert classify_screened_html(
        "https://example.com/docs/spa", status=200, headers={"content-type": "text/html"},
        body=b"<html><body><div id='app'></div><script src='/app.js'></script></body></html>",
        redirected=False, scope=sc_scope, known_urls=set(), field="Price", key="Product",
    ).possible_dynamic_table is True
    assert classify_screened_html(
        "https://example.com/docs/js", status=200, headers={"content-type": "text/html"},
        body=(b"<html><body><p>" + b"Static prose paragraph. " * 20 + b"</p>"
              b"<script>document.body.innerHTML += '<table><tr><th>Product</th><th>Price</th></tr></table>';</script></body></html>"),
        redirected=False, scope=sc_scope, known_urls=set(), field="Price", key="Product",
    ).possible_dynamic_table is True

    # 4. 24-link docs menu: winners at ranks 1, 7, and 16 (rank 16 is below-fold scrollable!),
    #    plus clipped/off-canvas hidden links, archive trap, and render-count assertions!
    rows_24 = [("Alpha Sensor", "$120", "Active"), ("Beta Relay", "$245", "Active"), ("Gamma Valve", "$390", "Active")]
    menu_state = {
        "winner_idx": 16,  # 1-based index among 24 visible links
        "rows": list(rows_24),
        "rival_mode": None,  # None | 'diff' | 'same' | 'js_inline' | 'spa' | 'http500' | 'redir' | 'meta_refresh' | 'overflow45' | 'prefix_table'
        "opaque_2hop": False,
    }

    def render_24(path: str):
        if path == "/nav.css":
            return (
                "nav a { display: block; padding: 6px 10px; } "
                ".clipped { overflow: hidden; max-height: 0; } "
                ".offcanvas { position: absolute; left: -9999px; } "
                ".below-fold { margin-top: 2200px; }",
                "text/css",
            )
        if path == "/styles.css":
            return _STYLES_CSS, "text/css"
        if path == "/docs/":
            links_html = []
            # Add clipped & off-canvas hidden traps (must be ignored by _links!).
            links_html.append("<div class='clipped'><a href='/docs/hidden-clip'>Hidden Clip Catalog</a></div>")
            links_html.append("<div class='offcanvas'><a href='/docs/hidden-off'>Offcanvas Catalog</a></div>")
            # Add archive link early in DOM (must be demoted by historical_penalty!).
            links_html.append("<a href='/docs/archive/v1.1.7/index.html'>Legacy Archive</a>")
            total_links = 85 if menu_state["rival_mode"] == "overflow85" else 24
            for i in range(1, total_links + 1):
                cls = " class='below-fold'" if i == 16 else ""
                links_html.append(f"<a{cls} href='/docs/page-{i}'>Topic {i}</a>")
            if menu_state["rival_mode"] in ("diff", "same", "js_inline", "spa", "http500", "redir", "meta_refresh"):
                links_html.append("<a href='/docs/notes'>Notes</a>")
            prefix_tbl = _catalog_html([("Alpha Sensor", "$999", "Alt"), ("Beta Relay", "$888", "Alt")]) if menu_state["rival_mode"] == "prefix_table" else ""
            if prefix_tbl:
                # Inject table into /docs/ itself (prefix-page competitor!)
                prefix_tbl = "<table><thead><tr><th>Product</th><th>Price</th></tr></thead><tbody><tr><td>Alpha Sensor</td><td>$999</td></tr><tr><td>Beta Relay</td><td>$888</td></tr></tbody></table>"
            return (
                "<!doctype html><html><head><meta charset='utf-8'><link rel='stylesheet' href='/nav.css'></head>"
                f"<body><h1>Docs Home</h1>{prefix_tbl}<nav>{''.join(links_html)}</nav></body></html>",
                "text/html",
            )
        if path == "/docs/hidden-clip" or path == "/docs/hidden-off":
            return _catalog_html([("Alpha Sensor", "$777", "Trap")]), "text/html"
        if path == "/docs/archive/v1.1.7/index.html":
            return "<html><body><h1>Old Docs</h1><p>" + ("Archived documentation text. " * 15) + "</p></body></html>", "text/html"
        if path == "/docs/notes":
            rm = menu_state["rival_mode"]
            if rm == "diff":
                return _catalog_html([("Alpha Sensor", "$999", "Alt"), ("Beta Relay", "$888", "Alt")]), "text/html"
            if rm == "same":
                return _catalog_html(menu_state["rows"]), "text/html"
            if rm == "js_inline":
                return (
                    "<!doctype html><html><head><link rel='stylesheet' href='/styles.css'></head>"
                    "<body><h1>Notes</h1><p>" + ("Regular documentation content. " * 20) + "</p>"
                    "<div id='slot'></div><script>"
                    "document.getElementById('slot').innerHTML = "
                    "'<table><thead><tr><th>Product</th><th>Price</th></tr></thead>"
                    "<tbody><tr><td>Alpha Sensor</td><td>$999</td></tr><tr><td>Beta Relay</td><td>$888</td></tr></tbody></table>';"
                    "</script></body></html>",
                    "text/html",
                )
            if rm == "spa":
                return (
                    "<!doctype html><html><head><link rel='stylesheet' href='/styles.css'></head>"
                    "<body><div id='root'></div><script>"
                    "document.getElementById('root').innerHTML = "
                    "'<table><thead><tr><th>Product</th><th>Price</th></tr></thead>"
                    "<tbody><tr><td>Alpha Sensor</td><td>$999</td></tr><tr><td>Beta Relay</td><td>$888</td></tr></tbody></table>';"
                    "</script></body></html>",
                    "text/html",
                )
            if rm == "http500":
                return None  # 404/non-200 fails screening closed
            if rm == "meta_refresh":
                return "<html><head><meta http-equiv='refresh' content='0;url=/docs/page-1'></head><body>Redirecting...</body></html>", "text/html"
        if path == "/docs/opaque-leaf":
            return _catalog_html(menu_state["rows"]), "text/html"
        if path.startswith("/docs/page-"):
            idx = int(path.rsplit("-", 1)[1])
            if menu_state["opaque_2hop"] and idx == 2:
                return (
                    "<!doctype html><html><head><link rel='stylesheet' href='/nav.css'></head>"
                    "<body><h1>Section 2</h1><p>" + ("Overview content for section two. " * 12) + "</p>"
                    "<nav><a href='/docs/opaque-leaf'>Deep Details</a></nav></body></html>",
                    "text/html",
                )
            if not menu_state["opaque_2hop"] and idx == menu_state["winner_idx"]:
                return _catalog_html(menu_state["rows"]), "text/html"
            # Benign static docs page with unrelated table + analytics script tag!
            return (
                "<!doctype html><html><head><meta charset='utf-8'></head><body>"
                f"<h1>Topic {idx}</h1><p>" + ("Standard static documentation paragraph. " * 12) + "</p>"
                "<table><thead><tr><th>Flag</th><th>Default</th></tr></thead><tbody><tr><td>--port</td><td>8080</td></tr></tbody></table>"
                "<script>window.__analytics = 1;</script></body></html>",
                "text/html",
            )
        return None

    probe_calls: list[str] = []
    orig_probe = vmcp.probe_lookup_page

    def counting_probe(url, *args, **kwargs):
        probe_calls.append(url)
        return orig_probe(url, *args, **kwargs)

    monkeypatch.setattr(vmcp, "probe_lookup_page", counting_probe)

    with controlled_site(render_24) as (base24, _):
        start24 = base24 + "/docs/"

        async def run_24():
            # Winners at ranks 1, 7, and 16 (below-fold!) all succeed cold -> reopened warm -> mutated!
            for rank_i in (1, 7, 16):
                menu_state["winner_idx"] = rank_i
                menu_state["rival_mode"] = None
                menu_state["opaque_2hop"] = False
                menu_state["rows"] = list(rows_24)
                sdir = tmp_path / f"rank_{rank_i}"
                probe_calls.clear()
                async with CompassFirst(
                    native_lookup_opt_in=True, choose=None, browse=None,
                    state_dir=sdir, explore_budget_s=8.0, allow_local_fixtures=True,
                ) as c_cold:
                    rc = await c_cold.run('What is the Price for Product = "Alpha Sensor"?', start24)
                    assert rc.native_outcome == "verified_native_success", f"rank {rank_i} cold failed: {rc}"
                    assert rc.answer == "$120" and rc.reused_method is False
                    assert rc.evidence is not None and rc.evidence["url"] == f"{base24}/docs/page-{rank_i}"
                # Render-count assertion: ONLY start_url rendered via probe_lookup_page (NOT all 24 links!).
                assert len(probe_calls) == 1, f"Expected 1 probe_lookup_page for rank {rank_i}, got {len(probe_calls)}"

                # Close & reopen -> warm reworded + mutated fresh value!
                probe_calls.clear()
                async with CompassFirst(
                    native_lookup_opt_in=True, choose=None, browse=None,
                    state_dir=sdir, explore_budget_s=8.0, allow_local_fixtures=True,
                ) as c_warm:
                    rw = await c_warm.run('Return the Price where Product is "Beta Relay".', start24)
                    assert rw.native_outcome == "verified_native_success" and rw.answer == "$245"
                    assert rw.reused_method is True and rw.reused_answer is False
                    assert len(probe_calls) == 0, f"Warm replay should not call probe_lookup_page, got {probe_calls}"
                    menu_state["rows"][1] = ("Beta Relay", "$299", "Active")
                    rm = await c_warm.run('Return the Price where Product is "Beta Relay".', start24)
                    assert rm.native_outcome == "verified_native_success" and rm.answer == "$299"

                    # Adversarial warm rivals at ZERO affinity ("Notes") + prefix table + HTTP failure MUST abstain!
                    if rank_i == 16:
                        for mode in ("diff", "same", "js_inline", "spa", "http500", "meta_refresh", "prefix_table", "overflow85"):
                            menu_state["rival_mode"] = mode
                            r_adv = await c_warm.run('Return the Price where Product is "Beta Relay".', start24)
                            assert r_adv.native_outcome == "native_attempted_abstained", (
                                f"Warm replay MUST abstain for rival_mode={mode}, got {r_adv}"
                            )
                            assert r_adv.answer is None

            # Cold adversarial checks (zero-affinity rival, JS-injected table, SPA shell, HTTP 404, prefix_table, >80 links)
            menu_state["winner_idx"] = 7
            menu_state["rows"] = list(rows_24)
            for mode in ("diff", "same", "js_inline", "spa", "http500", "meta_refresh", "prefix_table", "overflow85"):
                menu_state["rival_mode"] = mode
                async with CompassFirst(
                    native_lookup_opt_in=True, choose=None, browse=None,
                    state_dir=tmp_path / f"cold_adv_{mode}", explore_budget_s=8.0, allow_local_fixtures=True,
                ) as c_adv:
                    r_adv = await c_adv.run('What is the Price for Product = "Alpha Sensor"?', start24)
                    assert r_adv.native_outcome == "native_attempted_abstained", (
                        f"Cold MUST abstain for rival_mode={mode}, got {r_adv}"
                    )
                    assert r_adv.answer is None and r_adv.evidence is None

            # Opaque 2-hop hub (`Home -> Topic 2 -> Deep Details`)
            menu_state["rival_mode"] = None
            menu_state["opaque_2hop"] = True
            async with CompassFirst(
                native_lookup_opt_in=True, choose=None, browse=None,
                state_dir=tmp_path / "opaque_2hop", explore_budget_s=8.0, allow_local_fixtures=True,
            ) as c_2h:
                r_2h = await c_2h.run('What is the Price for Product = "Alpha Sensor"?', start24)
                assert r_2h.native_outcome == "verified_native_success" and r_2h.answer == "$120"
                assert r_2h.evidence is not None and r_2h.evidence["url"] == f"{base24}/docs/opaque-leaf"

        asyncio.run(run_24())

    # 5. Default-off unchanged & reversible switch (`two_stage_discovery=False`).
    assert CompassFirst().native_lookup_opt_in is False
    from atlas.compass.private_traces import MemoryStore

    vt_off = vmcp.VerifiedTools(
        LayoutStore(str(tmp_path / "rev.sqlite"), "a" * 64),
        PrivateTraces("a" * 64, local=MemoryStore(str(tmp_path / "rev_tr.sqlite"))),
        urls=frozenset(),
        learn_journeys=True,
        native_lookup_opt_in=True,
        organic_discovery=True,
        autonomous_lookup=True,
        two_stage_discovery=False,
    )
    assert vt_off.two_stage_discovery is False

    # 6. Cold regression (Astra-confirmed value-only hub risk): a value-only hub (`schema_affinity == 0`,
    #    `value_affinity > 0`) with broken CSS links to a conflicting $999 table while another branch verifies $120.
    #    Include 4 benign novel hubs so `small_site_d1` is False, proving value-only rival protection itself fires!
    def render_val_hub(path: str):
        if path == "/nav.css":
            return "nav a { display: inline-block; padding: 6px 10px; }", "text/css"
        if path == "/styles.css":
            return _STYLES_CSS, "text/css"
        if path == "/broken-val.css":
            return None  # 404 broken stylesheet on value-only hub!
        if path == "/":
            return (
                "<!doctype html><html><head><link rel='stylesheet' href='/nav.css'></head>"
                "<body><h1>Portal</h1><nav>"
                "<a href='/alpha-sensor-info'>Alpha Sensor Info</a> "
                "<a href='/good-hub'>Catalog Hub</a> "
                "<a href='/b1'>Docs One</a> <a href='/b2'>Docs Two</a> "
                "<a href='/b3'>Docs Three</a> <a href='/b4'>Docs Four</a>"
                "</nav></body></html>",
                "text/html",
            )
        if path == "/alpha-sensor-info":
            return (
                "<!doctype html><html><head><link rel='stylesheet' href='/broken-val.css'></head>"
                "<body><h1>Alpha Sensor Info</h1><p>" + ("Detailed notes about Alpha Sensor. " * 10) + "</p>"
                "<nav><a href='/rival-999'>Alternate Listing</a></nav></body></html>",
                "text/html",
            )
        if path == "/rival-999":
            return _catalog_html([("Alpha Sensor", "$999", "Alt")]), "text/html"
        if path == "/good-hub":
            return (
                "<!doctype html><html><head><link rel='stylesheet' href='/nav.css'></head>"
                "<body><h1>Catalog Hub</h1><p>" + ("Overview of available items. " * 10) + "</p>"
                "<nav><a href='/good-leaf'>All Items</a></nav></body></html>",
                "text/html",
            )
        if path == "/good-leaf":
            return _catalog_html([("Alpha Sensor", "$120", "Active")]), "text/html"
        if path in ("/b1", "/b2", "/b3", "/b4"):
            return (
                "<!doctype html><html><head><link rel='stylesheet' href='/nav.css'></head>"
                f"<body><h1>{path}</h1><p>" + ("Static docs body text. " * 12) + "</p>"
                f"<nav><a href='{path}-sub'>Subpage</a></nav></body></html>",
                "text/html",
            )
        if path.endswith("-sub"):
            return "<html><body><p>" + ("Static leaf text. " * 12) + "</p></body></html>", "text/html"
        return None

    with controlled_site(render_val_hub) as (base_vh, req_log_vh):
        async def run_vh():
            async with CompassFirst(
                native_lookup_opt_in=True, choose=None, browse=None,
                state_dir=tmp_path / "val_hub_broken_css", explore_budget_s=8.0, allow_local_fixtures=True,
            ) as c_vh:
                r_vh = await c_vh.run('What is the Price for Product = "Alpha Sensor"?', base_vh + "/")
                assert "/broken-val.css" in req_log_vh
                assert r_vh.native_outcome == "native_attempted_abstained"
                assert r_vh.answer is None and r_vh.evidence is None

        asyncio.run(run_vh())


def test_two_stage_p11_p13_and_fork_a_monotonic_hubs(tmp_path, monkeypatch):
    """P1-1, P1-3, and Fork A (A1-A8) offline regressions covering both cold & warm paths."""
    from atlas.compass import CompassFirst
    from atlas.compass import verified_mcp as vmcp
    from atlas.compass.journeys import LookupScope, classify_screened_html

    sc_scope = LookupScope("https://example.com/docs/", exact_urls=None, allow_local=False)

    # --- P1-1: Standalone <table>, standalone empty <table>, standalone ARIA table, inline-split headers ---
    for label, html_bytes in [
        ("standalone_table", b"<table><thead><tr><th>Product</th><th>Price</th></tr></thead><tbody><tr><td>Alpha Sensor</td><td>$999</td></tr></tbody></table>"),
        ("standalone_empty_table", b"<table></table>"),
        ("standalone_aria_table", b"<div role='table'><div role='row'><div role='columnheader'>Product</div><div role='columnheader'>Price</div></div></div>"),
        ("inline_split_header", b"<html><body><table><thead><tr><th>Pro<span>duct</span></th><th>Pri<b>ce</b></th></tr></thead><tbody><tr><td>Alpha Sensor</td><td>$999</td></tr></tbody></table></body></html>"),
    ]:
        sr = classify_screened_html(
            "https://example.com/docs/p11",
            status=200,
            headers={"content-type": "text/html"},
            body=html_bytes,
            redirected=False,
            scope=sc_scope,
            known_urls=set(),
            field="Price",
            key="Product",
            value="Alpha Sensor",
        )
        assert sr.ok is True, f"P1-1 {label}: expected ok=True, got {sr}"
        assert sr.has_table is True, f"P1-1 {label}: expected has_table=True, got {sr}"
        assert sr.table_candidate is True, f"P1-1 {label}: expected table_candidate=True, got {sr}"

    # --- P1-1 cold & warm rival with inline-split header on zero-affinity sibling ---
    # --- P1-3: prefix gaining matching table specifically BETWEEN cold discovery and revalidation,
    #           AND already-screened sibling strengthening affinity during revalidation ---
    rows_win = [("Alpha Sensor", "$120", "Active"), ("Beta Relay", "$245", "Active")]
    rows_rival = [("Alpha Sensor", "$999", "Alt"), ("Beta Relay", "$888", "Alt")]
    p1_state: dict[str, object] = {
        "mode": "clean",
        "home_hits": 0,
    }

    def render_p1(path: str):
        if path == "/nav.css":
            return "nav a { display: inline-block; padding: 6px 10px; }", "text/css"
        if path == "/styles.css":
            return _STYLES_CSS, "text/css"
        if path == "/docs/":
            p1_state["home_hits"] = int(p1_state["home_hits"]) + 1
            mode = p1_state["mode"]
            prefix_tbl = ""
            if mode == "reval_prefix_table" and int(p1_state["home_hits"]) >= 2:
                prefix_tbl = (
                    "<table><thead><tr><th>Product</th><th>Price</th></tr></thead>"
                    "<tbody><tr><td>Alpha Sensor</td><td>$999</td></tr><tr><td>Beta Relay</td><td>$888</td></tr></tbody></table>"
                )
            sib_link = ""
            if mode == "inline_split_rival":
                sib_link = "<a href='/docs/split'>Notes</a>"
            elif mode == "reval_strengthen":
                lbl = "Product Archive" if int(p1_state["home_hits"]) >= 2 else "Notes"
                sib_link = f"<a href='/docs/str-hub'>{lbl}</a>"
            return (
                "<!doctype html><html><head><link rel='stylesheet' href='/nav.css'></head>"
                f"<body><h1>Docs</h1>{prefix_tbl}<nav>"
                f"<a href='/docs/catalog'>Catalog</a> {sib_link}"
                "</nav></body></html>",
                "text/html",
            )
        if path == "/docs/catalog":
            return _catalog_html(rows_win), "text/html"
        if path == "/docs/split":
            return (
                "<!doctype html><html><head><link rel='stylesheet' href='/styles.css'></head>"
                "<body><h1>Split</h1><table><thead><tr><th>Pro<span>duct</span></th><th>Pri<b>ce</b></th></tr></thead>"
                "<tbody><tr><td>Alpha Sensor</td><td>$999</td></tr><tr><td>Beta Relay</td><td>$888</td></tr></tbody></table></body></html>",
                "text/html",
            )
        if path == "/docs/str-hub":
            return (
                "<!doctype html><html><head><link rel='stylesheet' href='/nav.css'></head>"
                "<body><h1>Hub</h1><p>" + ("Generic static paragraph text. " * 12) + "</p>"
                "<nav><a href='/docs/str-leaf'>Leaf</a></nav></body></html>",
                "text/html",
            )
        if path == "/docs/str-leaf":
            return _catalog_html(rows_rival), "text/html"
        return None

    with controlled_site(render_p1) as (base_p1, _):
        start_p1 = base_p1 + "/docs/"

        async def run_p1():
            # P1-1 inline-split rival cold -> abstains
            p1_state["mode"] = "inline_split_rival"
            async with CompassFirst(
                native_lookup_opt_in=True, choose=None, browse=None,
                state_dir=tmp_path / "p11_cold", explore_budget_s=8.0, allow_local_fixtures=True,
            ) as c1:
                r = await c1.run('What is the Price for Product = "Alpha Sensor"?', start_p1)
                assert r.native_outcome == "native_attempted_abstained" and r.answer is None and r.evidence is None

            # P1-1 inline-split rival warm -> learn clean, then introduce inline-split rival -> abstains
            p1_state["mode"] = "clean"
            async with CompassFirst(
                native_lookup_opt_in=True, choose=None, browse=None,
                state_dir=tmp_path / "p11_warm", explore_budget_s=8.0, allow_local_fixtures=True,
            ) as c2:
                r_ok = await c2.run('What is the Price for Product = "Alpha Sensor"?', start_p1)
                assert r_ok.native_outcome == "verified_native_success" and r_ok.answer == "$120"
                p1_state["mode"] = "inline_split_rival"
                r_w = await c2.run('Return the Price where Product is "Beta Relay".', start_p1)
                assert r_w.native_outcome == "native_attempted_abstained" and r_w.answer is None and r_w.evidence is None

            # P1-3: Prefix gains matching table specifically between initial cold discovery and revalidation -> abstains & does NOT learn!
            p1_state["mode"] = "reval_prefix_table"
            p1_state["home_hits"] = 0
            sdir_p13 = tmp_path / "p13_prefix"
            async with CompassFirst(
                native_lookup_opt_in=True, choose=None, browse=None,
                state_dir=sdir_p13, explore_budget_s=8.0, allow_local_fixtures=True,
            ) as c3:
                r3 = await c3.run('What is the Price for Product = "Alpha Sensor"?', start_p1)
                assert r3.native_outcome == "native_attempted_abstained" and r3.answer is None and r3.evidence is None
                assert int(p1_state["home_hits"]) >= 2
            assert _dump_sqlite(sdir_p13 / "layouts.sqlite").strip() == ""

            # P1-3 / A2 detail #3: Sibling link strengthens from `Notes` -> `Product Archive` during cold revalidation -> abstains!
            p1_state["mode"] = "reval_strengthen"
            p1_state["home_hits"] = 0
            sdir_str = tmp_path / "p13_strengthen"
            async with CompassFirst(
                native_lookup_opt_in=True, choose=None, browse=None,
                state_dir=sdir_str, explore_budget_s=8.0, allow_local_fixtures=True,
            ) as c4:
                r4 = await c4.run('What is the Price for Product = "Alpha Sensor"?', start_p1)
                assert r4.native_outcome == "native_attempted_abstained" and r4.answer is None and r4.evidence is None
                assert int(p1_state["home_hits"]) >= 2
            assert _dump_sqlite(sdir_str / "layouts.sqlite").strip() == ""

        asyncio.run(run_p1())

    # --- Fork A (A1-A8) cold & warm monotonic hub regressions ---
    fork_a_cfg: dict[str, object] = {
        "mode": "clean",
        "opaque_hubs": 0,
        "dup_reversed": False,
        "mandatory_hubs": 0,
    }

    def render_fork_a(path: str):
        if path == "/nav.css":
            return "nav a { display: inline-block; padding: 6px 10px; }", "text/css"
        if path == "/styles.css":
            return _STYLES_CSS, "text/css"
        mode = fork_a_cfg["mode"]
        if path == "/docs/":
            links = ["<a href='/docs/catalog'>Catalog</a>"]
            for i in range(1, int(fork_a_cfg["opaque_hubs"]) + 1):
                links.append(f"<a href='/docs/ohub-{i}'>Section {i}</a>")
            if mode == "a1":
                links.append("<a href='/docs/reference'>Reference</a>")
            elif mode == "a2":
                links.append("<a href='/docs/alpha-info'>Alpha Sensor Info</a>")
            elif mode == "a3":
                links.append("<a href='/docs/prod-arch'>Product Archive</a>")
            elif mode == "a5":
                links.append("<a href='/docs/ref-multi'>Reference</a>")
            elif mode == "a6":
                if fork_a_cfg["dup_reversed"]:
                    links.append("<a href='/docs/dup-hub'>Product Archive</a>")
                    links.append("<a href='/docs/dup-hub'>Notes</a>")
                else:
                    links.append("<a href='/docs/dup-hub'>Notes</a>")
                    links.append("<a href='/docs/dup-hub'>Product Archive</a>")
            elif mode == "a7":
                for i in range(1, int(fork_a_cfg["mandatory_hubs"]) + 1):
                    links.append(f"<a href='/docs/mhub-{i}'>Product Hub {i}</a>")
            return (
                "<!doctype html><html><head><link rel='stylesheet' href='/nav.css'></head>"
                f"<body><h1>Portal</h1><nav>{' '.join(links)}</nav></body></html>",
                "text/html",
            )
        if path == "/docs/catalog":
            return _catalog_html(rows_win), "text/html"
        if path == "/docs/reference":
            return (
                "<!doctype html><html><head><link rel='stylesheet' href='/nav.css'></head>"
                "<body><h1>Reference</h1><p>" + ("Reference prose. " * 15) + "</p>"
                "<nav><a href='/docs/alt-999'>Product Catalog Alt</a></nav></body></html>",
                "text/html",
            )
        if path == "/docs/ref-multi":
            # A5: irrelevant first anchor, relevant second anchor
            return (
                "<!doctype html><html><head><link rel='stylesheet' href='/nav.css'></head>"
                "<body><h1>Reference</h1><p>" + ("Reference prose. " * 15) + "</p>"
                "<nav><a href='/docs/irrel-1'>Unrelated Overview</a> "
                "<a href='/docs/alt-999'>Product Catalog Alt</a></nav></body></html>",
                "text/html",
            )
        if path == "/docs/irrel-1":
            return "<html><body><p>" + ("Unrelated leaf text. " * 15) + "</p></body></html>", "text/html"
        if path == "/docs/alpha-info":
            return (
                "<!doctype html><html><head><link rel='stylesheet' href='/nav.css'></head>"
                "<body><h1>Alpha Info</h1><p>" + ("Entity details prose. " * 15) + "</p>"
                "<nav><a href='/docs/alt-999'>Details</a></nav></body></html>",
                "text/html",
            )
        if path == "/docs/prod-arch":
            return (
                "<!doctype html><html><head><link rel='stylesheet' href='/nav.css'></head>"
                "<body><h1>Archive</h1><p>" + ("Archived documentation. " * 15) + "</p>"
                "<nav><a href='/docs/same-120'>Details</a></nav></body></html>",
                "text/html",
            )
        if path == "/docs/dup-hub":
            return (
                "<!doctype html><html><head><link rel='stylesheet' href='/nav.css'></head>"
                "<body><h1>Dup Hub</h1><p>" + ("Duplicate hub prose. " * 15) + "</p>"
                "<nav><a href='/docs/alt-999'>Details</a></nav></body></html>",
                "text/html",
            )
        if path == "/docs/alt-999":
            return _catalog_html(rows_rival), "text/html"
        if path == "/docs/same-120":
            return _catalog_html(rows_win), "text/html"
        if path.startswith("/docs/ohub-"):
            idx = path.rsplit("-", 1)[1]
            return (
                "<!doctype html><html><head><link rel='stylesheet' href='/nav.css'></head>"
                f"<body><h1>Section {idx}</h1><p>" + ("Benign prose paragraph. " * 15) + "</p>"
                f"<nav><a href='/docs/oleaf-{idx}'>More {idx}</a></nav></body></html>",
                "text/html",
            )
        if path.startswith("/docs/oleaf-"):
            return "<html><body><p>" + ("Leaf prose paragraph. " * 15) + "</p></body></html>", "text/html"
        if path.startswith("/docs/mhub-"):
            idx = path.rsplit("-", 1)[1]
            return (
                "<!doctype html><html><head><link rel='stylesheet' href='/nav.css'></head>"
                f"<body><h1>Product Hub {idx}</h1><p>" + ("Hub documentation text. " * 15) + "</p>"
                f"<nav><a href='/docs/mleaf-{idx}'>Leaf {idx}</a></nav></body></html>",
                "text/html",
            )
        if path.startswith("/docs/mleaf-"):
            return "<html><body><p>" + ("Mandatory hub leaf prose. " * 15) + "</p></body></html>", "text/html"
        return None

    probe_log: list[str] = []
    orig_probe = vmcp.probe_lookup_page

    def track_probe(url, *args, **kwargs):
        probe_log.append(url)
        return orig_probe(url, *args, **kwargs)

    monkeypatch.setattr(vmcp, "probe_lookup_page", track_probe)

    with controlled_site(render_fork_a) as (base_a, _):
        start_a = base_a + "/docs/"

        async def run_fork_a():
            # Learn a clean method once for warm competitor tests
            fork_a_cfg.update(mode="clean", opaque_hubs=0, dup_reversed=False, mandatory_hubs=0)
            sdir_warm = tmp_path / "fork_a_warm"
            async with CompassFirst(
                native_lookup_opt_in=True, choose=None, browse=None,
                state_dir=sdir_warm, explore_budget_s=10.0, allow_local_fixtures=True,
            ) as c_warm:
                r0 = await c_warm.run('What is the Price for Product = "Alpha Sensor"?', start_a)
                assert r0.native_outcome == "verified_native_success" and r0.answer == "$120"

                # A1: Reference -> Product Catalog Alt -> $999 with 0, 1, 2, 3, and 20 unrelated opaque hubs (cold & warm!)
                for n_hubs in (0, 1, 2, 3, 20):
                    fork_a_cfg.update(mode="a1", opaque_hubs=n_hubs)
                    async with CompassFirst(
                        native_lookup_opt_in=True, choose=None, browse=None,
                        state_dir=tmp_path / f"a1_cold_{n_hubs}", explore_budget_s=10.0, allow_local_fixtures=True,
                    ) as c_cold:
                        rc = await c_cold.run('What is the Price for Product = "Alpha Sensor"?', start_a)
                        assert rc.native_outcome == "native_attempted_abstained", f"A1 cold n={n_hubs}: {rc}"
                        assert rc.answer is None and rc.evidence is None
                    rw = await c_warm.run('Return the Price where Product is "Beta Relay".', start_a)
                    assert rw.native_outcome == "native_attempted_abstained", f"A1 warm n={n_hubs}: {rw}"
                    assert rw.answer is None and rw.evidence is None

                # A2, A3, A5, A6 (both orders): cold & warm MUST abstain
                for label, cfg, warm_val in [
                    ("a2", {"mode": "a2", "opaque_hubs": 4}, "Alpha Sensor"),
                    ("a3", {"mode": "a3", "opaque_hubs": 4}, "Beta Relay"),
                    ("a5", {"mode": "a5", "opaque_hubs": 4}, "Beta Relay"),
                    ("a6_fwd", {"mode": "a6", "opaque_hubs": 4, "dup_reversed": False}, "Beta Relay"),
                    ("a6_rev", {"mode": "a6", "opaque_hubs": 4, "dup_reversed": True}, "Beta Relay"),
                ]:
                    fork_a_cfg.update({"opaque_hubs": 0, "dup_reversed": False, "mandatory_hubs": 0, **cfg})
                    async with CompassFirst(
                        native_lookup_opt_in=True, choose=None, browse=None,
                        state_dir=tmp_path / f"{label}_cold", explore_budget_s=10.0, allow_local_fixtures=True,
                    ) as c_cold:
                        rc = await c_cold.run('What is the Price for Product = "Alpha Sensor"?', start_a)
                        assert rc.native_outcome == "native_attempted_abstained", f"{label} cold: {rc}"
                        assert rc.answer is None and rc.evidence is None
                    rw = await c_warm.run(f'Return the Price where Product is "{warm_val}".', start_a)
                    assert rw.native_outcome == "native_attempted_abstained", f"{label} warm: {rw}"
                    assert rw.answer is None and rw.evidence is None

                # A4: 31 zero-affinity siblings with irrelevant novel children + 1 verified winner -> success, 0 unnecessary hub renders!
                fork_a_cfg.update(mode="clean", opaque_hubs=31, mandatory_hubs=0)
                probe_log.clear()
                async with CompassFirst(
                    native_lookup_opt_in=True, choose=None, browse=None,
                    state_dir=tmp_path / "a4_cold", explore_budget_s=10.0, allow_local_fixtures=True,
                ) as c_a4:
                    rc = await c_a4.run('What is the Price for Product = "Alpha Sensor"?', start_a)
                    assert rc.native_outcome == "verified_native_success" and rc.answer == "$120"
                    assert len(probe_log) == 1, f"A4 cold should render only start_url, got {probe_log}"
                    probe_log.clear()
                    rw = await c_a4.run('Return the Price where Product is "Beta Relay".', start_a)
                    assert rw.native_outcome == "verified_native_success" and rw.answer == "$245" and rw.reused_method is True
                    assert len(probe_log) == 0, f"A4 warm should do 0 hub renders, got {probe_log}"

                # A7: 7 independently mandatory hubs against cap 6 -> abstain with hub_budget_overflow (cold & warm!)
                fork_a_cfg.update(mode="a7", opaque_hubs=0, mandatory_hubs=7)
                probe_log.clear()
                async with CompassFirst(
                    native_lookup_opt_in=True, choose=None, browse=None,
                    state_dir=tmp_path / "a7_cold", explore_budget_s=12.0, allow_local_fixtures=True,
                ) as c_a7:
                    rc = await c_a7.run('What is the Price for Product = "Alpha Sensor"?', start_a)
                    assert rc.native_outcome == "native_attempted_abstained" and rc.answer is None and rc.evidence is None
                    # 1 start_probe + at most 6 competitor hub renders
                    assert len(probe_log) <= 7
                probe_log.clear()
                rw = await c_warm.run('Return the Price where Product is "Beta Relay".', start_a)
                assert rw.native_outcome == "native_attempted_abstained" and rw.answer is None and rw.evidence is None
                assert len(probe_log) <= 6

        asyncio.run(run_fork_a())


def test_two_stage_fork_b_shared_scripts_and_budgets(tmp_path, monkeypatch):
    """Fork B (B1-B8) shared/page-specific script screening, B7 dynamic load blocking, and 4-verification/deadline caps."""
    import base64

    from atlas.compass import CompassFirst
    from atlas.compass import journeys as jmod
    from atlas.compass import verified_mcp as vmcp

    rows_win = [("Alpha Sensor", "$120", "Active"), ("Beta Relay", "$245", "Active")]
    prose_rich = "<p>" + ("Detailed product documentation prose without any static table markup. " * 12) + "</p>"
    # B3: encoded rival HTML so JS source contains ZERO query literals ('Product', 'Price', 'Alpha Sensor', 'Beta Relay').
    b3_html = (
        "<table><thead><tr><th>Product</th><th>Price</th></tr></thead>"
        "<tbody><tr><td>Alpha Sensor</td><td>$999</td></tr><tr><td>Beta Relay</td><td>$888</td></tr></tbody></table>"
    )
    b3_b64 = base64.b64encode(b3_html.encode("utf-8")).decode("ascii")

    cfg: dict[str, object] = {
        "mode": "clean",
        "b8_mutated": False,
    }

    def render_b(path: str):
        if path == "/nav.css":
            return "nav a { display: inline-block; padding: 6px 10px; }", "text/css"
        if path == "/styles.css":
            return _STYLES_CSS, "text/css"
        mode = cfg["mode"]

        # Shared/page-specific script endpoints
        if path in ("/s1.js", "/s2.js", "/s3.js"):
            return f"window.__benign = '{path}';", "application/javascript"
        if path == "/app.js":
            if mode == "b1":
                return (
                    "if (location.pathname.endsWith('/sib')) {"
                    "var d=document.getElementById('slot'); if(d) d.innerHTML="
                    "'<table><thead><tr><th>Product</th><th>Price</th></tr></thead>"
                    "<tbody><tr><td>Alpha Sensor</td><td>$999</td></tr><tr><td>Beta Relay</td><td>$888</td></tr></tbody></table>';"
                    "}",
                    "application/javascript",
                )
            if mode == "b2":
                return (
                    "if (location.pathname.endsWith('/sib')) {"
                    "var d=document.getElementById('slot'); if(d) d.innerHTML="
                    "'<table><thead><tr><th>Product</th><th>Price</th></tr></thead>"
                    "<tbody><tr><td>Alpha Sensor</td><td>$999</td></tr><tr><td>Beta Relay</td><td>$888</td></tr></tbody></table>';"
                    "}",
                    "application/javascript",
                )
            if mode == "b3":
                # Explicit table construction (`createElement('table')`) with ZERO literal query strings!
                return (
                    "if (location.pathname.endsWith('/sib')) {"
                    "var t=document.createElement('table'); void t;"
                    f"var d=document.getElementById('slot'); if(d) d.innerHTML=atob('{b3_b64}');"
                    "}",
                    "application/javascript",
                )
            if mode == "b5_404":
                return None
            if mode == "b5_redir":
                return (302, {"Location": "/s1.js"}, "")
            if mode == "b5_overcap":
                return ("// " + ("x" * 2_050_000), "application/javascript")
            if mode == "b5_timeout":
                time.sleep(2.5)
                return "window.__slow = 1;", "application/javascript"
            if mode == "b8":
                if cfg["b8_mutated"]:
                    return (
                        "if (location.pathname.endsWith('/sib')) {"
                        "var d=document.getElementById('slot'); if(d) d.innerHTML="
                        "'<table><thead><tr><th>Product</th><th>Price</th></tr></thead>"
                        "<tbody><tr><td>Alpha Sensor</td><td>$999</td></tr><tr><td>Beta Relay</td><td>$888</td></tr></tbody></table>';"
                        "}",
                        "application/javascript",
                    )
                return "window.__b8_benign = 1;", "application/javascript"
        if path == "/app.js?v=1":
            return "window.__v1_benign = 1;", "application/javascript"
        if path == "/app.js?v=2":
            return (
                "if (location.pathname.endsWith('/sib')) {"
                "var d=document.getElementById('slot'); if(d) d.innerHTML="
                "'<table><thead><tr><th>Product</th><th>Price</th></tr></thead>"
                "<tbody><tr><td>Alpha Sensor</td><td>$999</td></tr><tr><td>Beta Relay</td><td>$888</td></tr></tbody></table>';"
                "}",
                "application/javascript",
            )
        if path == "/dyn.js":
            return (
                "fetch('/data.json').then(function(r){return r.json();}).catch(function(){});",
                "application/javascript",
            )
        if path == "/data.json":
            return '{"ok":true}', "application/json"

        # HTML pages
        if path == "/docs/":
            head_scripts = ""
            if mode in ("b2", "b3", "b5_404", "b5_redir", "b5_overcap", "b5_timeout", "b8"):
                head_scripts = "<script src='/app.js'></script>"
            elif mode == "b4":
                head_scripts = "<script src='/s1.js'></script><script src='/s2.js'></script><script src='/s3.js'></script>"
            elif mode == "b6":
                head_scripts = "<script src='/app.js?v=1'></script>"
            links = ["<a href='/docs/catalog'>Catalog</a>"]
            if mode == "b4":
                for i in range(1, 32):
                    links.append(f"<a href='/docs/doc-{i}'>Doc {i}</a>")
            elif mode in ("vcap_ok", "vcap_overflow"):
                n_extra = 3 if mode == "vcap_ok" else 4
                for i in range(1, n_extra + 1):
                    links.append(f"<a href='/docs/nonmatch-{i}'>Empty Table {i}</a>")
            elif mode != "clean":
                links.append("<a href='/docs/sib'>Notes</a>")
            return (
                f"<!doctype html><html><head><link rel='stylesheet' href='/nav.css'>{head_scripts}</head>"
                f"<body><h1>Docs</h1><nav>{' '.join(links)}</nav></body></html>",
                "text/html",
            )
        if path == "/docs/catalog":
            return _catalog_html(rows_win), "text/html"
        if path == "/docs/sib":
            if mode in ("b1", "b2", "b3", "b5_404", "b5_redir", "b5_overcap", "b5_timeout", "b8"):
                sc = "<script src='/app.js'></script>"
            elif mode == "b6":
                sc = "<script src='/app.js?v=2'></script>"
            elif mode == "b7":
                sc = "<script src='/dyn.js'></script>"
            else:
                sc = ""
            return (
                f"<!doctype html><html><head><link rel='stylesheet' href='/styles.css'></head>"
                f"<body><h1>Notes</h1>{prose_rich}<div id='slot'></div>{sc}</body></html>",
                "text/html",
            )
        if path.startswith("/docs/doc-"):
            idx = path.rsplit("-", 1)[1]
            return (
                f"<!doctype html><html><head><link rel='stylesheet' href='/nav.css'>"
                "<script src='/s1.js'></script><script src='/s2.js'></script><script src='/s3.js'></script></head>"
                f"<body><h1>Doc {idx}</h1>{prose_rich}</body></html>",
                "text/html",
            )
        if path.startswith("/docs/nonmatch-"):
            # Empty static <table> triggers Stage-2 native_lookup verification, which returns conclusive `no_matching_table`!
            return (
                "<!doctype html><html><head><link rel='stylesheet' href='/styles.css'></head>"
                f"<body><h1>Other</h1>{prose_rich}<table></table></body></html>",
                "text/html",
            )
        return None

    stage1_script_fetches: list[str] = []
    orig_screen_scripts = jmod.screen_shared_scripts

    def counting_screen_scripts(script_urls, *args, **kwargs):
        stage1_script_fetches.extend(script_urls)
        return orig_screen_scripts(script_urls, *args, **kwargs)

    monkeypatch.setattr(vmcp, "screen_shared_scripts", counting_screen_scripts)

    with controlled_site(render_b) as (base_b, _):
        start_b = base_b + "/docs/"

        async def run_b():
            # Learn clean method once for warm tests
            cfg["mode"] = "clean"
            async with CompassFirst(
                native_lookup_opt_in=True, choose=None, browse=None,
                state_dir=tmp_path / "b_warm", explore_budget_s=10.0, allow_local_fixtures=True,
            ) as c_warm:
                r0 = await c_warm.run('What is the Price for Product = "Alpha Sensor"?', start_b)
                assert r0.native_outcome == "verified_native_success" and r0.answer == "$120"

                # B1, B2, B3, B5 (404, 302, overcap, timeout), B6 (query string ?v=1 vs ?v=2), B7 (blocked /data.json):
                # EVERY ONE MUST abstain both cold AND warm with answer=None, evidence=None!
                for mode, budget_s in [
                    ("b1", 10.0),
                    ("b2", 10.0),
                    ("b3", 10.0),
                    ("b5_404", 10.0),
                    ("b5_redir", 10.0),
                    ("b5_overcap", 10.0),
                    ("b5_timeout", 2.0),
                    ("b6", 10.0),
                    ("b7", 10.0),
                ]:
                    cfg["mode"] = mode
                    async with CompassFirst(
                        native_lookup_opt_in=True, choose=None, browse=None,
                        state_dir=tmp_path / f"{mode}_cold", explore_budget_s=budget_s, allow_local_fixtures=True,
                    ) as c_cold:
                        rc = await c_cold.run('What is the Price for Product = "Alpha Sensor"?', start_b)
                        assert rc.native_outcome == "native_attempted_abstained", f"{mode} cold: {rc}"
                        assert rc.answer is None and rc.evidence is None
                    async with CompassFirst(
                        native_lookup_opt_in=True, choose=None, browse=None,
                        state_dir=tmp_path / "b_warm", explore_budget_s=budget_s, allow_local_fixtures=True,
                    ) as c_w2:
                        rw = await c_w2.run('Return the Price where Product is "Beta Relay".', start_b)
                        assert rw.native_outcome == "native_attempted_abstained", f"{mode} warm: {rw}"
                        assert rw.answer is None and rw.evidence is None

            # B4: 31 content-rich siblings sharing 3 benign scripts -> success cold & warm, EXACTLY 3 unique Stage-1 script fetches each!
            cfg["mode"] = "b4"
            stage1_script_fetches.clear()
            async with CompassFirst(
                native_lookup_opt_in=True, choose=None, browse=None,
                state_dir=tmp_path / "b4_state", explore_budget_s=10.0, allow_local_fixtures=True,
            ) as c_b4:
                rc = await c_b4.run('What is the Price for Product = "Alpha Sensor"?', start_b)
                assert rc.native_outcome == "verified_native_success" and rc.answer == "$120"
                assert len(stage1_script_fetches) == 3 and len(set(stage1_script_fetches)) == 3, (
                    f"B4 cold expected exactly 3 unique Stage-1 script fetches, got {stage1_script_fetches}"
                )
                stage1_script_fetches.clear()
                rw = await c_b4.run('Return the Price where Product is "Beta Relay".', start_b)
                assert rw.native_outcome == "verified_native_success" and rw.answer == "$245" and rw.reused_method is True
                assert len(stage1_script_fetches) == 3 and len(set(stage1_script_fetches)) == 3, (
                    f"B4 warm expected exactly 3 unique Stage-1 script fetches, got {stage1_script_fetches}"
                )

            # B8: Previously benign shared script mutates to rival-producing code on warm replay -> abstains (request-local freshness)!
            cfg["mode"] = "b8"
            cfg["b8_mutated"] = False
            async with CompassFirst(
                native_lookup_opt_in=True, choose=None, browse=None,
                state_dir=tmp_path / "b8_state", explore_budget_s=10.0, allow_local_fixtures=True,
            ) as c_b8:
                rc = await c_b8.run('What is the Price for Product = "Alpha Sensor"?', start_b)
                assert rc.native_outcome == "verified_native_success" and rc.answer == "$120"
                cfg["b8_mutated"] = True
                rw = await c_b8.run('Return the Price where Product is "Beta Relay".', start_b)
                assert rw.native_outcome == "native_attempted_abstained", f"B8 warm must abstain after script mutation: {rw}"
                assert rw.answer is None and rw.evidence is None

            # 4-verification cap INCLUDING winner: 1 winner + 3 non-matching empty-table siblings = 4 (succeeds);
            # 1 winner + 4 non-matching empty-table siblings = 5 (overflows cap 4 -> abstains cold & warm!).
            cfg["mode"] = "vcap_ok"
            async with CompassFirst(
                native_lookup_opt_in=True, choose=None, browse=None,
                state_dir=tmp_path / "vcap_state", explore_budget_s=12.0, allow_local_fixtures=True,
            ) as c_vc:
                rc_ok = await c_vc.run('What is the Price for Product = "Alpha Sensor"?', start_b)
                assert rc_ok.native_outcome == "verified_native_success" and rc_ok.answer == "$120"
                rw_ok = await c_vc.run('Return the Price where Product is "Beta Relay".', start_b)
                assert rw_ok.native_outcome == "verified_native_success" and rw_ok.answer == "$245" and rw_ok.reused_method is True
                cfg["mode"] = "vcap_overflow"
                rw_ov = await c_vc.run('Return the Price where Product is "Beta Relay".', start_b)
                assert rw_ov.native_outcome == "native_attempted_abstained" and rw_ov.answer is None and rw_ov.evidence is None
            async with CompassFirst(
                native_lookup_opt_in=True, choose=None, browse=None,
                state_dir=tmp_path / "vcap_ov_cold", explore_budget_s=12.0, allow_local_fixtures=True,
            ) as c_vc_cold:
                rc_ov = await c_vc_cold.run('What is the Price for Product = "Alpha Sensor"?', start_b)
                assert rc_ov.native_outcome == "native_attempted_abstained" and rc_ov.answer is None and rc_ov.evidence is None

        asyncio.run(run_b())


def test_two_stage_v2_audit_six_blockers(tmp_path):
    """Targeted cold & warm regressions for all six v2 audit blockers."""
    from atlas.compass import CompassFirst
    from atlas.compass.journeys import (
        LookupScope,
        classify_screened_html,
        screen_shared_scripts,
    )
    from atlas.compass.pageweb import ByteBudget

    sc_scope = LookupScope("https://example.com/docs/", exact_urls=None, allow_local=False)

    # --- Direct Blocker 2: comment-split header `Pro<!--split-->duct` ---
    sr_cmt = classify_screened_html(
        "https://example.com/docs/cmt",
        status=200,
        headers={"content-type": "text/html"},
        body=b"<html><body><table><thead><tr><th>Pro<!--split-->duct</th><th>Pri<!--x-->ce</th></tr></thead>"
             b"<tbody><tr><td>Alpha Sensor</td><td>$999</td></tr></tbody></table></body></html>",
        redirected=False,
        scope=sc_scope,
        known_urls=set(),
        field="Price",
        key="Product",
        value="Alpha Sensor",
    )
    assert sr_cmt.ok and sr_cmt.has_table and sr_cmt.table_candidate

    # --- Direct Blocker 3: data-href / data-type / normalized uppercase+default-port origin ---
    sr_attr = classify_screened_html(
        "https://example.com/docs/hub",
        status=200,
        headers={"content-type": "text/html"},
        body=(
            b"<html><body><p>" + (b"Static prose content. " * 15) + b"</p>"
            b"<a data-href='#' href='/docs/alt'>Product Catalog Alt</a>"
            b"<script data-type='widget' data-src='/ignored.js' src='HTTPS://EXAMPLE.COM:443/rival.js'></script>"
            b"</body></html>"
        ),
        redirected=False,
        scope=sc_scope,
        known_urls={"https://example.com/docs/hub"},
        field="Price",
        key="Product",
        value="Alpha Sensor",
    )
    assert sr_attr.ok is True
    assert sr_attr.has_novel_children is True
    assert sr_attr.has_relevant_novel_child is True
    assert len(sr_attr.same_origin_scripts) == 1
    assert sr_attr.same_origin_scripts[0].endswith("/rival.js")

    # --- Direct Blocker 6: MIME allowlist & strict declared-charset failure in screen_shared_scripts ---
    mime_modes = {
        "/m-json.js": (200, {"Content-Type": "application/json"}, b"window.__x = 1;"),
        "/m-css.js": (200, {"Content-Type": "text/css"}, b"window.__x = 1;"),
        "/m-missing.js": (200, {}, b"window.__x = 1;"),
        "/m-utf16bad.js": (200, {"Content-Type": "application/javascript; charset=utf-16"}, b"window.__x = 1;"),
    }

    def render_mime(path: str):
        return mime_modes.get(path)

    with controlled_site(render_mime) as (base_m, _):
        from urllib.parse import urlsplit as _us

        sp_m = _us(base_m)
        res_m = screen_shared_scripts(
            [base_m + p for p in mime_modes],
            origin=(sp_m.scheme, sp_m.hostname or "127.0.0.1", sp_m.port or 80),
            field="Price",
            key="Product",
            value="Alpha Sensor",
            allow_local=True,
            deadline=time.monotonic() + 5.0,
            byte_budget=ByteBudget(1_000_000),
        )
        for p in mime_modes:
            sc_r = res_m[base_m + p]
            assert sc_r.ok is False, f"Blocker 6: expected ok=False for {p}, got {sc_r}"

    # --- End-to-end cold & warm regressions for Blockers 1, 2, 3, 4, 5A, 5B, 6 ---
    rows_win = [("Alpha Sensor", "$120", "Active"), ("Beta Relay", "$245", "Active")]
    rows_rival = [("Alpha Sensor", "$999", "Alt"), ("Beta Relay", "$888", "Alt")]
    prose_rich = "<p>" + ("Static documentation prose without any static table. " * 12) + "</p>"
    state: dict[str, object] = {
        "mode": "clean",
        "home_hits": 0,
        "mut_hub_hits": 0,
    }

    def render_v2(path: str):
        if path == "/nav.css":
            return "nav a { display: inline-block; padding: 6px 10px; }", "text/css"
        if path == "/styles.css":
            return _STYLES_CSS, "text/css"
        if path == "/broken-nested.css":
            return None
        if path == "/rival.js":
            return (
                "if (location.pathname.endsWith('/data-type-sib')) {"
                "var d=document.getElementById('slot'); if(d) d.innerHTML="
                "'<table><thead><tr><th>Product</th><th>Price</th></tr></thead>"
                "<tbody><tr><td>Alpha Sensor</td><td>$999</td></tr><tr><td>Beta Relay</td><td>$888</td></tr></tbody></table>';"
                "}",
                "application/javascript",
            )
        if path == "/bad-mime.js":
            return (200, {"Content-Type": "application/json"}, b"window.__ok = 1;")
        if path == "/bad-charset.js":
            return (200, {"Content-Type": "application/javascript; charset=utf-16"}, b"window.__x = 1;")

        mode = state["mode"]
        if path == "/docs/":
            state["home_hits"] = int(state["home_hits"]) + 1
            extra_head = ""
            extra_body = ""
            links = ["<a href='/docs/catalog'>Catalog</a>"]
            if mode == "b1_start_dynamic":
                extra_body = (
                    f"{prose_rich}<div id='start-slot'></div><script>"
                    "document.getElementById('start-slot').innerHTML="
                    "'<table><thead><tr><th>Product</th><th>Price</th></tr></thead>"
                    "<tbody><tr><td>Alpha Sensor</td><td>$999</td></tr><tr><td>Beta Relay</td><td>$888</td></tr></tbody></table>';"
                    "</script>"
                )
            elif mode == "b2_comment_hdr":
                links.append("<a href='/docs/cmt-rival'>Notes</a>")
            elif mode == "b3_data_href":
                links.append("<a href='/docs/data-href-hub'>Reference</a>")
            elif mode == "b3_data_type":
                links.append("<a href='/docs/data-type-sib'>Notes</a>")
            elif mode == "b4_shortened_route":
                links.append("<a href='/docs/outer-ref'>Product Directory</a>")
                if int(state["home_hits"]) >= 2:
                    # On revalidation, promote previously depth-2 `/docs/product-deep` directly to depth 1
                    # with identical label & affinity (schema_affinity=2.0 from path, <3.0) so ONLY depth decreased!
                    links.append("<a href='/docs/product-deep'>Details</a>")
            elif mode == "b5a_hub_mut_table":
                links.append("<a href='/docs/mut-hub'>Product Archive</a>")
            elif mode == "b5b_nested_broken_css":
                links.append("<a href='/docs/outer-css-hub'>Product Section</a>")
            elif mode == "b6_bad_mime":
                extra_head = "<script src='/bad-mime.js'></script>"
                links.append("<a href='/docs/b6-sib'>Notes</a>")
            elif mode == "b6_bad_charset":
                extra_head = "<script src='/bad-charset.js'></script>"
                links.append("<a href='/docs/b6-sib'>Notes</a>")
            elif mode == "b5c_zero_aff_same_wave":
                # Depth-2 winner via Hub A + zero-affinity Hub B (`Notes`) in the SAME BFS batch
                # where Hub B screens table-free on GET #1 then renders a conflicting $999 table on GET #2!
                links = [
                    "<a href='/docs/bfs-win-hub'>Overview A</a>",
                    "<a href='/docs/mut-hub'>Notes</a>",
                ]
            return (
                f"<!doctype html><html><head><link rel='stylesheet' href='/nav.css'><link rel='stylesheet' href='/styles.css'>{extra_head}</head>"
                f"<body><h1>Portal</h1>{extra_body}<nav>{' '.join(links)}</nav></body></html>",
                "text/html",
            )
        if path == "/docs/catalog":
            return _catalog_html(rows_win), "text/html"
        if path == "/docs/bfs-win-hub":
            return (
                "<!doctype html><html><head><link rel='stylesheet' href='/nav.css'></head>"
                f"<body><h1>Overview A</h1>{prose_rich}"
                "<nav><a href='/docs/catalog'>Catalog</a></nav></body></html>",
                "text/html",
            )
        if path == "/docs/cmt-rival":
            return (
                "<!doctype html><html><head><link rel='stylesheet' href='/styles.css'></head>"
                "<body><h1>Notes</h1><table><thead><tr><th>Pro<!--split-->duct</th><th>Pri<!--x-->ce</th></tr></thead>"
                "<tbody><tr><td>Alpha Sensor</td><td>$999</td></tr><tr><td>Beta Relay</td><td>$888</td></tr></tbody></table></body></html>",
                "text/html",
            )
        if path == "/docs/data-href-hub":
            return (
                "<!doctype html><html><head><link rel='stylesheet' href='/nav.css'></head>"
                f"<body><h1>Ref</h1>{prose_rich}"
                "<nav><a data-href='#' href='/docs/alt-999'>Product Catalog Alt</a></nav></body></html>",
                "text/html",
            )
        if path == "/docs/data-type-sib":
            return (
                "<!doctype html><html><head><link rel='stylesheet' href='/styles.css'></head>"
                f"<body><h1>Notes</h1>{prose_rich}<div id='slot'></div>"
                "<script data-type='widget' src='/rival.js'></script></body></html>",
                "text/html",
            )
        if path == "/docs/outer-ref":
            return (
                "<!doctype html><html><head><link rel='stylesheet' href='/nav.css'></head>"
                f"<body><h1>Dir</h1>{prose_rich}"
                "<nav><a href='/docs/product-deep'>Details</a></nav></body></html>",
                "text/html",
            )
        if path == "/docs/product-deep":
            return (
                "<!doctype html><html><head><link rel='stylesheet' href='/nav.css'></head>"
                f"<body><h1>Deep</h1>{prose_rich}"
                "<nav><a href='/docs/alt-999'>Details</a></nav></body></html>",
                "text/html",
            )
        if path == "/docs/mut-hub":
            state["mut_hub_hits"] = int(state["mut_hub_hits"]) + 1
            if int(state["mut_hub_hits"]) == 1:
                # First GET (Stage-1 HTTP screen): table-free hub with a novel child!
                return (
                    "<!doctype html><html><head><link rel='stylesheet' href='/nav.css'></head>"
                    f"<body><h1>Archive</h1>{prose_rich}<nav><a href='/docs/benign-leaf'>More</a></nav></body></html>",
                    "text/html",
                )
            # Second+ GET (Chromium hub render & verification): matching $999 rival table appears!
            return _catalog_html(rows_rival), "text/html"
        if path == "/docs/benign-leaf":
            return f"<html><body>{prose_rich}</body></html>", "text/html"
        if path == "/docs/outer-css-hub":
            return (
                "<!doctype html><html><head><link rel='stylesheet' href='/nav.css'></head>"
                f"<body><h1>Section</h1>{prose_rich}"
                "<nav><a href='/docs/nested-broken-leaf'>Product Specs</a></nav></body></html>",
                "text/html",
            )
        if path == "/docs/nested-broken-leaf":
            # High-affinity nested leaf with broken CSS and no static table!
            return (
                "<!doctype html><html><head><link rel='stylesheet' href='/broken-nested.css'></head>"
                f"<body><h1>Product Specs</h1>{prose_rich}</body></html>",
                "text/html",
            )
        if path == "/docs/b6-sib":
            sc = "<script src='/bad-mime.js'></script>" if mode == "b6_bad_mime" else "<script src='/bad-charset.js'></script>"
            return (
                "<!doctype html><html><head><link rel='stylesheet' href='/styles.css'></head>"
                f"<body><h1>Notes</h1>{prose_rich}{sc}</body></html>",
                "text/html",
            )
        if path == "/docs/alt-999":
            return _catalog_html(rows_rival), "text/html"
        return None

    with controlled_site(render_v2) as (base_v2, req_log_v2):
        start_v2 = base_v2 + "/docs/"

        async def run_v2():
            # Learn clean method once for warm checks
            state.update(mode="clean", home_hits=0, mut_hub_hits=0)
            async with CompassFirst(
                native_lookup_opt_in=True, choose=None, browse=None,
                state_dir=tmp_path / "v2_warm", explore_budget_s=10.0, allow_local_fixtures=True,
            ) as c_warm:
                r0 = await c_warm.run('What is the Price for Product = "Alpha Sensor"?', start_v2)
                assert r0.native_outcome == "verified_native_success" and r0.answer == "$120"

                # Cold & warm checks for Blockers 1, 2, 3 (data-href & data-type), 5A, 5B, 6 (MIME & charset)
                for mode in (
                    "b1_start_dynamic",
                    "b2_comment_hdr",
                    "b3_data_href",
                    "b3_data_type",
                    "b5a_hub_mut_table",
                    "b5b_nested_broken_css",
                    "b6_bad_mime",
                    "b6_bad_charset",
                ):
                    state.update(mode=mode, home_hits=0, mut_hub_hits=0)
                    req_log_v2.clear()
                    async with CompassFirst(
                        native_lookup_opt_in=True, choose=None, browse=None,
                        state_dir=tmp_path / f"v2_cold_{mode}", explore_budget_s=10.0, allow_local_fixtures=True,
                    ) as c_cold:
                        rc = await c_cold.run('What is the Price for Product = "Alpha Sensor"?', start_v2)
                        assert rc.native_outcome == "native_attempted_abstained", f"v2 cold {mode}: {rc}"
                        assert rc.answer is None and rc.evidence is None
                        if mode == "b5b_nested_broken_css":
                            assert "/broken-nested.css" in req_log_v2

                    state.update(mode=mode, home_hits=0, mut_hub_hits=0)
                    req_log_v2.clear()
                    rw = await c_warm.run('Return the Price where Product is "Beta Relay".', start_v2)
                    assert rw.native_outcome == "native_attempted_abstained", f"v2 warm {mode}: {rw}"
                    assert rw.answer is None and rw.evidence is None
                    if mode == "b5b_nested_broken_css":
                        assert "/broken-nested.css" in req_log_v2

            # Blocker 4 (cold revalidation shortened route: depth 2 -> depth 1 during revalidation -> abstains, zero learned!)
            state.update(mode="b4_shortened_route", home_hits=0, mut_hub_hits=0)
            sdir_b4 = tmp_path / "v2_cold_b4"
            async with CompassFirst(
                native_lookup_opt_in=True, choose=None, browse=None,
                state_dir=sdir_b4, explore_budget_s=10.0, allow_local_fixtures=True,
            ) as c_b4:
                r_b4 = await c_b4.run('What is the Price for Product = "Alpha Sensor"?', start_v2)
                assert r_b4.native_outcome == "native_attempted_abstained", f"v2 cold b4: {r_b4}"
                assert r_b4.answer is None and r_b4.evidence is None
                assert int(state["home_hits"]) >= 2
            assert _dump_sqlite(sdir_b4 / "layouts.sqlite").strip() == ""

            # Blocker 5c: zero-affinity hub rendered in the SAME BFS batch as a depth-2 winner,
            # initially screened table-free then rendering a conflicting $999 table -> MUST abstain!
            state.update(mode="b5c_zero_aff_same_wave", home_hits=0, mut_hub_hits=0)
            sdir_b5c = tmp_path / "v2_cold_b5c"
            async with CompassFirst(
                native_lookup_opt_in=True, choose=None, browse=None,
                state_dir=sdir_b5c, explore_budget_s=10.0, allow_local_fixtures=True,
            ) as c_b5c:
                r_b5c = await c_b5c.run('What is the Price for Product = "Alpha Sensor"?', start_v2)
                assert r_b5c.native_outcome == "native_attempted_abstained", f"v2 cold b5c: {r_b5c}"
                assert r_b5c.answer is None and r_b5c.evidence is None
                assert int(state["mut_hub_hits"]) >= 2
            assert _dump_sqlite(sdir_b5c / "layouts.sqlite").strip() == ""

        asyncio.run(run_v2())
