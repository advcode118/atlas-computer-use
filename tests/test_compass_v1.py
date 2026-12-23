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
        assert calls == ["compass_quick", "compass_cold", "compass_audit"]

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
        if tag == "compass_learn":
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
        eng.wait_learning()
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
            return "sess-1"

        def snapshot(self, sid: str):
            return {"url": "https://example.com/", "title": "Example", "text": "Hello", "nodes": []}

        def sweep(self, ttl_s: float):
            return []

        def close(self, sid: str):
            pass

        def close_all(self):
            pass

    store = CompassStore(tmp_path / "c.db")
    mem = MemoryStore(tmp_path / "m.db")
    conn = Connector(mem, _DummyPort())  # type: ignore[arg-type]
    try:
        mcp = build_mcp(conn, store, enable_llm=False, lookup_tools=True)
        tool_names = set(mcp._tool_manager._tools.keys()) if hasattr(mcp, "_tool_manager") else set()
        if tool_names:
            assert {"session_open", "page_read", "page_act", "save_skill", "find_skill", "run_skill", "get_site_map", "report_failure", "trace_get", "compass_stats", "act_start", "act_step", "act_done", "act_close"} <= tool_names
            assert "compass_run" not in tool_names and "compass_act" not in tool_names

        mcp_llm = build_mcp(conn, store, enable_llm=True)
        if hasattr(mcp_llm, "_tool_manager"):
            assert {"compass_run", "compass_act"} <= set(mcp_llm._tool_manager._tools.keys())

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


# ---- Adversarial review regression tests (C1-C4, H1-H9, M2-M3) ------------------------------------------------

def test_c1_skill_id_no_collision_on_same_summary(tmp_path: Path, local_site):
    """C1: Two distinct programs with identical summary must NEVER collide or overwrite each other."""
    db = tmp_path / "c1.db"
    prog_a = (
        "```python\n# skill: Read the current price shown on the page\nPARAMS = {}\nPARAM_HINTS = {}\n"
        f"def solve(web, params=PARAMS):\n    return {{'answer': web.get('{local_site.url}item/apple').soup.select_one('.price').get_text(strip=True)}}\n```"
    )
    prog_b = (
        "```python\n# skill: Read the current price shown on the page\nPARAMS = {}\nPARAM_HINTS = {}\n"
        f"def solve(web, params=PARAMS):\n    return {{'answer': web.get('{local_site.url}item/banana').soup.select_one('.price').get_text(strip=True)}}\n```"
    )
    cold_i = 0

    def fake(*, tag: str, **kwargs: Any):
        nonlocal cold_i
        if tag == "compass_cold":
            cold_i += 1
            return {"text": prog_a if cold_i == 1 else prog_b, "usd": 0.01, "attempts": 1}
        if tag == "compass_audit":
            return {"text": '{"verdict":"pass","reason":"ok"}', "json": {"verdict": "pass", "reason": "ok"}, "usd": 0.001, "attempts": 1}
        return {"text": '{"decision":"cold","skill_id":"","confidence":"low","params":[],"key_map":[],"format_rules":[],"select_keys":[],"unwrap_key":"","reason":"diff"}',
                "json": {"decision": "cold", "skill_id": "", "confidence": "low", "params": [], "key_map": [], "format_rules": [], "select_keys": [], "unwrap_key": "", "reason": "diff"},
                "usd": 0.001, "attempts": 1}

    eng = Compass(db_path=db, complete=fake)
    try:
        ra = eng.run("Read page A", f"{local_site.url}item/apple", fallback=False)
        rb = eng.run("Read page B", f"{local_site.url}item/banana", fallback=False)
        assert ra.ok and "$1.50" in str(ra.answer)
        assert rb.ok and "$0.95" in str(rb.answer)
        assert ra.skill_id != rb.skill_id
        ra2 = eng.run("Read page A", f"{local_site.url}item/apple", fallback=False)
        assert ra2.ok and ra2.source == "exact_replay" and "$1.50" in str(ra2.answer)
    finally:
        eng.close()


