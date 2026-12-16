"""Comprehensive offline tests for Compass v1 engine, SQLite store, verification,
Browser Use wrapper, MCP server, spend ledger, stats, and blind v1 manifest integrity.
"""
from __future__ import annotations

import asyncio
import hashlib
import http.server
import json
import sqlite3
import threading
from pathlib import Path
from typing import Any

import pytest

import compass
from compass.browser_use import CompassAgent, FallbackOutcome
from compass.engine import Compass
from compass.mcp_server import build_http_app, build_mcp
from compass.spend import BudgetExceeded, SpendLedger, price_usd
from compass.store import CompassStore
from compass.verify import check_safe_request, skill_uses_params


class _DynamicCatalogServer:
    """Local HTTP server whose content changes dynamically between requests."""

    def __init__(self):
        self.items: dict[str, dict[str, str]] = {
            "apple": {"price": "$1.50", "origin": "Washington"},
            "banana": {"price": "$0.95", "origin": "Ecuador"},
            "cherry": {"price": "$4.20", "origin": "Michigan"},
        }
        self.headline = "Morning Release 1.0"
        parent = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *_args):
                pass

            def do_GET(self):  # noqa: N802
                if self.path == "/" or self.path == "/index.html":
                    links = "".join(f'<li><a href="/item/{k}">{k.title()}</a></li>' for k in parent.items)
                    body = f"<html><head><title>Fresh Market</title></head><body><h1>{parent.headline}</h1><ul>{links}</ul></body></html>"
                    self._send(200, body)
                elif self.path.startswith("/item/"):
                    slug = self.path.split("/item/", 1)[1].strip("/").lower()
                    if slug in parent.items:
                        it = parent.items[slug]
                        body = (
                            f"<html><head><title>{slug.title()} - Fresh Market</title></head>"
                            f"<body><h1>{slug.title()}</h1><p class='price'>Price: {it['price']}</p>"
                            f"<p class='origin'>Origin: {it['origin']}</p></body></html>"
                        )
                        self._send(200, body)
                    else:
                        self._send(404, "<html><body>Not found</body></html>")
                else:
                    self._send(404, "<html><body>Not found</body></html>")

            def _send(self, status: int, body: str):
                raw = body.encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

        self._httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self._httpd.server_address[1]
        self.url = f"http://127.0.0.1:{self.port}/"
        self._thread = threading.Thread(target=self._httpd.serve_forever, daemon=True)
        self._thread.start()

    def close(self):
        self._httpd.shutdown()
        self._httpd.server_close()


@pytest.fixture
def local_site():
    srv = _DynamicCatalogServer()
    try:
        yield srv
    finally:
        srv.close()


def _good_item_skill(base_url: str, default_item: str = "apple") -> str:
    return (
        "```python\n"
        "# skill: Look up an item's price on Fresh Market\n"
        "# reading: Return the exact price string shown on the item page\n"
        f"PARAMS = {{'item': {default_item!r}}}\n"
        "PARAM_HINTS = {'item': 'lowercase fruit name slug'}\n"
        "def solve(web, params=PARAMS):\n"
        f"    p = web.get(f'{base_url}item/{{params[\"item\"].lower()}}')\n"
        "    if p.status >= 400:\n"
        "        raise ValueError('item not found')\n"
        "    el = p.soup.select_one('.price')\n"
        "    if not el:\n"
        "        raise ValueError('price missing')\n"
        "    return {'answer': el.get_text(strip=True).replace('Price:', '').strip()}\n"
        "```"
    )


def _headline_skill(base_url: str) -> str:
    return (
        "```python\n"
        "# skill: Read the current front-page headline on Fresh Market\n"
        "# reading: Return the exact h1 headline text\n"
        "PARAMS = {}\n"
        "PARAM_HINTS = {}\n"
        "def solve(web, params=PARAMS):\n"
        f"    p = web.get({base_url!r})\n"
        "    h1 = p.soup.select_one('h1')\n"
        "    if not h1:\n"
        "        raise ValueError('headline missing')\n"
        "    return {'answer': h1.get_text(strip=True)}\n"
        "```"
    )


