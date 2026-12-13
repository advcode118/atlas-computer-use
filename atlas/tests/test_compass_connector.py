"""The connector remembers skills and still refuses to guess."""
from __future__ import annotations

import asyncio
import json
import sqlite3
import time

import httpx
import pytest
from atlas.compass.connector import _SNAPSHOT_JS, Connector, compile_step_pattern, content_hash, format_view, new_session_id
from atlas.compass.connector_server import BearerGate, RateLimiter, build_app
from atlas.compass.memory_store import MemoryStore, tokens
from atlas.compass.pageweb import BrowserThread


class FakePages:
    def __init__(self):
        self.pages: dict[str, dict] = {}
        self.clicks: list[str] = []
        self.n = 0

    def open(self, url: str) -> str:
        self.n += 1
        session_id = f"s{self.n}"
        self.pages[session_id] = {
            "url": url,
            "title": "Quotes",
            "text": "Quotes tagged friendship: 5 quotes",
            "nodes": [
                {"role": "link", "name": "friendship", "nth": 0, "type": ""},
                {"role": "button", "name": "Buy now", "nth": 0, "type": ""},
            ],
            "touched": time.monotonic(),
        }
        return session_id

    def snapshot(self, session_id: str) -> dict:
        page = self.pages[session_id]
        page["touched"] = time.monotonic()
        return {"url": page["url"], "title": page["title"], "text": page["text"], "nodes": page["nodes"]}

    def click(self, session_id: str, role: str, name: str, nth: int) -> None:
        self.clicks.append(name)

    def fill(self, session_id: str, role: str, name: str, nth: int, text: str) -> None:
        return None

    def choose(self, session_id: str, role: str, name: str, nth: int, option: str) -> None:
        return None

    def goto(self, session_id: str, url: str) -> None:
        page = self.pages[session_id]
        page["url"] = url
        if "simile" in url:
            page["text"] = "Quotes tagged simile: 3 quotes"
        elif "friendship" in url:
            page["text"] = "Quotes tagged friendship: 5 quotes"
        elif "empty" in url:
            page["text"] = ""
        else:
            page["text"] = "a page of quotes"

    def wait_text(self, session_id: str, text: str) -> None:
        if text not in self.pages[session_id]["text"]:
            raise TimeoutError(text)

    def count(self, session_id: str, selector: str) -> int:
        if selector != ".quote":
            raise ValueError(selector)
        text = self.pages[session_id]["text"]
        if "3 quotes" in text:
            return 3
        if "5 quotes" in text:
            return 5
        return 0

    def read_role(self, session_id: str, role: str, name: str) -> str:
        text = self.pages[session_id]["text"]
        if name == "Born date" and "December 16, 1775" in text:
            return "December 16, 1775"
        raise LookupError("0 matches")

    def close(self, session_id: str) -> None:
        self.pages.pop(session_id, None)

    def sweep(self, ttl_s: float) -> list[str]:
        now = time.monotonic()
        stale = [key for key, page in self.pages.items() if now - page["touched"] > ttl_s]
        for key in stale:
            self.pages.pop(key, None)
        return stale

    def close_all(self) -> None:
        self.pages.clear()


def _connector(tmp_path, ttl_s: float = 120.0):
    store = MemoryStore(tmp_path / "memory.sqlite")
    pages = FakePages()
    return Connector(store, pages, ttl_s=ttl_s), pages, store


