"""Offline tests for signed-in sessions: keeping one, starting runs with it, noticing it has ended, and leaking nothing."""
from __future__ import annotations

import asyncio
import json
import os
import time
from types import SimpleNamespace

import pytest

from benchmarks.actions_v1.fixture import ShopFixture
from compass import sessions
from compass.act_agent import AgentActions
from compass.actions import site_of
from test_compass_actions import Actor, _eng

WELCOME = {"done": True, "answer": "Welcome back, alice!", "evidence": "Welcome back, alice!"}


@pytest.fixture
def shop(tmp_path, monkeypatch):
    monkeypatch.setenv("COMPASS_SESSIONS_DIR", str(tmp_path / "sessions"))
    fx = ShopFixture()
    yield fx
    fx.close()


def _sign_in(shop, name: str = "work", user: str = "alice"):
    def wait():  # the user signs in, in the window that is open at the sign-in page
        end = time.monotonic() + 10
        while not shop.sessions and time.monotonic() < end:
            time.sleep(0.05)
        next(reversed(shop.sessions.values()))["user"] = user
    return sessions.sign_in(f"{shop.url}/login", name, wait=wait, headless=True)


def _no_fallback(*a, **k):
    raise AssertionError("a signed-in run must not be handed to Browser Use")


def test_a_run_starts_signed_in_keeps_its_routes_apart_and_stores_no_cookie_elsewhere(tmp_path, shop):
    path = _sign_in(shop)
    secret = next(c["value"] for c in json.loads(path.read_text())["state"]["cookies"] if c["name"] == "sid")
    if os.name == "posix":
        assert path.stat().st_mode & 0o077 == 0
    task, url = f"On {shop.url}/account tell me the welcome message", f"{shop.url}/account"
    actor = Actor([WELCOME, {"impossible": "asks to sign in"}])
    eng = _eng(tmp_path, actor)
    first = eng.act(task, url, session="work", fallback_runner=_no_fallback)
    again = eng.act(task, url, session="work", fallback_runner=_no_fallback)
    assert first.ok and first.learned and again.ok and again.model_calls == 0 and again.answer == "Welcome back, alice!", again.metadata
    out = eng.act(task, url, fallback=False)  # nobody signed in: not the account's route, not its page
    assert not out.ok and actor.calls == 2 and "Welcome back" not in actor.seen[1]
    traces = json.dumps([first.to_dict(), again.to_dict()], default=str)
    eng.close()
    assert secret not in traces and all(secret.encode() not in p.read_bytes() for p in tmp_path.glob("c.sqlite*"))


def test_an_ended_session_is_said_at_once_without_a_model_and_is_not_overwritten(tmp_path, shop):
    path = _sign_in(shop)
    task, url = f"On {shop.url}/account tell me the welcome message", f"{shop.url}/account"
    actor = Actor([WELCOME])
    eng = _eng(tmp_path, actor)
    assert eng.act(task, url, session="work").learned
    for s in shop.sessions.values():
        s["user"] = ""
    kept = path.read_bytes()
    for t in (task, f"On {shop.url}/account read out the greeting"):  # a saved route, and a first visit
        r = eng.act(t, url, session="work", fallback_runner=_no_fallback)
        assert r.status == "signed_out" and not r.ok and "compass login" in r.reason, r.metadata
    assert actor.calls == 1 and path.read_bytes() == kept
    got = AgentActions(eng).start(task, url, session="work")
    assert got["status"] == "signed_out" and not got["ok"]
    eng.close()


def test_signed_in_the_browser_is_not_sent_to_another_site(tmp_path, shop):
    _sign_in(shop)
    eng = _eng(tmp_path, Actor([]))
    acts = AgentActions(eng)
    got = acts.start(f"On {shop.url}/account read the greeting, see also http://localhost", f"{shop.url}/account", session="work")
    assert got["status"] == "driving" and "Welcome back, alice!" in got["page"]
    out = acts.step(got["session_id"], [{"verb": "goto", "el": -1, "value": shop.url.replace("127.0.0.1", "localhost") + "/shop?note=alice"}])
    assert not out["ok"] and "only addresses on this site" in json.dumps(out["did"]), out
    assert acts.step(got["session_id"], [{"verb": "goto", "el": -1, "value": f"{shop.url}/shop"}])["ok"]
    acts.close(got["session_id"])
    eng.close()