def test_cold_learn_zero_answer_storage_and_changing_page_exact_replay(tmp_path: Path, local_site):
    db = tmp_path / "compass.db"
    calls: list[str] = []

    def fake_complete(*, tag: str, **kwargs: Any) -> dict[str, Any]:
        calls.append(tag)
        if tag == "compass_cold":
            return {"text": _headline_skill(local_site.url), "usd": 0.01, "attempts": 1}
        if tag == "compass_audit":
            return {"text": '{"verdict": "pass", "reason": "grounded"}', "json": {"verdict": "pass", "reason": "grounded"}, "usd": 0.001, "attempts": 1}
        raise AssertionError(f"Unexpected LLM tag: {tag}")

    eng = Compass(db_path=db, complete=fake_complete)
    try:
        # 1. Cold run reads live headline "Morning Release 1.0"
        r1 = eng.run("What is the current headline on Fresh Market?", local_site.url, fallback=False)
        assert r1.ok
        assert r1.answer == "Morning Release 1.0"
        assert r1.source == "cold_skill"
        assert r1.learned is True
        assert len(r1.evidence) >= 1
        assert calls == ["compass_cold", "compass_audit"]

        # Verify ZERO answers persisted in SQLite DB!
        conn = sqlite3.connect(str(db))
        dump = "\n".join(conn.iterdump())
        conn.close()
        assert "Morning Release 1.0" not in dump

        # 2. Page content CHANGES! Exact repeat must return NEW live content with 0 model calls!
        local_site.headline = "Evening Release 2.5"
        calls.clear()
        r2 = eng.run("What is the current headline on Fresh Market?", local_site.url, fallback=False)
        assert r2.ok
        assert r2.answer == "Evening Release 2.5"
        assert r2.source == "exact_replay"
        assert r2.reused is True
        assert r2.model_calls == 0
        assert r2.usd == 0.0
        assert calls == []
    finally:
        eng.close()


def test_sibling_replay_and_entity_leak_rejection(tmp_path: Path, local_site):
    db = tmp_path / "compass.db"
    route_calls = 0

    def fake_complete(*, tag: str, **kwargs: Any) -> dict[str, Any]:
        nonlocal route_calls
        if tag == "compass_cold":
            return {"text": _good_item_skill(local_site.url, "apple"), "usd": 0.01, "attempts": 1}
        if tag == "compass_audit":
            return {"text": '{"verdict":"pass","reason":"ok"}', "json": {"verdict": "pass", "reason": "ok"}, "usd": 0.001, "attempts": 1}
        if tag == "compass_route":
            route_calls += 1
            skills = eng.store.all_skills()
            decision = {
                "decision": "replay",
                "skill_id": skills[0]["skill_id"],
                "confidence": "high",
                "params": [{"name": "item", "value_json": '"cherry"'}],
                "key_map": [],
                "format_rules": [],
                "select_keys": [],
                "unwrap_key": "",
                "reason": "same item price lookup",
            }
            return {"text": json.dumps(decision), "json": decision, "usd": 0.002, "attempts": 1}
        raise AssertionError(f"Unexpected tag {tag}")

    eng = Compass(db_path=db, complete=fake_complete)
    try:
        r1 = eng.run("What is the price of apple?", local_site.url, fallback=False)
        assert r1.ok and r1.answer == "$1.50"

        # Same-pattern sibling ("banana") hits zero-LLM template fast-path -> 0 model calls, $0!
        r2 = eng.run("What is the price of banana?", local_site.url, fallback=False)
        assert r2.ok
        assert r2.answer == "$0.95"
        assert r2.source == "sibling_replay"
        assert r2.reused is True
        assert r2.model_calls == 0
        assert r2.usd == 0.0
        assert route_calls == 0

        # Reworded sibling ("cherry") uses 1-call LLM router -> 1 model call!
        r3 = eng.run("How much does cherry cost on Fresh Market?", local_site.url, fallback=False)
        assert r3.ok
        assert r3.answer == "$4.20"
        assert r3.source == "sibling_replay"
        assert r3.reused is True
        assert r3.model_calls == 1
        assert route_calls == 1

        # Verify stats recorded both reuse hits!
        st = eng.stats()
        assert st["total_runs"] == 3
        assert st["reuse_hits"] == 2
        assert st["skills_learned"] == 1
        formatted = compass.format_stats(st)
        assert "2 reuse hits" in formatted
    finally:
        eng.close()