def test_a_skill_keeps_history_and_a_reworded_question_finds_it(tmp_path):
    store = MemoryStore(tmp_path / "memory.sqlite")
    first = store.save_skill(
        site="quotes.toscrape.com", name="tag-count", intent="how many quotes are tagged with a tag",
        inputs=[{"name": "tag"}], steps=[{"op": "count", "selector": ".quote"}], check={},
        provenance={"run_id": "r1", "git_commit": "abc", "model": "none", "page_hash": "h1"},
        content_hash="steps-1",
    )
    second = store.save_skill(
        site="quotes.toscrape.com", name="tag-count", intent="how many quotes are tagged with a tag",
        inputs=[{"name": "tag"}], steps=[{"op": "count", "selector": ".quote"}], check={},
        provenance={"run_id": "r2", "git_commit": "abc", "model": "none", "page_hash": "h2"},
        content_hash="steps-2", skill_id=first["skill_id"],
    )
    assert second["version"] == 2
    assert len(store.skill_history(first["skill_id"])) == 2
    assert store.skill(first["skill_id"])["version"] == 2
    found = store.find_skills("quotes.toscrape.com", "On the quotes site, how many quotes are tagged simile?")
    assert found and found[0]["skill_id"] == first["skill_id"]
    assert store.find_skills("quotes.toscrape.com", "hockey wins for a team") == []
    assert "quotes" in tokens("how many quotes are tagged")
    store.close()


def test_sibling_navigation_hands_off_a_live_session_without_an_answer(tmp_path):
    connector, _pages, store = _connector(tmp_path)
    opened = connector.session_open("https://quotes.toscrape.com/tag/friendship/")
    assert opened["ok"] is True
    assert "e1" in opened["view"] and "<html" not in opened["view"]
    saved = connector.save_skill(
        session_id=opened["session_id"],
        name="tag-count",
        intent="how many quotes are tagged with a tag",
        inputs=[{"name": "tag"}],
        steps=[
            {"op": "goto", "url": "https://quotes.toscrape.com/tag/{{tag}}/"},
            {"op": "count", "selector": ".quote"},
        ],
    )
    sibling = connector.run_skill(saved["skill_id"], {"tag": "simile"})
    assert sibling["status"] == "unsure" and "answer" not in sibling
    assert saved["navigation_only"]
    sid = sibling["session_id"]
    assert connector.page_read(sid)["url"] == "https://quotes.toscrape.com/tag/simile/"
    assert connector.page_act(sid, "close")["closed"]
    missed = connector.run_skill(saved["skill_id"], {"tag": "empty"})
    assert missed["status"] == "unsure"
    assert "answer" not in missed
    assert store.skill(saved["skill_id"])["steps"] == [{"op": "goto", "url": "https://quotes.toscrape.com/tag/{{tag}}/"}]
    trace = connector.trace_get(sibling["trace_id"])
    assert trace["ok"] is True and "answer" not in trace["body"]


def test_partial_navigation_relearns_once_before_a_fresh_handoff(tmp_path):
    connector, pages, store = _connector(tmp_path)
    url = "https://example.org/catalog"
    opened = connector.session_open(url)
    saved = connector.save_skill(
        session_id=opened["session_id"], name="catalog $99", intent="open catalog price $99", inputs=[],
        steps=[{"op": "goto", "url": url}, {"op": "click", "role": "link", "name": "friendship"}],
    )
    skill = saved["skill_id"]
    assert connector.find_skill("example.org", "catalog lookup")["skills"][0]["skill_id"] == skill
    assert "friendship" not in json.dumps(store.skill(skill))
    original = pages.snapshot
    extra = {"role": "button", "name": "Filters"}

    def changed(sid):
        snap = original(sid)
        return {**snap, "nodes": [extra, *reversed(snap["nodes"])], "text": "Blue Widget $99"}

    pages.snapshot = changed
    partial = connector.run_skill(skill, {})
    assert partial["status"] == "unsure" and "session_id" not in partial
    assert not pages.clicks and len(pages.pages) == 1
    assert store.skill(skill)["version"] == 2
    assert "$99" not in json.dumps(store.skill(skill))
    current = connector.run_skill(skill, {})
    assert current["session_id"] and current["version"] == 2 and "answer" not in current
    assert pages.clicks == ["friendship"]
    extra.update(role="link", name="friendship")
    assert "session_id" not in connector.run_skill(skill, {})
    extra.update(role="link", name="Other")
    pages.snapshot = lambda sid: {**changed(sid), "nodes": changed(sid)["nodes"][:2]}
    assert "session_id" not in connector.run_skill(skill, {})
    assert store.skill(skill)["version"] == 2 and pages.clicks == ["friendship"]


