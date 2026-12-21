"""Offline tests: a yes comes from the user, for exactly what they were shown, once; and what a commit check must not miss."""
from __future__ import annotations

import asyncio
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from mcp import Client
from mcp_types import ElicitResult

from atlas.compass.connector import Connector
from atlas.compass.memory_store import MemoryStore
from compass import sessions
from compass.act_agent import AgentActions
from compass.actions import site_of
from compass.evidence import parse_money
from compass.guards import commits
from compass.mcp_server import build_mcp
from compass.store import CompassStore
from test_compass_actions import Actor, _els, _eng, shop  # noqa: F401 - the fixture
from test_compass_guards import _posted, _task

PAGES = {
    "/chat": "<h1>Chat</h1><div contenteditable=true aria-label='Message Sam'>hi</div>"
             "<button onclick=\"fetch('/say',{method:'POST'}).then(()=>out.textContent='Sent it')\">Send message</button><p id=out></p>",
    "/pay": "<h1>Pay</h1><form method=post action=/say><label>Card number <input name=cardnumber value='4111 1111 1111 1234'></label>"
            "<label>Security code <input name=cvv value=987></label><label>Note <input name=n1 value=one></label>"
            "<label>Note <input name=n2 value=two></label><button>Pay now</button></form>",
    "/qty": "<h1>Basket</h1><p>Quantity: <span id=q>1</span></p><button onclick='q.textContent=+q.textContent+1'>More</button>",
    "/draw": "<h1>Draw</h1><canvas id=c aria-label='Delete' width=200 height=100 style='position:absolute;left:0;top:100px'></canvas>"
             "<canvas id=d aria-label='Pad' width=200 height=100 style='position:absolute;left:0;top:300px'></canvas>"
             "<div id=cover style='position:absolute;left:0;top:300px;width:200px;height:100px'>Buy</div>",
    "/who": "<h1>Account</h1><p data-account='bob@x.test'>Hello bob</p><button onclick=\"out.textContent='Pressed'\">Go</button><p id=out></p>",
}