def test_c2_template_replay_respects_start_url():
    """C2: Template learned on /us/ must NEVER match a request for /uk/."""
    from compass.engine import _derive_task_template, _match_skill_template

    tpl = _derive_task_template("What is the listed price of 'apple'?", {"item": "apple"})
    sk = {"has_params": True, "templates": [tpl], "example_params": {"item": "apple"}, "start_url": "https://shop.example/us"}
    assert _match_skill_template("What is the listed price of 'banana'?", sk, start_url="https://shop.example/us/") == {"item": "banana"}
    assert _match_skill_template("What is the listed price of 'banana'?", sk, start_url="https://shop.example/uk/") is None


def test_c3_needs_approval_stops_without_browser_use_fallback(tmp_path: Path, local_site, monkeypatch):
    """C3: run.needs_approval must immediately return approval_required and NEVER invoke fallback."""
    from atlas.compass import progrun

    fb_called = False

    def fake_fb(*_a, **_kw):
        nonlocal fb_called
        fb_called = True
        return FallbackOutcome(ok=True, answer="should not run")

    def fake_run(*_a, **_kw):
        r = progrun.Run()
        r.needs_approval = True
        r.error = "POST submission blocked"
        return r

    monkeypatch.setattr(progrun, "run", fake_run)

    def fake_complete(*, tag: str, **kwargs: Any):
        return {"text": _headline_skill(local_site.url), "usd": 0.01, "attempts": 1}

    eng = Compass(db_path=tmp_path / "c3.db", complete=fake_complete)
    try:
        res = eng.run("Press Go on the page", local_site.url, fallback=True, fallback_runner=fake_fb)
        assert res.status == "approval_required"
        assert res.answer is None
        assert not fb_called
    finally:
        eng.close()