def test_site_map_never_retains_dynamic_page_contents(tmp_path):
    connector, pages, store = _connector(tmp_path)
    opened = connector.session_open("https://example.org/feed")
    assert opened["ok"] and not store.get_site_map("example.org")["pages"]
    sid = connector.session_open("https://example.org/catalog")["session_id"]
    pages.pages[sid].update(title="Blue Widget $99", text="Blue Widget $99",
                            nodes=[{"role": "link", "name": "Price $99", "nth": 0}])
    assert "$99" in connector.page_read(sid)["view"]
    site = store.get_site_map("example.org")
    assert "$99" not in json.dumps(site) and site["pages"][0]["body"]["landmarks"]
    pages.pages[sid].update(text="Recommended for you")
    connector.page_read(sid)
    assert store.get_site_map("example.org")["pages"] == site["pages"]


def test_replay_checks_landmarks_and_live_personalisation_before_read(tmp_path):
    connector, pages, store = _connector(tmp_path)
    url = "https://quotes.toscrape.com/tag/friendship/"
    opened = connector.session_open(url)
    saved = connector.save_skill(
        session_id=opened["session_id"], name="count", intent="count quotes", inputs=[],
        steps=[{"op": "goto", "url": url, "answer": "$99"},
               {"op": "count", "selector": ".quote", "text": "$99"}],
    )
    assert "$99" not in json.dumps(store.skill(saved["skill_id"]))
    original = pages.snapshot
    original_count = pages.count
    assert connector.run_skill(saved["skill_id"], {})["session_id"]

    def forbidden_count(*args):
        raise AssertionError("must not read a drifted page")

    pages.count = forbidden_count
    for nodes, text, reason in [
        ([{"role": "link", "name": "friendship"}], "5 quotes", "partial"),
        ([{"role": "button", "name": "New"}], "5 quotes", "missing"),
        ([], "Your feed", "volatile"),
    ]:
        pages.snapshot = lambda session_id: {**original(session_id), "nodes": nodes, "text": text}
        result = connector.run_skill(saved["skill_id"], {})
        assert result["status"] == "unsure" and reason in result["reason"]
        assert "answer" not in result
    pages.count = original_count


@pytest.mark.parametrize("decoy", ["Blue Widget $10 $25", "Blue Widget 500 $25", "Blue Widget $10",
                                   "Blue Widget $1 Red Widget $25"])
def test_unchanged_controls_cannot_prove_an_extracted_value(tmp_path, decoy):
    connector, pages, store = _connector(tmp_path)
    url = "https://example.org/catalog"
    opened = connector.session_open(url)
    steps = [{"op": "goto", "url": url}, {"op": "read_match", "pattern": r"{{item}}\s+(\S+)"}]
    saved = connector.save_skill(session_id=opened["session_id"], name="lookup", intent="find item",
                                 inputs=[{"name": "item"}], steps=steps)
    snapshot = pages.snapshot
    pages.snapshot = lambda session_id: {**snapshot(session_id), "text": decoy}
    result = connector.run_skill(saved["skill_id"], {"item": "Blue Widget"})
    assert result["status"] == "unsure" and "answer" not in result
    record = store.skill(saved["skill_id"])
    assert record["steps"] == steps[:1]
    legacy = store.save_skill(site=record["site"], name="legacy", intent="find item", inputs=record["inputs"],
                              steps=steps, check=record["check"], provenance={}, content_hash="old")
    assert connector.run_skill(legacy["skill_id"], {"item": "Blue Widget"})["status"] == "unsure"


def test_a_purchase_control_is_not_clicked(tmp_path):
    connector, pages, _store = _connector(tmp_path)
    opened = connector.session_open("https://quotes.toscrape.com/")
    blocked = connector.page_act(opened["session_id"], "click", ref="e2")
    assert blocked["ok"] is False
    assert pages.clicks == []
    checkout = connector.page_act(opened["session_id"], "navigate", url="https://shop.example/checkout/pay")
    assert checkout["ok"] is False


