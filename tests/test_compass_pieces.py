"""Offline tests for pieces: saved routes taken apart, put together for a new task, and finished by the model."""
from __future__ import annotations

import json
import re

from compass.act_agent import AgentActions
from compass.pieces import join, pieces_for, pieces_of
from test_compass_actions import Actor, _eng, shop  # noqa: F401 - the fixture

LOGIN = [{"steps": [("fill", ("textbox", "User name"), "alice"), ("fill", ("textbox", "Password"), "orchid-42"), ("click", ("button", "Sign in"), "")],
          "expect": "Welcome back, alice!", "answer": "Welcome back, alice!", "params": {"username": "alice", "password": "orchid-42"}}]
CART = {"steps": [("click", ("link", "Shop"), "")]}


class Planner(Actor):
    """An actor that also plays the planning call: ``plan`` gets the pieces it is offered and returns its picks."""

    def __init__(self, turns, plan):
        super().__init__(turns)
        self.plan, self.plans = plan, []

    def __call__(self, **kw):
        if kw.get("tag") != "act_route":
            return super().__call__(**kw)
        asked = json.loads(kw["messages"][-1]["content"])
        self.plans.append(asked)
        picks = self.plan(asked["pieces"])
        return {"json": {"use": {"whole": False, "pieces": [], **picks}}, "text": "", "usd": 0.0005, "attempts": 1}


def _piece(pieces, word):
    return next(p for p in pieces if word in json.dumps(p["steps"]))


def _pick(piece, **values):
    return {"piece": piece["piece"], "values": [values[n] for n in piece["inputs"]]}


def _given(piece, **values):
    return {"piece_id": piece["piece_id"], "params": [{"name": k, "value": v} for k, v in values.items()]}


def _learn_login(eng, shop):  # noqa: F811
    r = eng.act(f"Sign in to {shop.url}/login as alice with password orchid-42 and tell me the welcome message", f"{shop.url}/login",
                commit_approved=True, fallback=False)
    assert r.ok and r.learned


def test_a_new_task_starts_with_saved_steps_and_is_saved_whole(tmp_path, shop):  # noqa: F811
    task = "Sign in to {u}/login as {n} with password {p}, go to the shop and tell me how many lines the cart has after adding a {i}"
    actor = Planner(LOGIN + [CART, {"steps": [("click", ("button", "Add to cart", "Steel Bottle"), "")], "expect": "Items in cart: {answer}",
                                    "answer": "9", "params": {"item": "Steel Bottle"}}],
                    lambda pieces: {"pieces": [_pick(_piece(pieces, "Sign in"), username="bob", password="maple-17")]})
    eng = _eng(tmp_path, actor)
    _learn_login(eng, shop)
    r = eng.act(task.format(u=shop.url, n="bob", p="maple-17", i="Steel Bottle"), f"{shop.url}/login", commit_approved=True, fallback=False)
    assert r.ok and r.answer == "1" and r.source == "action_pieces" and r.learned, r.metadata
    assert "Saved steps already did the first part" in actor.seen[1] and "maple-17" not in actor.seen[1].split("DONE SO FAR")[0].split("ELEMENTS")[0].split("Saved steps")[1]
    logins = [w for w in shop.writes if w["path"] == "/login"]
    assert len(logins) == 2  # one for each run: the model did not sign in again
    calls = actor.calls
    again = eng.act(task.format(u=shop.url, n="alice", p="orchid-42", i="Head Torch"), f"{shop.url}/login", commit_approved=True, fallback=False)
    assert again.ok and again.model_calls == 0 and actor.calls == calls and again.answer == "1", again.metadata
    eng.close()
    raw = b"".join(p.read_bytes() for p in tmp_path.glob("c.sqlite*"))
    assert b"maple-17" not in raw and b"orchid-42" not in raw and "maple-17" not in json.dumps(r.metadata["trace"])


def test_pieces_of_two_routes_join_and_one_name_for_two_things_is_kept_apart(tmp_path, shop):  # noqa: F811
    a = {"params": ["q"], "steps": [{"verb": "fill", "target": {"role": "textbox", "name": "User"}, "value": "{q}", "before": "/login", "after": {}},
                                    {"verb": "click", "target": {"role": "button", "name": "Go"}, "value": "", "before": "/login", "after": {"url": "/home"}}]}
    b = {"params": ["q"], "steps": [{"verb": "fill", "target": {"role": "textbox", "name": "Find"}, "value": "{q}", "before": "/home", "after": {}},
                                    {"verb": "press", "target": None, "value": "Enter", "before": "/home", "after": {"url": "/search?q={q}"}},
                                    {"verb": "click", "target": {"role": "link", "name": "{q}"}, "value": "", "before": "/search?q={q}", "after": {"url": "/item/{q:slug}"}}]}
    far = {"params": [], "steps": [{"verb": "click", "target": {"role": "link", "name": "Map"}, "value": "", "before": "/elsewhere", "after": {"url": "/map"}}]}
    assert [len(p["steps"]) for p in pieces_of(b)] == [2, 1]
    url = "https://x.example/login"
    got = pieces_for([a, b, far], url, may_send=True)
    assert [p["starts"] for p in got] == ["/login", "/home", "/search?q={q}"]  # what can be reached, nearest first
    picks = [_given(p, q=v) for p, v in zip(got, ("sam", "red hat", "red hat"))]
    one = join(got, picks, "as sam find red hat", url)
    assert one["all"] and one["values"] == {"q": "sam", "q_2": "red hat"} and [s["value"] for s in one["steps"]] == ["{q}", "", "{q_2}", "Enter", ""]
    assert one["steps"][3]["after"]["url"] == "/search?q={q_2}" and a["steps"][0]["value"] == "{q}"
    assert join(got, picks[1:], "as sam find red hat", url) is None  # starts on another page
    assert join(got, picks, "find red hat", url) is None  # a value the task does not have
    part = join(got, [picks[0], picks[2]], "as sam find red hat", url)  # a gap in the middle: only what holds
    assert len(part["pieces"]) == 1 and not part["all"]