@pytest.fixture
def site():
    posts: list[str] = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_a):
            pass

        def _html(self, body):
            data = f"<!doctype html><title>t</title><body>{body}".encode()
            self.send_response(200)
            self.send_header("content-type", "text/html; charset=utf-8")
            self.send_header("content-length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):
            self._html(PAGES.get(self.path, ""))

        def do_POST(self):
            posts.append(self.path)
            self.rfile.read(int(self.headers.get("content-length") or 0))
            self._html("done")
    srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    srv.url, srv.posts = f"http://127.0.0.1:{srv.server_port}", posts
    yield srv
    srv.shutdown()


class _Port:
    def sweep(self, ttl_s):
        return []

    def close_all(self):
        pass


def _el(page, name):
    return next(e["i"] for e in _els(page) if e["name"] == name)


def _drive(tmp_path, mode, answer, work, **server):
    """Run ``work(call)`` against the real MCP server through a real client whose user answers with ``answer(message)``."""
    asked: list[str] = []
    store = CompassStore(tmp_path / "c.sqlite")
    mcp = build_mcp(Connector(MemoryStore(tmp_path / "m.db"), _Port()), store, **server)

    async def user(_ctx, params):
        asked.append(params.message)
        return answer(params.message)

    async def main():
        async with Client(mcp, mode=mode, **({"elicitation_callback": user} if answer else {})) as client:
            async def call(tool, **args):
                out = await client.call_tool(tool, args)
                return out.structured_content or json.loads(out.content[0].text)
            await work(call)
    asyncio.run(main())
    store.close()
    return asked


YES = lambda _m: ElicitResult(action="accept", content={"approve": True})  # noqa: E731
NOES = [lambda _m: ElicitResult(action="decline"), lambda _m: ElicitResult(action="cancel"),
        lambda _m: ElicitResult(action="accept", content={"approve": False})]


def _note(shop, out, call, note="hello", **more):  # noqa: F811
    return call("act_step", session_id=out["session_id"], steps=[
        {"verb": "fill", "el": _el(out["page"], "Note"), "value": note},
        {"verb": "click", "el": _el(out["page"], "Post"), "value": ""}], **more)


@pytest.mark.parametrize("mode", ["legacy", "2026-07-28"])
def test_compass_asks_the_user_itself_and_their_yes_posts_once(tmp_path, shop, mode):  # noqa: F811
    async def work(call):
        task, url = _task(shop)
        out = await call("act_start", task=task, start_url=url, allow_sends=True)
        got = await _note(shop, out, call)
        assert got["ok"] and "Posted: hello" in got["page"], got
        assert _posted(shop) == ["hello"]
        done = await call("act_done", session_id=out["session_id"], answer="hello", evidence="Posted: hello",
                          params=[{"name": "note", "value": "hello"}])
        assert done["learned"], done
        task, url = _task(shop, "bye")  # the saved route: asked about before it starts
        again = await call("act_start", task=task, start_url=url, allow_sends=True)
        assert again["status"] == "verified" and again["answer"] == "bye" and _posted(shop) == ["hello", "bye"], again
    asked = _drive(tmp_path, mode, YES, work)
    assert len(asked) == 2 and "Note: hello" in asked[0] and "Button: Post" in asked[0] and "bye" in asked[1], asked


@pytest.mark.parametrize("mode", ["legacy", "2026-07-28"])
@pytest.mark.parametrize("no", NOES)
def test_a_no_in_any_form_posts_nothing_whatever_the_agent_says(tmp_path, shop, mode, no):  # noqa: F811
    async def work(call):
        task, url = _task(shop)
        out = await call("act_start", task=task, start_url=url, allow_sends=True, confirmed=True)
        got = await _note(shop, out, call, confirmed=True)
        assert got["status"] == "declined" and "said no" in got["note"], got
    assert len(_drive(tmp_path, mode, no, work)) == 1 and not _posted(shop)


@pytest.mark.parametrize("mode", ["legacy", "2026-07-28"])
def test_where_nobody_can_be_asked_the_agents_word_is_not_enough(tmp_path, shop, mode):  # noqa: F811
    async def work(call):
        task, url = _task(shop)
        out = await call("act_start", task=task, start_url=url, allow_sends=True)
        for _ in range(2):
            out = await _note(shop, out, call, confirmed=True)
            assert out["status"] == "approval_required" and "trust-agent-confirm" in out["note"], out
    _drive(tmp_path, mode, None, work)
    assert not _posted(shop)


def test_trusting_the_agent_is_the_users_setting_and_covers_only_what_was_shown_once(tmp_path, shop):  # noqa: F811
    async def work(call):
        task, url = _task(shop)
        out = await call("act_start", task=task, start_url=url, allow_sends=True)
        out = await _note(shop, out, call, confirmed=True)  # nothing was shown yet
        assert out["status"] == "approval_required" and not _posted(shop)
        out = await _note(shop, out, call, note="something else", confirmed=True)  # not what was shown
        assert out["status"] == "approval_required" and out["confirm"]["fields"]["Note"] == "something else" and not _posted(shop)
        out = await _note(shop, out, call, note="something else", confirmed=True)
        assert out["ok"] and _posted(shop) == ["something else"], out
    _drive(tmp_path, "legacy", None, work, trust_agent_confirm=True)


def test_an_answer_to_a_question_nobody_asked_does_nothing(tmp_path, shop):  # noqa: F811
    from compass.mcp_server import Asker

    class Ctx:
        protocol_version, request_state, input_responses = "2026-07-28", "made-up", {"approve": YES("")}

    def go(*_a, **_k):
        raise AssertionError("ran")
    assert Asker(False).run(Ctx(), ["act_step", "s", []], go, confirmed=True)["status"] == "error"


def test_approval_to_send_does_not_carry_over_to_the_next_task_and_can_be_given_later(tmp_path, shop):  # noqa: F811
    acts = AgentActions(_eng(tmp_path, Actor([])))
    task, url = _task(shop)
    for before, now in ((True, False), (False, True)):
        shop.writes.clear()
        sid = acts.start(task, url, allow_sends=before)["session_id"]
        out = acts.start("Post the note hello again", continue_session=sid, allow_sends=now)
        out = acts.step(sid, [{"verb": "fill", "el": _el(out["page"], "Note"), "value": "hello"},
                              {"verb": "click", "el": _el(out["page"], "Post"), "value": ""}], ask=lambda about: True)
        assert out["ok"] is now and _posted(shop) == (["hello"] if now else []), out
        acts.close(sid)
    acts.eng.close()


def test_a_live_session_told_not_to_send_does_not_send(tmp_path, shop):  # noqa: F811
    steps = [{"steps": [("fill", ("textbox", "Note"), "hello"), ("click", ("button", "Post"), "")]}]
    eng = _eng(tmp_path, Actor(steps))
    with eng.session(f"{shop.url}/notes", commit_approved=True) as s:
        assert s.act("Write hello in the note box and press the button", commit_approved=False).status == "approval_required"
    assert not _posted(shop)
    eng.close()


def test_the_question_shows_messages_and_every_field_but_not_card_numbers(tmp_path, site):
    acts, seen = AgentActions(_eng(tmp_path, Actor([]))), []
    for path, button in (("/chat", "Send message"), ("/pay", "Pay now")):
        out = acts.start(f"Look at {site.url}{path}", site.url + path, allow_sends=True)
        got = acts.step(out["session_id"], [{"verb": "click", "el": _el(out["page"], button), "value": ""}],
                        ask=lambda about: seen.append(about["fields"]))
        assert got["status"] == "declined", got
    assert seen[0] == {"Message Sam": "hi"}
    assert seen[1] == {"Card number": "(card ending 1234)", "Security code": "(secret)", "Note": "one", "Note (2)": "two"}
    assert not site.posts
    acts.eng.close()


def test_keys_and_drawings_that_commit_are_asked_about(tmp_path, site):
    assert commits("press", "Enter", {"button": True, "name": "Delete"}) and commits("press", " ", {"button": True, "name": "Delete"})
    assert not commits("press", "Tab", {"button": True, "name": "Delete"}) and not commits("press", "Enter", {"button": True, "name": "Search"})
    acts, asked = AgentActions(_eng(tmp_path, Actor([]))), []
    sid = acts.start(f"Look at {site.url}/draw", f"{site.url}/draw", allow_sends=True)["session_id"]
    out = acts.step(sid, [{"verb": "click_at", "el": -1, "value": "50,150"}], ask=lambda about: asked.append(about["control"]))
    assert out["status"] == "declined" and asked == ["Delete"], out
    out = acts.step(sid, [{"verb": "click_at", "el": -1, "value": "50,350"}], ask=lambda about: True)
    assert not out["ok"] and "covers" in out["did"][-1], out
    acts.eng.close()


def test_a_session_in_the_wrong_account_does_nothing_more_there(tmp_path, site, monkeypatch):
    monkeypatch.setenv("COMPASS_SESSIONS_DIR", str(tmp_path / "s"))
    monkeypatch.setattr(sessions, "folder", lambda: tmp_path / "s")
    host = site_of(site.url)
    sessions.save(host, "work", {"cookies": [{"name": "sid", "value": "abcdef123", "domain": "127.0.0.1", "path": "/", "expires": -1,
                                              "httpOnly": False, "secure": False, "sameSite": "Lax"}], "origins": []}, account="bob@x.test")
    acts = AgentActions(_eng(tmp_path, Actor([])))
    out = acts.start(f"Press Go on {site.url}/who", f"{site.url}/who", session="work")
    sid, go = out["session_id"], [{"verb": "click", "el": _el(out["page"], "Go"), "value": ""}]
    tab = acts._sessions[sid].tab
    tab.on(lambda t: t.evaluate("() => document.querySelector('[data-account]').setAttribute('data-account', 'eve@x.test')"))
    assert acts.step(sid, go)["status"] == "wrong_account"
    tab.on(lambda t: t.evaluate("() => { out.textContent = ''; }"))
    assert acts.step(sid, go)["status"] == "wrong_account"
    assert "Pressed" not in tab.state()[1]
    acts.eng.close()


def test_a_quantity_that_goes_up_by_one_each_time_is_progress(tmp_path, site):
    more = {"steps": [("click", ("button", "More"), "")]}
    eng = _eng(tmp_path, Actor([more] * 4 + [{"done": True, "answer": "5", "evidence": "Quantity: 5"}]))
    r = eng.act(f"On {site.url}/qty raise the quantity to 5", f"{site.url}/qty", fallback=False, learn=False)
    assert r.ok and r.answer == "5", r.metadata
    eng.close()


@pytest.mark.parametrize("raw, want", [("$1234.50", "$1234.50"), ("£12999", "£12999.00"), ("$1,234.50", "$1234.50"), ("USD 2500", "$2500.00"),
                                       ("1.234,50 €", None), ("2 for $30", None), ("$10 - $20", None)])
def test_prices_are_read_whole_or_not_at_all(raw, want):
    got = parse_money(raw)
    assert (got.format() if got else None) == want