def test_idle_sessions_are_closed(tmp_path):
    connector, pages, _store = _connector(tmp_path, ttl_s=0.01)
    opened = connector.session_open("https://quotes.toscrape.com/")
    pages.pages[opened["session_id"]]["touched"] = time.monotonic() - 10
    again = connector.session_open("https://quotes.toscrape.com/tag/friendship/")
    assert again["ok"] is True
    assert opened["session_id"] not in pages.pages


def test_the_view_is_capped(tmp_path):
    connector, pages, _store = _connector(tmp_path)
    opened = connector.session_open("https://quotes.toscrape.com/")
    pages.pages[opened["session_id"]]["title"] = "T" * 7000
    read = connector.page_read(opened["session_id"])
    assert read["view"].endswith("... truncated")
    assert len(read["view"]) <= 6000 + len("\n... truncated")


def test_a_password_value_stays_out_of_the_compact_view(tmp_path):
    secret = "p@ss-value-should-not-leak"

    def snapshot(browser):
        page = browser.new_page()
        try:
            page.set_content(f'<input type="password" value="{secret}"><input value="private-search">'
                             '<input aria-label="Search" value="another-input">')
            return page.evaluate(_SNAPSHOT_JS)
        finally:
            page.close()

    thread = BrowserThread.shared()
    try:
        compact = json.dumps(thread.run(snapshot))
    finally:
        thread.done()
    assert "Search" in compact
    assert all(value not in compact for value in (secret, "private-search", "another-input"))
    view, _refs = format_view("https://quotes.toscrape.com/login", "Login", [
        {"role": "textbox", "name": "Username", "nth": 0, "type": "text"},
        {"role": "textbox", "name": secret, "nth": 0, "type": "password"},
    ])
    assert secret not in view
    assert "Username" in view

    connector, pages, _store = _connector(tmp_path)
    opened = connector.session_open("https://quotes.toscrape.com/")
    page = pages.pages[opened["session_id"]]
    page["text"] = "a login form"
    page["nodes"] = [
        {"role": "textbox", "name": "Username", "nth": 0, "type": "text"},
        {"role": "textbox", "name": secret, "nth": 0, "type": "password"},
    ]
    read = connector.page_read(opened["session_id"])
    assert read["ok"] is True
    assert secret not in read["view"]
    assert "Username" in read["view"]
    mapped = connector.get_site_map("quotes.toscrape.com")
    assert secret not in json.dumps(mapped)


def test_close_ends_the_session_and_a_later_read_is_an_error(tmp_path):
    connector, pages, _store = _connector(tmp_path)
    opened = connector.session_open("https://quotes.toscrape.com/")
    closed = connector.page_act(opened["session_id"], "close")
    assert closed["ok"] is True
    assert closed["closed"] is True
    assert opened["session_id"] not in pages.pages
    later = connector.page_read(opened["session_id"])
    assert later["ok"] is False
    assert later["error"]


def test_closing_the_same_session_twice_does_not_raise(tmp_path):
    connector, pages, _store = _connector(tmp_path)
    opened = connector.session_open("https://quotes.toscrape.com/")
    session_id = opened["session_id"]
    first = connector.page_act(session_id, "close")
    assert first["ok"] is True
    assert first["closed"] is True
    second = connector.page_act(session_id, "close")
    assert isinstance(second, dict)
    if second.get("ok"):
        assert "error" not in second or not second["error"]
    else:
        assert isinstance(second.get("error"), str) and second["error"]
    assert session_id not in pages.pages