def test_pieces_that_start_or_end_on_the_front_page():
    def click(name, before, to):
        return {"verb": "click", "target": {"role": "link", "name": name}, "value": "", "before": before, "after": {"url": to}}
    route = {"params": [], "steps": [click("Shop", "", "/shop"), click("Home", "/shop", ""), click("Map", "", "/map")]}
    for url in ("https://x.example/", "https://x.example"):
        got = pieces_for([route], url, may_send=False)
        assert sorted((p["starts"], p["ends"]) for p in got) == [("", "/map"), ("", "/shop"), ("/shop", "")]
        assert join(got, [_given(_piece(got, w)) for w in ("Shop", "Home", "Map")], "x", url)["all"]


def test_pieces_that_commit_are_never_offered_and_sending_ones_only_when_allowed():
    def route(**kw):
        return {"params": [], "steps": [{"verb": "click", "target": {"role": "button", "name": "Go"}, "value": "", "before": "/a", "after": {}, **kw}]}
    url = "https://x.example/a"
    assert not pieces_for([route(commits="post", sends=True)], url, may_send=True)
    assert pieces_for([route(sends=True)], url, may_send=True) and not pieces_for([route(sends=True)], url, may_send=False)


def test_a_piece_that_no_longer_fits_leaves_the_rest_to_the_model(tmp_path, shop):  # noqa: F811
    actor = Planner(LOGIN + [{"steps": [("click", ("button", "Log in"), "")], "expect": "Welcome back, bob!", "answer": "Welcome back, bob!"}],
                    lambda pieces: {"pieces": [_pick(_piece(pieces, "Sign in"), username="bob", password="maple-17")], "whole": True})
    eng = _eng(tmp_path, actor)
    _learn_login(eng, shop)
    shop.variant = 1  # the button is called something else now
    r = eng.act(f"At {shop.url}/login get bob in (password maple-17), then say how the page greets them", f"{shop.url}/login",
                commit_approved=True, fallback=False)
    assert r.ok and r.answer == "Welcome back, bob!" and "failed its check" in actor.seen[1], r.metadata
    assert [s["verb"] for s in r.metadata["trace"]["steps"] if s["ok"]] == ["fill", "fill", "click"]
    eng.close()


def test_no_planning_call_where_nothing_starts_on_this_page(tmp_path, shop):  # noqa: F811
    actor = Planner(LOGIN + [{"impossible": "x"}], lambda pieces: {})
    eng = _eng(tmp_path, actor)
    _learn_login(eng, shop)
    eng.act(f"On {shop.url}/todo read the heading", f"{shop.url}/todo", commit_approved=True, fallback=False)
    before = [p for p in actor.plans if not p["routes"]]
    assert not before
    eng.close()


def test_an_agent_puts_pieces_together_without_any_model(tmp_path, shop):  # noqa: F811
    eng = _eng(tmp_path, Actor(LOGIN))
    _learn_login(eng, shop)
    acts = AgentActions(eng)
    task = f"Sign in at {shop.url}/login as bob with password maple-17 and tell me how many items are in the cart"
    got = acts.start(task, f"{shop.url}/login", allow_sends=True)
    piece = _piece(got["saved_pieces"], "Sign in")
    acts.close(got["session_id"])
    bad = acts.start(task, f"{shop.url}/login", allow_sends=True, pieces=[{"piece_id": piece["piece_id"], "values": {"username": "bob"}}])
    assert not bad["ok"] and "do not fit" in bad["error"]
    got = acts.start(task, f"{shop.url}/login", allow_sends=True,
                     pieces=[{"piece_id": piece["piece_id"], "values": {"username": "bob", "password": "maple-17"}}])
    assert got["status"] == "driving" and "Welcome back, bob!" in got["page"] and "did their 3 step(s)" in got["hint"], got
    cart = int(re.search(r'\[(\d+)\] link "Cart"', got["page"]).group(1))
    assert acts.step(got["session_id"], [{"verb": "click", "el": cart, "value": ""}])["ok"]
    done = acts.done(got["session_id"], "0", "Items in cart: 0", [{"name": "username", "value": "bob"}, {"name": "password", "value": "maple-17"}])
    assert done["ok"] and done["learned"], done
    again = acts.start(task.replace("bob", "alice").replace("maple-17", "orchid-42"), f"{shop.url}/login", allow_sends=True)
    assert again["status"] == "verified" and again["answer"] == "0" and again["model_calls"] == 0, again
    eng.close()