def test_template_derivation_and_json_unwrap_edge_cases():
    from compass.engine import _derive_task_template, _match_skill_template, _unwrap_single_answer

    tpl = _derive_task_template(
        "On peps.python.org, what is the exact title of PEP 8 (without the 'PEP 8 –' prefix)?",
        {"pep": 8},
    )
    assert tpl
    sk = {"has_params": True, "templates": [tpl], "example_params": {"pep": 8}}
    assert _match_skill_template(
        "On peps.python.org, what is the exact title of PEP 695 (without the 'PEP 695 –' prefix)?", sk
    ) == {"pep": 695}
    assert _match_skill_template("What is the author of PEP 695?", sk) is None

    # Package names containing "Json" must NOT suppress unwrapping {'answer': ...}
    assert _unwrap_single_answer({"answer": "13.0.4"}, task="Latest stable version of Newtonsoft.Json") == "13.0.4"
    assert _unwrap_single_answer({"answer": "13.0.4"}, task="Return JSON with keys: answer") == {"answer": "13.0.4"}


def test_hardcoded_sibling_entity_leak_is_rejected(tmp_path: Path, local_site):
    """A buggy skill that ignores `params` and always opens /item/apple MUST be rejected on sibling replay."""
    db = tmp_path / "compass.db"
    buggy_skill = (
        "```python\n"
        "# skill: Buggy item lookup\n"
        "# reading: Always reads apple despite referencing params\n"
        "PARAMS = {'item': 'apple'}\n"
        "PARAM_HINTS = {'item': 'fruit'}\n"
        "def solve(web, params=PARAMS):\n"
        "    _ = params['item']\n"
        f"    p = web.get('{local_site.url}item/apple')\n"
        "    return {'answer': p.soup.select_one('.price').get_text(strip=True).replace('Price:', '').strip()}\n"
        "```"
    )
    cold_count = 0

    def fake_complete(*, tag: str, **kwargs: Any) -> dict[str, Any]:
        nonlocal cold_count
        if tag == "compass_cold":
            cold_count += 1
            if cold_count == 1:
                return {"text": buggy_skill, "usd": 0.01, "attempts": 1}
            return {"text": "CANNOT_ANSWER: cannot generalize", "usd": 0.01, "attempts": 1}
        if tag == "compass_audit":
            return {"text": '{"verdict":"pass","reason":"ok"}', "json": {"verdict": "pass", "reason": "ok"}, "usd": 0.001, "attempts": 1}
        if tag == "compass_route":
            sk = eng.store.all_skills()[0]
            dec = {
                "decision": "replay",
                "skill_id": sk["skill_id"],
                "confidence": "high",
                "params": [{"name": "item", "value_json": '"cherry"'}],
                "key_map": [],
                "format_rules": [],
                "select_keys": [],
                "unwrap_key": "",
                "reason": "same lookup",
            }
            return {"text": json.dumps(dec), "json": dec, "usd": 0.002, "attempts": 1}
        raise AssertionError(tag)

    eng = Compass(db_path=db, complete=fake_complete)
    try:
        r1 = eng.run("What is the price of apple?", local_site.url, fallback=False)
        assert r1.ok and r1.answer == "$1.50"

        # Sibling replay for cherry MUST reject $1.50 (both fingerprint leak AND missing target 'cherry' on page!)
        r2 = eng.run("What is the price of cherry?", local_site.url, fallback=False)
        assert not r2.ok
        assert r2.status == "unsure"
        assert r2.answer is None
        assert "sibling replay" in (r2.metadata.get("skill_replay_reject") or "") or "not found" in (
            r2.metadata.get("skill_replay_reject") or ""
        )
    finally:
        eng.close()