def test_site_map_includes_five_recent_failures_without_bodies(tmp_path):
    connector, _pages, store = _connector(tmp_path)
    blob = "BODYDATA" * 800
    for index in range(6):
        store.report_failure(
            site="quotes.toscrape.com", intent="count the quotes", reason=f"missed-{index}",
            body={"blob": blob},
        )
    store.report_failure(site="other.example", intent="other", reason="other-site", body={"blob": blob})
    found = connector.get_site_map("https://quotes.toscrape.com/tag/friendship/")
    failures = found["failures"]
    assert [item["reason"] for item in failures] == [f"missed-{index}" for index in range(5, 0, -1)]
    encoded = json.dumps(failures)
    assert "BODYDATA" not in encoded
    assert "other-site" not in encoded
    assert all(set(item) == {"id", "reason"} for item in failures)
    assert len(store.recent_failures("quotes.toscrape.com", limit=100)) == 5


def test_stored_failure_reasons_stay_short_and_recent_failures_return_at_most_five(tmp_path):
    store = MemoryStore(tmp_path / "memory.sqlite")
    huge = "R" * 8000
    try:
        for index in range(8):
            store.report_failure(
                site="quotes.toscrape.com",
                intent="count the quotes",
                reason=f"{index}-" + huge,
                body={"blob": "B" * 8000},
            )
        failures = store.get_site_map("quotes.toscrape.com")["failures"]
        listed = store.recent_failures("quotes.toscrape.com", limit=100)
    finally:
        store.close()

    assert len(failures) <= 5
    assert len(listed) <= 5
    assert [item["reason"][:2] for item in failures] == [f"{index}-" for index in range(7, 2, -1)]
    for item in failures:
        assert set(item) == {"id", "reason"}
        assert len(item["reason"]) <= 500
        assert huge not in item["reason"]
    db = sqlite3.connect(tmp_path / "memory.sqlite")
    try:
        stored = [row[0] for row in db.execute("SELECT reason FROM failures")]
    finally:
        db.close()
    assert len(stored) == 8
    assert all(len(reason) <= 500 and huge not in reason for reason in stored)


def test_run_skill_does_not_echo_an_input_missing_from_the_page(tmp_path):
    connector, pages, _store = _connector(tmp_path)
    secret = "echo-token-not-on-page"

    def echo(_session_id, _role, name):
        return name

    pages.read_role = echo
    opened = connector.session_open("https://quotes.toscrape.com/")
    text_skill = connector.save_skill(
        session_id=opened["session_id"], name="read-heading", intent="read a heading from the page",
        inputs=[{"name": "needle"}],
        steps=[
            {"op": "goto", "url": "https://quotes.toscrape.com/"},
            {"op": "read_text", "role": "heading", "name": "{{needle}}"},
        ],
    )
    text_result = connector.run_skill(text_skill["skill_id"], {"needle": secret})
    assert text_result["status"] == "unsure"
    assert "answer" not in text_result
    assert secret not in json.dumps(text_result)

    match_skill = connector.save_skill(
        session_id=opened["session_id"], name="match-heading", intent="match a heading on the page",
        inputs=[{"name": "needle"}],
        steps=[
            {"op": "goto", "url": "https://quotes.toscrape.com/"},
            {"op": "read_match", "pattern": "{{needle}}"},
        ],
    )
    match_result = connector.run_skill(match_skill["skill_id"], {"needle": secret})
    assert match_result["status"] == "unsure"
    assert "answer" not in match_result
    assert secret not in json.dumps(match_result)


def test_a_selector_count_is_not_a_verified_answer(tmp_path):
    connector, _pages, _store = _connector(tmp_path)
    opened = connector.session_open("https://quotes.toscrape.com/")
    saved = connector.save_skill(
        session_id=opened["session_id"], name="tag-count", intent="how many quotes are on the page",
        inputs=[{"name": "tag"}],
        steps=[
            {"op": "goto", "url": "https://quotes.toscrape.com/tag/{{tag}}/"},
            {"op": "count", "selector": ".quote"},
        ],
    )
    counted = connector.run_skill(saved["skill_id"], {"tag": "other"})
    assert counted["status"] == "unsure" and "answer" not in counted
    same_digits = connector.run_skill(saved["skill_id"], {"tag": "0"})
    assert same_digits["status"] == "unsure" and "answer" not in same_digits