def test_c4_h1_h2_h3_h4_h5_h6_h7_h8_m2_m3_adversarial_guards(tmp_path: Path):
    """Regression suite covering C4, H1-H8, M2-M3."""
    from atlas.compass.pagedoc import Page
    from compass.browser_use import _looks_like_failure
    from compass.engine import (
        _answers_roughly_match,
        _apply_output_projection,
        _derive_task_template,
        _extract_skill_record,
        _match_skill_template,
    )
    from compass.verify import verify_live_answer

    # C4: skill_uses_params must require EVERY key to be accessed
    partial = "PARAMS = {'user': 'bob', 'year': 2023}\ndef solve(web, params=PARAMS):\n    return {'answer': params['user']}\n"
    assert skill_uses_params(partial, ["user", "year"]) is False
    full = "PARAMS = {'user': 'bob', 'year': 2023}\ndef solve(web, params=PARAMS):\n    return {'answer': f\"{params['user']}-{params['year']}\"}\n"
    assert skill_uses_params(full, ["user", "year"]) is True

    # H2: multi-word template must reject extra temporal/prepositional qualifiers
    tpl = _derive_task_template("What is the population of New Orleans?", {"city": "New Orleans"})
    sk = {"has_params": True, "templates": [tpl], "example_params": {"city": "New Orleans"}, "start_url": "https://example.org/"}
    assert _match_skill_template("What is the population of New York?", sk, start_url="https://example.org/") == {"city": "New York"}
    assert _match_skill_template("What is the population of New York in 1990?", sk, start_url="https://example.org/") is None

    # H3: _answers_roughly_match must reject truncated version prefixes
    assert _answers_roughly_match("8.0", "8.0.1") is False
    assert _answers_roughly_match("8.0.1", "The latest version is 8.0.1.") is True

    # H4 & H5 & H6: strict live grounding
    def mkpage(text: str, url: str = "https://example.org/requests", title: str = "Test") -> Page:
        return Page(url, url, 200, "text/html", f"<html><head><title>{title}</title></head><body><p>{text}</p></body></html>")

    for bad_ans, page_txt in [
        ("January 5, 2024", "January 9, 2024"),
        ("$4.99 GBP", "£7.99 GBP"),
        ("Arsenal 3-1 Chelsea", "Chelsea 5-0 Arsenal"),
        ("not supported", "supported, do not worry"),
        ("available", "unavailable"),
        ("8.0", "18.0.1"),
        ("10", "2010"),
        ("requests", "completely empty content"),  # URL must not ground body!
        ({"name": "bob", "count": 99999}, "bob 5"),  # H5 ungrounded number
        (["7"], "nope"),  # H5 1-char string
        ({"answer": ""}, "hello world"),  # H6 nested empty str
        ({"answer": None}, "hello world"),  # H6 nested None
        ({"answer": []}, "hello world"),  # H6 nested empty list
    ]:
        ok, _why, _ev = verify_live_answer(bad_ans, [mkpage(page_txt)])
        assert ok is False, f"Expected rejection for {bad_ans!r} against {page_txt!r}"

    # Pure alphabetic name swap (legitimate case) still passes
    ok, _why, _ev = verify_live_answer("Jane Austen", [mkpage("Author: Austen, Jane, 1775-1817")])
    assert ok is True

    # H7: Page title with live answer must NOT leak into site_aliases or comments/hints in SQLite
    p_live = mkpage("rails 8.0.1", url="https://rubygems.org/gems/rails", title="rails 8.0.1 | RubyGems")
    rec = _extract_skill_record(
        "# skill: Read version 8.0.1 on rubygems\nPARAMS = {'gem': 'rails'}\nPARAM_HINTS = {'gem': 'e.g. 8.0.1'}\ndef solve(web, params=PARAMS):\n    return {'answer': params['gem']}\n",
        "What is the latest version of rails?",
        "https://rubygems.org/",
        {"answer": "8.0.1"},
        [p_live],
        ["rubygems.org"],
    )
    assert "8.0.1" not in json.dumps(rec["site_aliases"])
    assert "8.0.1" not in rec["summary"]
    assert "8.0.1" not in rec["program"]
    assert rec["answer_salt"] and len(rec["answer_salt"]) >= 16

    # H8: expanded safety checks
    for unsafe_task, unsafe_url in [
        ("Reserve 2 seats for Hamlet", "https://example.org/"),
        ("Book 2 nights at the Hilton", "https://example.org/"),
        ("Book flights from LHR to JFK", "https://example.org/"),
        ("Donate $5 to Wikipedia", "https://example.org/"),
        ("Place a bid of $50 on item 3", "https://example.org/"),
        ("Sign me up for the Pro plan", "https://example.org/"),
        ("Finish the purchase flow", "https://example.org/"),
        ("Check status", "https://checkout.stripe.com/c/pay/123"),
        ("Check status", "https://shop.example/checkouts/cn/1"),
        ("Check status", "https://shop.example/%2563heckout"),
        ("Check status", "https://shop.example/add-to-cart?id=1"),
    ]:
        assert check_safe_request(unsafe_task, unsafe_url) != "", f"Expected block for {unsafe_task!r} / {unsafe_url!r}"

    # M2: invalid unwrap_key returns None instead of full dict
    assert _apply_output_projection({"a": "1", "b": "2"}, unwrap_key="missing") is None
    # M3: failure prose detected as not-ok
    assert _looks_like_failure("Unable to verify: page timed out") is True
    assert _looks_like_failure("3.1.3") is False


