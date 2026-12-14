"""Offline checks for separate-day public diagnostics, never the blind judge."""
import asyncio
import json
import runpy
import shutil
from collections import Counter
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from render_fixture import render_fixture

from atlas.compass import Compass, NavigationRouter
from atlas.compass.layout_store import LayoutStore
from atlas.compass.memory_store import MemoryStore
from atlas.compass.pilot import Pilot, Programs
from atlas.compass.private_traces import PrivateTraces
from atlas.compass.rendered_table import read_table
from atlas.compass.table_evidence import lookup_table
from atlas.compass.verified_mcp import VerifiedTools
from atlas.compass.volatility import volatility

study = runpy.run_path(str(Path(__file__).resolve().parents[2] / "tools" / "compass_revisits.py"))


def test_lookup_hands_the_original_request_to_the_caller_once_without_navigation():
    calls = []

    class Client:
        async def call_tool(self, *args):
            pytest.fail("a navigation observation is not a lookup answer")

    async def browse(task, url):
        calls.append((task, url))
        return {"status": "unsure"}

    async def exercise():
        compass = Compass(Client(), browse=browse, router=NavigationRouter())
        for url, key, value, field, _ in study["CASES"].values():
            task = f"On {url}, what is the {field} for {key} = {value}?"
            assert await compass.run(task, url) == {"status": "unsure"}
            assert calls.pop() == (task, url) and not calls
            assert (await Compass(Client()).run(task, url))["status"] == "unsure"
            assert (await compass.run(task, "https://example.org/"))["status"] == "unsure"
        assert not calls

    asyncio.run(exercise())


def test_release_paths_never_verify_even_a_clean_table(tmp_path, monkeypatch):
    url = "https://example.org/items"
    goal = f"On {url}, what is the Price for Name = Blue Widget?"
    page = render_fixture(url, "<table><tr><th>Name</th><th>Price</th></tr>"
                          "<tr><td>Blue Widget</td><td>$12</td></tr></table>")
    args = dict(key="Name", value="Blue Widget", field="Price")
    monkeypatch.setattr("atlas.compass.rendered_table.open_table_page", lambda *a, **kw: page)
    monkeypatch.setattr("atlas.compass.verified_mcp.open_table_page", lambda *a, **kw: page)
    assert lookup_table(page, **args) is None
    assert read_table(url, **args) is None

    def fallback(*a, **kw):
        return {"text": "CANNOT_ANSWER: use live browsing", "attempts": 1, "usd": 0.0}

    monkeypatch.setattr(Pilot, "_first_look", lambda *a, **kw: [page])
    for mode, override in (("direct", None), ("1", None), ("0", True)):
        monkeypatch.setenv("ATLAS_PILOT_TABLE_REPLAY", mode)
        pilot = Pilot(programs=Programs(tmp_path), complete=fallback, solvers=1, table_replay=override)
        result = pilot.run(goal)
        assert result.status == "abstained" and result.leaf_llm_calls == 1
        assert "table_evidence" not in result.metadata
    assert not list(tmp_path.rglob("table-*.json"))

    owner = "a" * 64
    for replay in (False, True):
        layouts = LayoutStore(":memory:", owner)
        layouts.learn(url, "Price", ("Name", "Price"))
        tools = VerifiedTools(layouts, PrivateTraces(owner, local=MemoryStore(":memory:")),
                              urls=frozenset({url}), replay=replay)
        try:
            for call in (tools.run_task, tools.run_skill, tools.save_skill):
                result = call(goal)
                assert result["status"] == "unsure" and "answer" not in result
            assert tools.find_skill(url, "Price")["status"] == "unsure"
            assert tools.get_site_map(url)["status"] == "unsure"
            assert tools.answers == 0
            assert tools.open_page(url)["status"] == "observation"
        finally:
            tools.close()


@pytest.mark.parametrize("url", [
    "https://news.ycombinator.com/", "https://docs.example.org/search", "https://example.org/?q=prices",
    "https://example.org/for-you", "https://example.org/%66eed", "https://www.reddit.com/r/news",
])
def test_high_volatility_overrides_host_or_path(url):
    assert volatility(url) == "high"


def test_same_route_can_become_personalised():
    assert volatility("https://docs.example.org/") == "low"
    assert volatility("https://example.org/catalog") == "medium"
    assert volatility("https://example.org/catalog", "Recommended\nfor you") == "high"