def test_a_nested_quantifier_is_refused_and_a_page_pattern_is_kept():
    compile_step_pattern(r"Born:\s+([A-Z][a-z]+ \d{1,2}, \d{4})")
    with pytest.raises(ValueError):
        compile_step_pattern("(a+)+")


def test_a_nested_pattern_does_not_run_on_the_page(tmp_path):
    connector, pages, _store = _connector(tmp_path)
    opened = connector.session_open("https://quotes.toscrape.com/")
    pages.pages[opened["session_id"]]["text"] = "a" * 10000
    saved = connector.save_skill(
        session_id=opened["session_id"], name="nested", intent="match a run of letters",
        inputs=[], steps=[
            {"op": "goto", "url": "https://quotes.toscrape.com/"},
            {"op": "read_match", "pattern": "(a+)+b"},
        ],
    )
    result = connector.run_skill(saved["skill_id"], {})
    assert result["status"] == "unsure"
    assert "answer" not in result


def test_a_changed_page_is_marked_stale(tmp_path):
    store = MemoryStore(tmp_path / "memory.sqlite")
    first = store.save_map(
        site="quotes.toscrape.com", url="https://quotes.toscrape.com/",
        body={"title": "Quotes", "names": ["login"]}, content_hash=content_hash("alpha"),
        provenance={"model": "none", "git_commit": "abc", "run_id": "1"},
    )
    assert first["version"] == 1 and first["stale"] is False
    second = store.save_map(
        site="quotes.toscrape.com", url="https://quotes.toscrape.com/",
        body={"title": "Quotes", "names": ["login", "tag"]}, content_hash=content_hash("beta"),
        provenance={"model": "none", "git_commit": "abc", "run_id": "2"},
    )
    assert second["version"] == 2 and second["stale"] is False
    same = store.save_map(
        site="quotes.toscrape.com", url="https://quotes.toscrape.com/",
        body={"title": "Quotes", "names": ["login", "tag"]}, content_hash=content_hash("beta"),
        provenance={"model": "none", "git_commit": "abc", "run_id": "3"},
    )
    assert same["version"] == 2
    site_map = store.get_site_map("quotes.toscrape.com")
    assert site_map["pages"][0]["version"] == 2
    store.close()


def test_health_is_open_and_mcp_requires_the_bearer_token(tmp_path):
    connector, _pages, _store = _connector(tmp_path)
    app = build_app(connector, "test-token", per_minute=2)

    async def probe():
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://connector") as client:
            health = await client.get("/health")
            assert health.status_code == 200 and health.json()["ok"] is True
            missing = await client.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
            assert missing.status_code == 401
            assert missing.headers["www-authenticate"].startswith("Bearer")
            assert "test-token" not in missing.text
            wrong = await client.post(
                "/mcp", headers={"Authorization": "Bearer nope"},
                json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
            )
            assert wrong.status_code == 401
            short = await client.post(
                "/mcp", headers={"Authorization": "Bearer x"},
                json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
            )
            assert short.status_code == 401

    asyncio.run(probe())
    gate = BearerGate(app, "test-token", RateLimiter(1))
    assert gate._limiter.allow("other") is True
    assert gate._limiter.allow("other") is False


def test_connector_modules_do_not_call_a_model():
    from pathlib import Path
    root = Path(__file__).resolve().parents[1] / "atlas" / "compass"
    for name in ("connector.py", "connector_server.py", "memory_store.py"):
        text = (root / name).read_text(encoding="utf-8").casefold()
        assert "openai" not in text
        assert "anthropic" not in text
        assert "llm.call" not in text