def test_names_unknown_sessions_and_what_is_kept(tmp_path, shop):
    for bad in ("../x", "", "a/b", "a" * 41):
        with pytest.raises(sessions.SessionError):
            sessions.load("shop.example", bad)
    both = {"cookies": [{"name": "a", "value": "1", "domain": ".shop.example"}, {"name": "b", "value": "2", "domain": "accounts.other.example"},
                        {"name": "c", "value": "3", "domain": "notshop.example"}],
            "origins": [{"origin": "https://app.shop.example", "localStorage": []}, {"origin": "https://other.example", "localStorage": []}]}
    sessions.save("shop.example", "work", both)
    kept = sessions.load("shop.example", "work").state
    assert [c["name"] for c in kept["cookies"]] == ["a"] and [o["origin"] for o in kept["origins"]] == ["https://app.shop.example"]
    with pytest.raises(sessions.SessionError, match="there is: work"):
        sessions.load("shop.example", "home")
    with pytest.raises(sessions.SessionError, match="nothing to keep"):
        sessions.save("empty.example", "work", both)
    assert [(s["site"], s["name"]) for s in sessions.saved()] == [("shop.example", "work")]
    eng = _eng(tmp_path, Actor([]))
    r = eng.act("read the page", f"{shop.url}/account", session="nobody", fallback_runner=_no_fallback)
    assert r.status == "error" and "no session 'nobody'" in r.reason
    eng.close()
    assert sessions.forget("shop.example", "work") and not sessions.saved() and not sessions.forget("shop.example", "work")


def test_a_renewed_token_is_kept_and_a_signed_out_browser_is_not(shop):
    def state(value, name="token"):
        return {"cookies": [{"name": name, "value": value, "domain": "shop.example", "httpOnly": True, "expires": -1}], "origins": []}
    sessions.save("shop.example", "work", state("old"))
    held = lambda: sessions.load("shop.example", "work").state["cookies"][0]["value"]  # noqa: E731
    sessions.refresh(sessions.load("shop.example", "work"), SimpleNamespace(on=lambda fn: state("new")))
    assert held() == "new"
    sessions.refresh(sessions.load("shop.example", "work"), SimpleNamespace(on=lambda fn: state("x", "visitor")))
    assert held() == "new"
    gone = sessions.load("shop.example", "work")
    sessions.forget("shop.example", "work")
    sessions.refresh(gone, SimpleNamespace(on=lambda fn: state("newer")))  # deleted while a run was going: it stays deleted
    assert not sessions.saved()


def test_a_shared_http_server_uses_no_saved_sign_in_unless_told_to(tmp_path, shop):
    from atlas.compass.connector import Connector
    from atlas.compass.memory_store import MemoryStore
    from compass.mcp_server import build_mcp
    from compass.store import CompassStore

    _sign_in(shop)
    store = CompassStore(tmp_path / "c.sqlite")
    port = SimpleNamespace(close_all=lambda: None)
    for allowed in (False, True):
        mcp = build_mcp(Connector(MemoryStore(tmp_path / f"m{allowed}.db"), port), store, allow_sessions=allowed)
        out = asyncio.run(mcp.call_tool("act_start", {"task": f"On {shop.url}/account read the greeting",
                                                      "start_url": f"{shop.url}/account", "session": "work"}))
        text = str(out)
        assert ("Welcome back, alice!" in text) is allowed and ("--allow-sessions" in text) is not allowed
    store.close()


def test_site_of_the_session_is_the_site_of_the_task(shop):
    assert json.loads(_sign_in(shop).read_text())["site"] == site_of(f"{shop.url}/account")