def test_distinct_dates_and_identical_denominators_are_required():
    def run(day):
        return {"day": day, "sample": study["SAMPLE"],
                "rows": {key: {"outcome": "abstained"} for key in study["CASES"]}}

    first, second = run("2026-11-06"), run("2026-11-07")
    unanswered = study["summarize"]([first])["overall"]
    assert unanswered["failed"] == unanswered["total"] == 6
    assert unanswered["failure_rate"] == 1 and unanswered["success_rate"] == 0
    assert unanswered["wrong"] == 0 and unanswered["abstained"] == 6
    second["rows"]["http-200"]["outcome"] = "correct"
    second["rows"]["company-1"]["outcome"] = "wrong"
    report = study["summarize"]([first, second])
    assert report["separate_days"] and not report["release_evidence"]
    assert report["overall"]["success_rate"] == 1 / 12
    assert report["overall"]["failure_rate"] == 11 / 12
    assert report["by_class"]["low"]["success_rate"] == 0.25
    assert report["by_class"]["medium"] == {
        "correct": 0, "failed": 4, "unverified": 0, "success_rate": 0, "failure_rate": 1,
        "total": 4, "wrong": 1, "abstained": 3, "abstain_rate": 0.75, "wrong_rate": 0.25,
    }
    with pytest.raises(ValueError):
        study["summarize"]([first, first])
    del second["rows"]["news-1"]
    with pytest.raises(ValueError):
        study["summarize"]([first, second])


def test_feed_claim_needs_current_rank_and_browser_evidence():
    case = study["CASES"]["news-1"]
    server = SimpleNamespace(counts=Counter(documents=1, calls=1, python_actions=1),
                             events=[("get", case[0]), ("agent", None)],
                             lookup_observations=[],
                             lookup_html=b'<table><tr class="athing"><td class="rank">1.</td>'
                                         b'<td class="titleline"><a>New story</a></td></tr></table>')
    reply = {"stats": dict(fallback=True, agent_status="completed", verified=0, learning_submitted=0),
             "result": dict(status="claim", url=case[0], value="Old story", visible=True)}
    grade = study["_grade_fallback"]
    assert grade(case, reply, server) == "wrong"
    reply["result"]["value"] = "New story"
    assert grade(case, reply, server) == "unverified"
    server.lookup_observations.append("1. New story")
    assert grade(case, reply, server) == "correct"
    reply["result"]["visible"] = False
    assert grade(case, reply, server) == "unverified"
    reply["result"]["visible"] = True
    server.events.pop(0)
    assert grade(case, reply, server) == "unverified"
    assert grade(case, {"result": {"status": "unsure"}}, server) == "abstained"


@pytest.mark.skipif(not shutil.which("bwrap"), reason="requires isolated Linux Browser Use")
def test_isolated_fallback_reads_fresh_pages_and_never_gets_native_credit(monkeypatch):
    pilot = study["pilot"]
    monkeypatch.setattr(pilot, "local_model", lambda vision: "offline")
    reads = []

    def page(request):
        reads.append(str(request.url))
        assert not request.headers.get("cookie")
        if str(request.url) == study["FEED"]:
            html = ('<table><tr class="athing"><td class="rank">1.</td>'
                    '<td class="titleline"><a>Changed story</a></td></tr></table>')
        else:
            html = ("<table><tr><th>Code</th><th>Enum Name</th></tr>"
                    "<tr><td>200</td><td>OK</td></tr><tr><td>404</td><td>NOT_FOUND</td></tr></table>")
        return httpx.Response(200, headers={"content-type": "text/html"}, content=html.encode())

    def respond(request):
        messages = json.loads(request.content)["messages"]
        if any(m["role"] == "tool" for m in messages):
            tool = {"name": "finish", "arguments": json.dumps({"success": True, "result": "OK"})}
        else:
            tool = {"name": "python", "arguments": json.dumps({"code": 'print(js("document.body.innerText"))'})}
        message = {"role": "assistant", "tool_calls": [{"type": "function", "function": tool, "id": tool["name"]}]}
        return httpx.Response(200, json={"id": "offline", "model": "offline", "object": "chat.completion", "created": 1,
                                        "usage": {"prompt_tokens": 100, "completion_tokens": 25, "total_tokens": 125},
                                        "choices": [{"index": 0, "message": message, "finish_reason": "tool_calls"}]})

    client = httpx.Client
    with client(transport=httpx.MockTransport(page)) as web:
        monkeypatch.setattr(pilot, "_http_client", lambda: web)
        monkeypatch.setattr(httpx, "Client", lambda **kw: client(transport=httpx.MockTransport(respond))
                            if "transport" not in kw else client(**kw))
        run = study["fallback_visit"]()
    assert reads == [case[0] for case in study["CASES"].values()], run
    report = study["summarize"]([run])
    assert report["handoffs"] == 6 and report["native_hits"] == 0
    assert report["overall"]["correct"] == 1 and report["overall"]["failed"] == 5, run
    assert report["overall"]["wrong"] == 2 and report["overall"]["unverified"] == 3
    assert "Changed story" not in json.dumps(run) and "NOT_FOUND" not in json.dumps(run)
    with pytest.raises(ValueError, match="separately"):
        study["summarize"]([run, {"day": "2026-11-07"}])