def test_mcp_client_lists_the_tools(tmp_path):
    import socket
    import threading

    import uvicorn
    from mcp import Client
    from mcp.client.streamable_http import streamable_http_client

    connector, _pages, _store = _connector(tmp_path)
    app = build_app(connector, "test-token", per_minute=30)
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    config = uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning")
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline and not server.started:
        time.sleep(0.05)

    async def listed():
        import httpx2
        http = httpx2.AsyncClient(headers={"Authorization": "Bearer test-token"}, timeout=20)
        async with http:
            transport = streamable_http_client(f"http://127.0.0.1:{port}/mcp", http_client=http)
            async with Client(transport, cache=None) as client:
                tools = await client.list_tools()
        return sorted(tool.name for tool in tools.tools)

    try:
        names = asyncio.run(listed())
        assert names == [
            "find_skill", "get_site_map", "page_act", "page_read", "report_failure",
            "run_skill", "save_skill", "session_open", "trace_get",
        ]
    finally:
        server.should_exit = True
        thread.join(timeout=5)


def test_a_slot_is_not_the_answer_and_a_zero_count_is_unsure(tmp_path):
    connector, _pages, _store = _connector(tmp_path)
    opened = connector.session_open("https://quotes.toscrape.com/tag/friendship/")
    saved = connector.save_skill(
        session_id=opened["session_id"], name="tag-count", intent="how many quotes are tagged",
        inputs=[{"name": "tag"}],
        steps=[
            {"op": "goto", "url": "https://quotes.toscrape.com/tag/{{tag}}/"},
            {"op": "read_match", "pattern": r"tagged ({{tag}}): (\d+)"},
        ],
    )
    counted = connector.run_skill(saved["skill_id"], {"tag": "simile"})
    assert counted["status"] == "unsure" and "answer" not in counted
    echo = connector.save_skill(
        session_id=opened["session_id"], name="echo", intent="repeat the tag",
        inputs=[{"name": "tag"}],
        steps=[
            {"op": "goto", "url": "https://quotes.toscrape.com/tag/{{tag}}/"},
            {"op": "read_match", "pattern": r"({{tag}})"},
        ],
    )
    echoed = connector.run_skill(echo["skill_id"], {"tag": "simile"})
    assert echoed["status"] == "unsure" and "answer" not in echoed
def test_checkout_filenames_and_payment_controls_are_refused(tmp_path):
    connector, pages, _store = _connector(tmp_path)
    opened = connector.session_open("https://quotes.toscrape.com/")
    for url in (
        "https://shop.example/checkout.php",
        "https://shop.example/cart.php",
        "https://shop.example/pay",
        "https://shop.example/store?route=checkout/checkout",
        "https://shop.example/%63heckout",
    ):
        blocked = connector.page_act(opened["session_id"], "navigate", url=url)
        assert blocked["ok"] is False, url
    pages.pages[opened["session_id"]]["nodes"].append(
        {"role": "button", "name": "Proceed to payment", "nth": 0, "type": ""},
    )
    read = connector.page_read(opened["session_id"])
    ref = next(line.split()[0] for line in read["view"].splitlines() if "Proceed to payment" in line)
    assert connector.page_act(opened["session_id"], "click", ref=ref)["ok"] is False
    assert "Proceed to payment" not in pages.clicks


def test_session_ids_differ_and_are_at_least_16_characters():
    first = new_session_id()
    second = new_session_id()
    assert first != second
    assert len(first) >= 16
    assert len(second) >= 16


def test_an_empty_steps_list_is_not_saved(tmp_path):
    connector, _pages, store = _connector(tmp_path)
    opened = connector.session_open("https://quotes.toscrape.com/tag/friendship/")
    saved = connector.save_skill(
        session_id=opened["session_id"],
        name="tag-count",
        intent="how many quotes are tagged with a tag",
        inputs=[{"name": "tag"}],
        steps=[],
    )
    assert saved["ok"] is False
    assert "skill_id" not in saved
    assert connector.find_skill("quotes.toscrape.com", "how many quotes are tagged with a tag")["skills"] == []
    guessed = connector.run_skill(str(saved.get("skill_id") or ""), {"tag": "friendship"})
    assert guessed.get("status") != "answer"
    assert "answer" not in guessed
    assert store.find_skills("quotes.toscrape.com", "how many quotes are tagged with a tag") == []