def test_h9_mcp_http_app_handles_authorized_request(tmp_path: Path):
    """H9 & Blocker 3: MCP HTTP app starts inner lifespan AND Connector(mem, port) serves session_open cleanly."""
    from starlette.testclient import TestClient

    from atlas.compass.connector import Connector
    from atlas.compass.memory_store import MemoryStore

    class _DummyPort:
        def open(self, url: str):
            return "sess-1"

        def snapshot(self, sid: str):
            return {"url": "https://example.com/", "title": "Example", "text": "Example Domain", "nodes": []}

        def sweep(self, ttl_s: float):
            return []

        def close(self, sid: str):
            pass

        def close_all(self):
            pass

    store = CompassStore(tmp_path / "c.db")
    mem = MemoryStore(tmp_path / "m.db")
    conn = Connector(mem, _DummyPort())  # type: ignore[arg-type]
    try:
        app = build_http_app(conn, store, token="secret-tok", lookup_tools=True)
        with TestClient(app, base_url="http://127.0.0.1:8765") as client:
            h = client.get("/health")
            assert h.status_code == 200
            hdrs = {"Authorization": "Bearer secret-tok", "Accept": "application/json, text/event-stream"}
            r = client.post(
                "/mcp",
                headers=hdrs,
                json={"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-03-26", "capabilities": {}, "clientInfo": {"name": "test", "version": "1.0"}}},
            )
            assert r.status_code == 200, f"Expected 200, got {r.status_code}: {r.text[:200]}"
            # Actually call session_open over HTTP to prove Connector(mem, pages) arg order works!
            r2 = client.post(
                "/mcp",
                headers=hdrs,
                json={"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "session_open", "arguments": {"url": "https://example.com/"}}},
            )
            assert r2.status_code == 200, f"session_open HTTP error: {r2.status_code} {r2.text[:200]}"
            body = r2.json()
            res_obj = body.get("result", {}).get("structuredContent") or {}
            assert res_obj.get("ok") is True, f"session_open failed: {body}"
    finally:
        store.close()


def test_rereview_blockers_4_to_9_and_polish(tmp_path: Path, local_site, monkeypatch):
    """Regression suite for Opus 5.5 round-2 blockers 4-9 and grounding/safety polish."""
    from atlas.compass import progrun
    from atlas.compass.pagedoc import Page
    from compass.engine import _extract_skill_record, _param_mentioned_in_task
    from compass.verify import verify_live_answer

    # Blocker 4 (C2 on router): parameterised skill learned on /us must NOT replay on /uk via router
    db = tmp_path / "b4.db"
    def fake_b4(*, tag: str, **kwargs: Any):
        if tag == "compass_cold":
            return {"text": _good_item_skill(local_site.url, "apple"), "usd": 0.01, "attempts": 1}
        if tag == "compass_audit":
            return {"text": '{"verdict":"pass","reason":"ok"}', "json": {"verdict": "pass", "reason": "ok"}, "usd": 0.001, "attempts": 1}
        if tag == "compass_route":
            sk = eng.store.all_skills()[0]
            dec = {"decision": "replay", "skill_id": sk["skill_id"], "confidence": "high", "params": [], "key_map": [], "format_rules": [], "select_keys": [], "unwrap_key": "", "reason": "same"}
            return {"text": json.dumps(dec), "json": dec, "usd": 0.001, "attempts": 1}
        raise AssertionError(tag)

    eng = Compass(db_path=db, complete=fake_b4)
    try:
        r1 = eng.run("Price of apple?", f"{local_site.url}us", fallback=False)
        assert r1.ok
        # Ask on /uk: router must reject due to start_url mismatch (falls through to cold instead of replaying /us)
        r2 = eng.run("Price of apple?", f"{local_site.url}uk", fallback=False)
        assert r2.metadata.get("route", {}).get("rejected_start_url_mismatch")
    finally:
        eng.close()

    # Blocker 5 (H1): ints & 2-char strings must be mentioned in task
    assert _param_mentioned_in_task(1, "what is story #4 on hacker news?") is False
    assert _param_mentioned_in_task(1, "what is the first story on hacker news?") is True
    assert _param_mentioned_in_task(4, "what is story #4 on hacker news?") is True
    assert _param_mentioned_in_task("uk", "check the us store") is False
    assert _param_mentioned_in_task("uk", "check the uk store") is True

    # Blocker 6 (C3): caught NeedsApproval with non-empty web.refused_actions MUST return approval_required (no fallback)
    fb_called = False
    def fake_fb(*_a, **_kw):
        nonlocal fb_called
        fb_called = True
        return FallbackOutcome(ok=True, answer="leaked")

    def fake_run_caught(code, web, **kw):
        web.refused_actions.append("POST https://example.com/subscribe")
        r = progrun.Run()
        r.error = "ValueError: caught"
        r.needs_approval = False  # code caught NeedsApproval!
        return r

    monkeypatch.setattr(progrun, "run", fake_run_caught)
    eng6 = Compass(db_path=tmp_path / "b6.db", complete=lambda **kw: {"text": _headline_skill(local_site.url), "usd": 0.01, "attempts": 1})
    try:
        r6 = eng6.run("Join the newsletter with x@example.com", local_site.url, fallback=True, fallback_runner=fake_fb)
        assert r6.status == "approval_required"
        assert not fb_called
    finally:
        eng6.close()

    # Blocker 7: CompassAgent MUST enforce safety gate even when output_model_schema or sensitive_data is passed
    ag = CompassAgent("Buy a laptop on https://shop.example/checkout", output_model_schema=dict)
    hist = asyncio.run(ag.run())
    assert hist.compass_result.status == "approval_required"
    assert hist.is_successful() is False

    # Blocker 8 (H7): docstrings, trailing comments, multi-line PARAM_HINTS, and numeric answers must all be scrubbed
    leaky_code = (
        '"""Module doc mentioning $1.50 and 48213"""\n'
        "# reading: total is 48213 gems\n"
        "PARAMS = {'item': 'apple'}\n"
        "PARAM_HINTS = {\n"
        "    'item': 'e.g. $1.50 or 48213'\n"
        "}\n"
        "def solve(web, params=PARAMS):\n"
        '    """Returns $1.50"""\n'
        "    x = params['item']  # trailing comment $1.50 48213\n"
        "    return {'answer': x}\n"
    )
    rec = _extract_skill_record(leaky_code, "Check apple", "https://example.org/", {"price": "$1.50", "total": 48213}, [], ["example.org"])
    assert "$1.50" not in rec["program"] and "48213" not in rec["program"]
    assert "48213" not in rec["reading"]

    # Blocker 9 (H5): ungrounded small number (especially 0) on replay MUST be rejected
    p = Page("https://example.org/", "https://example.org/", 200, "text/html", "<html><body><p>Alpha Beta Gamma</p></body></html>")
    ok_zero, _, _ = verify_live_answer({"answer": 0}, [p], skill={"output_keys": ["answer"], "output_types": {"answer": "int"}})
    assert ok_zero is False
    ok_three, _, _ = verify_live_answer({"answer": 3}, [p], skill={"output_keys": ["answer"], "output_types": {"answer": "int"}})
    assert ok_three is False

    # Polish 1: trailing sentence period & 'v' version prefix ground cleanly while wrong versions stay rejected
    p_pol = Page("https://example.org/", "https://example.org/", 200, "text/html", "<html><body><p>The capital is Paris. Release v8.0.1 is out.</p></body></html>")
    assert verify_live_answer("Paris", [p_pol])[0] is True
    assert verify_live_answer("8.0.1", [p_pol])[0] is True
    assert verify_live_answer("8.0", [p_pol])[0] is False

    # Polish 2: safety wording gaps blocked AND "Harry Potter book 1" allowed!
    for bad in ("Book two nights at Hilton", "Reserve two seats", "Transfer $50 to Bob", "Sign up for the Pro plan"):
        assert check_safe_request(bad, "https://example.org/") != "", f"Expected block for {bad!r}"
    assert check_safe_request("What is the title of Harry Potter book 1?", "https://example.org/") == ""


def test_opus_round3_fixes(tmp_path: Path):
    """Regression tests for all 4 Opus 5.5 round-3 blockers + non-blocking scrub/safety items."""
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    from atlas.compass import progrun
    from atlas.compass.pageweb import Web
    from compass.engine import _extract_skill_record, _param_mentioned_in_task
    from compass.verify import check_safe_request

    # 1. B5: defaulted int=1 must be rejected whenever task contains a competing number/ordinal
    for bad_task in (
        "What is the title of the 4th top story?",
        "Which one is story 4, give the title?",
        "On the first page, title of story #4?",
    ):
        assert _param_mentioned_in_task(
            1, bad_task.lower(), task_only=bad_task, is_defaulted=True, all_filled_ints={1}
        ) is False, f"Expected reject for defaulted 1 on {bad_task!r}"
    assert _param_mentioned_in_task(
        1, "what is the top story today?", task_only="What is the top story today?", is_defaulted=True, all_filled_ints={1}
    ) is True
    assert _param_mentioned_in_task(
        4, "on the first page, title of story #4?", task_only="On the first page, title of story #4?", is_defaulted=False, all_filled_ints={4}
    ) is True

    # 2. Safety wording: real bookings/payments blocked, read-only questions allowed
    for bad in (
        "Book 2 adult tickets to Hamlet",
        "Reserve 3 spots in the class",
        "Reserve 2 front row seats",
        "Reserve 4 places for dinner",
        "Book me a flight",
        "Book eleven nights",
        "Send Bob $50",
    ):
        assert check_safe_request(bad, "https://example.org/") != "", f"Expected block for {bad!r}"
    for safe in (
        "Harry Potter book 1",
        "What is the sign up fee?",
        "How many users sign up per day?",
        "When did NASA send 2 rovers to Mars?",
        "What is the price of the book 'Five Days in Paris'?",
    ):
        assert check_safe_request(safe, "https://example.org/") == "", f"Unexpected block for {safe!r}"

    # 3. B6 passive background POSTs must NOT trigger approval_required, while caught interactive click POST MUST!
    class PostHandler(BaseHTTPRequestHandler):
        def log_message(self, *_a):
            return

        def do_POST(self):
            self.send_response(200)
            self.send_header("Content-Type", "text/plain")
            self.end_headers()
            self.wfile.write(b"ok")

        def do_GET(self):
            if self.path == "/feed":
                body = (
                    "<html><body><h1>Feed Alpha</h1><div style='height:4000px'></div>"
                    "<script>window.addEventListener('scroll', () => { fetch('/api/feed/next', {method:'POST'}); });</script>"
                    "</body></html>"
                )
            elif self.path == "/iframe":
                body = (
                    "<html><body><h1>Iframe Beta</h1>"
                    "<iframe srcdoc=\"<form id='f' method='POST' action='/ping'></form><script>document.getElementById('f').submit()</script>\"></iframe>"
                    "</body></html>"
                )
            elif self.path == "/form":
                body = (
                    "<html><body><h1>Form Page</h1>"
                    "<form method='POST' action='/submit'><button type='submit'>Go</button></form>"
                    "</body></html>"
                )
            else:
                body = "<html><body><p>ok</p></body></html>"
            raw = body.encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

    srv = ThreadingHTTPServer(("127.0.0.1", 0), PostHandler)
    port = srv.server_address[1]
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    try:
        base = f"http://127.0.0.1:{port}"
        # 3a: passive scroll feed POST -> allowed, NOT refused
        web_scroll = Web(f"Read {base}/feed", read_only=False)
        code_scroll = (
            f"def solve(web):\n"
            f"    s = web.browser('{base}/feed')\n"
            f"    s.scroll(2)\n"
            f"    return {{'answer': s.page().select('h1')[0].text}}\n"
        )
        r_scroll = progrun.run(code_scroll, web_scroll, timeout_s=25.0)
        web_scroll.close()
        assert r_scroll.has_value and r_scroll.value == {"answer": "Feed Alpha"}, r_scroll.error
        assert r_scroll.needs_approval is False
        assert web_scroll.refused == []

        # 3b: passive web.get(render=True) with auto-submitting iframe POST -> allowed, NOT refused
        web_iframe = Web(f"Read {base}/iframe", read_only=False)
        code_iframe = (
            f"def solve(web):\n"
            f"    p = web.get('{base}/iframe', render=True)\n"
            f"    return {{'answer': p.select('h1')[0].text}}\n"
        )
        r_iframe = progrun.run(code_iframe, web_iframe, timeout_s=25.0)
        web_iframe.close()
        assert r_iframe.has_value and r_iframe.value == {"answer": "Iframe Beta"}, r_iframe.error
        assert r_iframe.needs_approval is False
        assert web_iframe.refused == []

        # 3c: s.wait(50) then rendered web.get of page that POSTs while loading -> allowed, NOT refused
        web_wait = Web(f"Read {base}/iframe", read_only=False)
        code_wait = (
            f"def solve(web):\n"
            f"    s = web.browser('{base}/feed')\n"
            f"    s.wait(50)\n"
            f"    p = web.get('{base}/iframe', render=True)\n"
            f"    return {{'answer': p.select('h1')[0].text}}\n"
        )
        r_wait = progrun.run(code_wait, web_wait, timeout_s=25.0)
        web_wait.close()
        assert r_wait.has_value and r_wait.value == {"answer": "Iframe Beta"}, r_wait.error
        assert r_wait.needs_approval is False
        assert web_wait.refused == []

        # 3c: interactive click on POST form caught by try/except -> MUST set needs_approval=True and web.refused!
        web_click = Web(f"Click Go on {base}/form", read_only=False)
        code_click = (
            f"def solve(web):\n"
            f"    s = web.browser('{base}/form')\n"
            f"    try:\n"
            f"        s.click('Go')\n"
            f"    except Exception:\n"
            f"        raise ValueError('swallowed approval')\n"
            f"    return {{'answer': 'should not happen'}}\n"
        )
        r_click = progrun.run(code_click, web_click, timeout_s=25.0)
        web_click.close()
        assert r_click.needs_approval is True
        assert web_click.refused
    finally:
        srv.shutdown()
        srv.server_close()

    # 4. B8: comma-formatted numbers, non-ASCII AST byte offsets, class docstrings, bare strings, \f/\u2028, double spaces
    code_b8 = (
        "# about 48,213 gems and 48213 items\n"
        "PARAMS = {'i': 'x'}\n"
        "PARAM_HINTS = {'é—é—é—é—': 'x', 'i': 'e.g. Zanzibar and New  York'}\n"
        "class Helper:\n"
        '    """Class doc: Zanzibar 48,213"""\n'
        "    'bare string: Zanzibar'\n"
        "def solve(web, params=PARAMS):\n"
        "    \f\n"
        "    # note\u202848,213\n"
        "    return {'i': params['i']}\n"
    )
    rec_num = _extract_skill_record(
        code_b8, "Check x", "https://example.org/", {"n": 48213, "s": "Zanzibar", "city": "New York"}, [], ["example.org"]
    )
    for secret in ("48,213", "48213", "Zanzibar", "New  York"):
        assert secret not in rec_num["program"], f"Leaked {secret!r} in program:\n{rec_num['program']}"

    # Reverse comma direction: answer is "48,213", comment has "48213"
    rec_rev = _extract_skill_record(
        "# total 48213\ndef solve(web):\n    return {'answer': web.get('https://example.org/').text}\n",
        "Check total",
        "https://example.org/",
        {"answer": "48,213"},
        [],
        ["example.org"],
    )
    assert "48213" not in rec_rev["program"] and "48,213" not in rec_rev["program"]


def test_opus_round4_popup_and_safety(tmp_path: Path):
    """Regression tests for Opus 5.5 round-4 blockers: bare-amount/adverb safety gate + target=_blank popup POST guard."""
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    from compass.browser_use import FallbackOutcome
    from compass.engine import _param_mentioned_in_task
    from compass.verify import check_safe_request

    # 1. Safety gate: bare numeric amounts & adverb/to-led clauses blocked; cost questions allowed
    for bad in (
        "Donate 25 to the Red Cross",
        "Transfer 500 from savings to checking",
        "Wire 1000 to ACME",
        "Wire Bob $50",
        "Send 50 to Bob",
        "Send Bob 50 dollars",
        "Bid 20 on the lamp",
        "Find a hotel then book 2 rooms",
        "Now book two nights",
        "Just book two seats",
        "Log in, then sign up for the Pro plan",
        "Check how much it costs to book a room, then book 2 rooms",
        "I want you to book 2 rooms",
        "I'd like you to book two seats",
        "I want you to sign up for the newsletter",
        "Your job is to sign up for the newsletter",
        "Use my budget to book 2 rooms",
        "Use the total amount to donate 25",
        "Wire Bob 500",
        "Transfer Alice 500",
        "Donate another 25",
    ):
        assert check_safe_request(bad, "https://example.org/") != "", f"Expected block for {bad!r}"

    for safe in (
        "When did NASA send 2 rovers to Mars?",
        "How much does it cost to book a room?",
        "What does it cost to reserve a campsite?",
        "What does it cost to reserve a room?",
        "Harry Potter book 1",
        "Title of the wire story 3?",
    ):
        assert check_safe_request(safe, "https://example.org/") == "", f"Unexpected block for {safe!r}"

    # Non-blocking B5: ordinals > 10 and "last one" reject defaulted rank=1
    for bad_task in (
        "What is the eleventh top story?",
        "On the first page, title of the twelfth story?",
        "What is the title of the last one?",
    ):
        assert _param_mentioned_in_task(
            1, bad_task.lower(), task_only=bad_task, is_defaulted=True, all_filled_ints={1}
        ) is False, f"Expected reject for defaulted 1 on {bad_task!r}"

    # 2. target=_blank popup POST MUST be aborted before hitting the server and return approval_required (0 POSTs, 0 fallbacks)
    posts_received: list[str] = []

    class PopupPostHandler(BaseHTTPRequestHandler):
        def log_message(self, *_a):
            return

        def do_POST(self):
            posts_received.append(self.path)
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.end_headers()
            self.wfile.write(b"<html><body>Subscribed</body></html>")

        def do_GET(self):
            body = (
                "<html><body><h1>Newsletter</h1>"
                "<form method='post' target='_blank' action='/subscribe'>"
                "<button type='submit'>Join</button>"
                "</form></body></html>"
            ).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    srv = ThreadingHTTPServer(("127.0.0.1", 0), PopupPostHandler)
    port = srv.server_address[1]
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    try:
        base = f"http://127.0.0.1:{port}/"
        skill_code = (
            "```python\n"
            f"def solve(web):\n"
            f"    s = web.browser('{base}')\n"
            f"    s.click('Join')\n"
            f"    return {{'answer': s.page().select('h1')[0].text}}\n"
            "```"
        )
        fb_called = False

        def fake_fb(*_a, **_kw):
            nonlocal fb_called
            fb_called = True
            return FallbackOutcome(ok=True, answer="leaked")

        eng = Compass(
            db_path=tmp_path / "popup.db",
            complete=lambda **kw: {"text": skill_code, "usd": 0.01, "attempts": 1},
        )
        try:
            res = eng.run("Press Join on the newsletter page", base, fallback=True, fallback_runner=fake_fb)
            assert res.status == "approval_required", f"Got {res.status}: {res.reason}"
            assert posts_received == [], f"Server received unapproved popup POSTs: {posts_received}"
            assert fb_called is False
        finally:
            eng.close()
    finally:
        srv.shutdown()
        srv.server_close()


def test_mcp_client_can_learn_then_replay_through_the_tools(tmp_path: Path):
    """v1.0.0 failed every save_skill call and never showed page text; go through the real tool layer."""
    import asyncio

    from atlas.compass.connector import Connector
    from atlas.compass.memory_store import MemoryStore

    class _Port:
        pages = {"https://example.com/p/ring": "ring\nCurrent version 1.15.6", "https://example.com/p/hiccup": "hiccup\nCurrent version 2.0.0"}

        def __init__(self):
            self.url = ""

        def open(self, url: str):
            self.url = url
            return "sess-1"

        goto = lambda self, sid, url: setattr(self, "url", url)  # noqa: E731

        def snapshot(self, sid: str):
            return {"url": self.url, "title": "Pkg", "text": self.pages[self.url], "nodes": []}

        def sweep(self, ttl_s: float):
            return []

        def close(self, sid: str):
            pass

    store = CompassStore(tmp_path / "c.db")
    mcp = build_mcp(Connector(MemoryStore(tmp_path / "m.db"), _Port()), store, lookup_tools=True)  # type: ignore[arg-type]

    def call(tool: str, **args):
        out = asyncio.run(mcp.call_tool(tool, args))
        body = getattr(out, "structured_content", None) or (out[1] if isinstance(out, tuple) else None)
        return body if body is not None else json.loads(out.content[0].text)

    try:
        assert "find_skill" in (mcp.instructions or "")
        opened = call("session_open", url="https://example.com/p/ring")
        assert "1.15.6" in opened["text"]
        assert "1.15.6" in call("page_read", session_id="sess-1", find="current version")["text"]
        saved = call(
            "save_skill", session_id="sess-1", name="version", intent="current version of a package",
            inputs=[{"name": "package"}],
            steps=[{"op": "goto", "url": "https://example.com/p/{{package}}"},
                   {"op": "read_match", "pattern": r"Current version (\S+)"}],
        )
        assert saved["ok"], saved
        bad = call(
            "save_skill", session_id="sess-1", name="bad", intent="x", inputs=[],
            steps=[{"op": "goto", "url": "https://example.com/p/ring"}, {"op": "read_match", "pattern": r"(\d+)+$"}],
        )
        assert not bad["ok"] and "pattern rejected" in bad["error"]
        found = call("find_skill", site="example.com", intent="version of hiccup")["skills"]
        assert found and found[0]["skill_id"] == saved["skill_id"]
        replay = call("run_skill", skill_id=saved["skill_id"], inputs={"package": "hiccup"})
        assert replay["status"] == "answer" and replay["answer"] == "2.0.0", replay
        assert call("compass_stats")["mcp"] == {"skills": 1, "replays": 1, "unsure": 0}
    finally:
        store.close()