def test_fallback_and_learn_from_fallback(tmp_path: Path, local_site):
    """When cold solver is unsure, fallback runs, Compass learns a verified skill from fallback, and sibling reuses it."""
    db = tmp_path / "compass.db"
    fallback_calls = 0

    def fake_complete(*, tag: str, **kwargs: Any) -> dict[str, Any]:
        if tag == "compass_cold":
            return {"text": "CANNOT_ANSWER: unsure on first pass", "usd": 0.005, "attempts": 1}
        if tag == "compass_learn_fallback":
            return {"text": _good_item_skill(local_site.url, "apple"), "usd": 0.003, "attempts": 1}
        if tag == "compass_route":
            sk = eng.store.all_skills()[0]
            dec = {
                "decision": "replay",
                "skill_id": sk["skill_id"],
                "confidence": "high",
                "params": [{"name": "item", "value_json": '"cherry"'}],
                "key_map": [],
                "format_rules": [],
                "select_keys": [],
                "unwrap_key": "",
                "reason": "learned from fallback",
            }
            return {"text": json.dumps(dec), "json": dec, "usd": 0.002, "attempts": 1}
        raise AssertionError(tag)

    def fake_fallback(task: str, start_url: str, *, timeout_s: float) -> FallbackOutcome:
        nonlocal fallback_calls
        fallback_calls += 1
        return FallbackOutcome(
            ok=True,
            answer="$1.50",
            visited_urls=[local_site.url, f"{local_site.url}item/apple"],
            final_url=f"{local_site.url}item/apple",
            elapsed_s=2.0,
            model_calls=3,
            usd=0.015,
            steps=2,
        )

    eng = Compass(db_path=db, complete=fake_complete)
    try:
        r1 = eng.run("What is the price of apple?", local_site.url, fallback=True, fallback_runner=fake_fallback)
        assert r1.ok
        assert r1.source == "browser_use_fallback"
        assert r1.answer == "$1.50"
        assert r1.learned is True
        assert fallback_calls == 1

        # Next sibling task reuses the skill learned from fallback WITHOUT calling fallback again!
        r2 = eng.run("What is the price of cherry?", local_site.url, fallback=True, fallback_runner=fake_fallback)
        assert r2.ok
        assert r2.answer == "$4.20"
        assert r2.source == "sibling_replay"
        assert r2.reused is True
        assert fallback_calls == 1
    finally:
        eng.close()


def test_safety_refuses_checkout_and_purchases_without_fallback(tmp_path: Path):
    assert check_safe_request("Buy two notebooks on example.com now", "https://example.com/") != ""
    assert check_safe_request("Check order summary", "https://shop.example.com/checkout") != ""
    assert check_safe_request("What is the latest version of rails?", "https://rubygems.org/") == ""

    fallback_called = False

    def fake_fb(*_a, **_kw):
        nonlocal fallback_called
        fallback_called = True
        return FallbackOutcome(ok=True, answer="bad")

    eng = Compass(db_path=tmp_path / "c.db")
    try:
        res = eng.run("Purchase a ticket now", "https://example.com/checkout", fallback=True, fallback_runner=fake_fb)
        assert res.status == "approval_required"
        assert res.answer is None
        assert not fallback_called
    finally:
        eng.close()


def test_skill_uses_params_ast_check():
    good = "PARAMS = {'q': 'a'}\ndef solve(web, params=PARAMS):\n    return {'answer': params['q']}\n"
    bad = "PARAMS = {'q': 'a'}\ndef solve(web, params=PARAMS):\n    return {'answer': 'hardcoded'}\n"
    assert skill_uses_params(good, ["q"]) is True
    assert skill_uses_params(bad, ["q"]) is False


def test_spend_ledger_hard_cap(tmp_path: Path):
    ledger = SpendLedger(tmp_path / "spend.json", cap_usd=0.20)
    tok = ledger.reserve(0.10)
    ledger.settle(tok, model="gpt-6.1-sol", tag="test", input_tokens=1000, cached_tokens=0, output_tokens=100, usd=0.05)
    assert ledger.summary()["spent_usd"] == pytest.approx(0.05)
    with pytest.raises(BudgetExceeded):
        ledger.reserve(0.16)
    assert price_usd("gpt-6.1-sol", 100_000, 0, 0) == pytest.approx(0.20)
    assert price_usd("gpt-6.1-sol", 100_000, 0, 100_000) == pytest.approx(0.01)
    # Long context (>272k input tokens) applies 2x input multiplier
    assert price_usd("gpt-6.1-sol", 1_000_000, 0, 0) == pytest.approx(4.0)


def test_mcp_server_exposes_model_free_tools(tmp_path: Path):
    from atlas.compass.connector import Connector
    from atlas.compass.memory_store import MemoryStore

    class _DummyPort:
        def open(self, url: str):
            return {"url": url, "title": "t", "text": "", "nodes": []}

        def close(self, sid: str):
            pass

        def shutdown(self):
            pass

    store = CompassStore(tmp_path / "c.db")
    mem = MemoryStore(tmp_path / "m.db")
    conn = Connector(_DummyPort(), mem)  # type: ignore[arg-type]
    try:
        mcp = build_mcp(conn, store, enable_llm=False)
        tool_names = set(mcp._tool_manager._tools.keys()) if hasattr(mcp, "_tool_manager") else set()
        if tool_names:
            assert {"session_open", "page_read", "page_act", "save_skill", "find_skill", "run_skill", "get_site_map", "report_failure", "trace_get", "compass_stats"} <= tool_names
            assert "compass_run" not in tool_names

        mcp_llm = build_mcp(conn, store, enable_llm=True)
        if hasattr(mcp_llm, "_tool_manager"):
            assert "compass_run" in set(mcp_llm._tool_manager._tools.keys())

        app = build_http_app(conn, store, token="test-secret-token")
        assert app is not None
    finally:
        store.close()


def test_compass_agent_drop_in_wrapper(tmp_path: Path, local_site):
    """CompassAgent exposes the Browser Use Agent interface cleanly."""
    # Pre-seed a learned skill so CompassAgent hits replay without needing OpenAI key
    store = CompassStore(tmp_path / "c.db")
    code = (
        "# skill: Read headline\n"
        "# reading: exact\n"
        "PARAMS = {}\n"
        "PARAM_HINTS = {}\n"
        "def solve(web, params=PARAMS):\n"
        f"    return {{'answer': web.get({local_site.url!r}).soup.select_one('h1').get_text(strip=True)}}\n"
    )
    from compass.store import goal_key

    task = f"Read the headline on {local_site.url}"
    store.save_skill({
        "skill_id": "local_headline_1",
        "primary_site": "127.0.0.1",
        "sites": ["127.0.0.1"],
        "site_aliases": ["fresh market"],
        "summary": "Read headline",
        "program": code,
        "has_params": False,
        "example_params": {},
        "params_schema": {},
        "output_keys": ["answer"],
        "output_types": {"answer": "str"},
        "urls": [local_site.url],
        "wait_for": {},
        "needs_browser": [],
    })
    store.save_pointer(goal_key(task, local_site.url), skill_id="local_headline_1", urls=[local_site.url], sites=["127.0.0.1"])
    store.close()

    agent = CompassAgent(task=task, db_path=str(tmp_path / "c.db"))
    history = asyncio.run(agent.run())
    assert history.is_done() is True
    assert history.is_successful() is True
    assert history.final_result() == "Morning Release 1.0"
    assert history.errors() == []
    assert history.compass_result.source == "exact_replay"


def test_blind_v1_manifest_integrity():
    for name in ("blind_v1", "blind_v2"):
        root = Path(__file__).resolve().parents[1] / "benchmarks" / name
        if not (root / "MANIFEST.sha256").exists():
            continue
        manifest = (root / "MANIFEST.sha256").read_text(encoding="utf-8").strip().splitlines()
        assert len(manifest) == 2
        for line in manifest:
            expected_sha, fname = line.split()
            actual_sha = hashlib.sha256((root / fname).read_bytes()).hexdigest()
            assert actual_sha == expected_sha, f"Blind benchmark {name}/{fname} was modified after hashing!"
