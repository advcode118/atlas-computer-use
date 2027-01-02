"""Offline tests for Compass browser actions: first visit, model-free replay, step checks, repair, safety, traces.

A scripted stand-in plays the model: it reads the numbered elements Compass shows it and answers in the same JSON.
"""
from __future__ import annotations

import json
import re
import time
from pathlib import Path
from typing import Any

import pytest

from benchmarks.actions_v1.fixture import ShopFixture
from compass.actions import (
    _path_matches,
    acting_params,
    asked_for,
    check_after,
    classify_failure,
    expected_line,
    line_below,
    make_answer_spec,
    pinned,
    read_answer,
    route_skill,
    says_fixed,
    template_regex,
    Trace,
    templatize,
    value_in,
    whole_at,
    without_unit,
    MAX_ELEMENTS,
    render_observation,
    task_words,
    MORE_CHARS,
    TEXT_CHARS,
    excerpt,
)
from compass.act_runner import _param_for
from compass.browser_use import FallbackOutcome
from compass.engine import Compass

_EL = re.compile(r'^\[(\d+)\] (\S+) ("(?:[^"\\]|\\.)*")(.*)$')


def _els(msg: str) -> list[dict]:
    out = []
    for line in msg.split("\n"):
        if days := re.match(r'\[(\d+)\]-\[(\d+)\] (\w+)s "([^"]*?)(\d+)([^"]*)", one by one', line):  # a row of days, written as one line
            out += [{"i": i, "role": days[3], "name": f"{days[4]}{int(days[5]) + i - int(days[1])}{days[6]}", "near": ""} for i in range(int(days[1]), int(days[2]) + 1)]
        m = _EL.match(line)
        if m:
            near = re.search(r'near ("(?:[^"\\]|\\.)*")', m.group(4))
            out.append({"i": int(m.group(1)), "role": m.group(2), "name": json.loads(m.group(3)),
                        "near": json.loads(near.group(1)) if near else ""})
    return out


class Actor:
    """Plays the model from a list of turns. A step names its element as (role, name[, near]); near None: the last one of that name."""

    def __init__(self, turns: list[dict]):
        self.turns = list(turns)
        self.calls = 0
        self.seen: list[str] = []
        self.reads: list[str] = []  # what the small call that only reads the result was shown

    def __call__(self, **kw: Any) -> dict[str, Any]:
        msg = kw["messages"][-1]["content"]
        if kw.get("tag") == "act_read":  # not sure, unless the next turn says what it reads
            self.reads.append(msg)
            read = self.turns.pop(0)["read"] if self.turns and "read" in self.turns[0] else {}
            time.sleep(read.get("sleep", 0))
            read = read if {"answer", "table", "worked"} & set(read) else {}
            return {"json": {"result": {k: read.get(k, "") for k in ("answer", "table", "worked", "how", "of", "evidence") if k in read or k == "evidence"} if read else None},
                    "text": "", "usd": 0.0005, "attempts": 1}
        if kw.get("tag") == "act_deed":  # in doubt the task asks for a deed
            return {"json": {"asks_for": getattr(self, "asks_for", "deed")}, "text": "", "usd": 0.0001, "attempts": 1}
        self.calls += 1
        self.seen.append(msg)
        if kw.get("tag") == "act_route":
            return {"json": {"use": None}, "text": "", "usd": 0.0, "attempts": 1}
        turn = self.turns.pop(0)
        els = _els(msg)
        steps = []
        for verb, who, value in turn.get("steps", []):
            idx = -1
            if who:
                role, name, *near = who
                hits = [e for e in els if e["role"] == role and e["name"].lower() == name.lower()
                        and (not near or near[0] is None or e["near"].lower() == near[0].lower())]
                assert hits, f"no {who} in:\n{msg}"
                idx = hits[-1 if near == [None] else 0]["i"]
            if isinstance(value, tuple):  # an element named like `who`: its number (a drag's drop target)
                value = str(next(e["i"] for e in els if e["role"] == value[0] and e["name"].lower() == value[1].lower()))
            steps.append({"verb": verb, "el": idx, "value": value})
        params = [f"{k}={v}" for k, v in turn.get("params", {}).items()]
        if turn.get("impossible"):
            then = {"impossible": turn["impossible"]}
        elif turn.get("done") and not steps:
            then = {**{k: turn[k] for k in ("answer", "table", "worked", "how", "of") if k in turn}, "evidence": turn.get("evidence", ""), "params": params}
        else:
            then = {"steps": steps, "expect": turn.get("expect", ""), "answer": turn.get("answer", ""), "last": bool(turn.get("last")), "params": params}
        data = {"note": turn.get("note", ""), "then": then}
        return {"json": data, "text": json.dumps(data), "usd": 0.001, "attempts": 1}


@pytest.fixture
def shop():
    fx = ShopFixture()
    yield fx
    fx.close()


def _eng(tmp_path: Path, actor: Actor) -> Compass:
    return Compass(db_path=tmp_path / "c.sqlite", complete=actor)


def _login_turns(user: str, pw: str) -> list[dict]:
    return [{"steps": [("fill", ("textbox", "User name"), user), ("fill", ("textbox", "Password"), pw),
                       ("click", ("button", "Sign in"), "")],
             "expect": f"Welcome back, {user}!", "answer": f"Welcome back, {user}!",
             "params": {"username": user, "password": pw}}]


def test_cold_learns_then_exact_and_same_shape_repeats_need_no_model(tmp_path, shop):
    task = f"Sign in to {shop.url}/login as alice with password orchid-42 and tell me the welcome message"
    actor = Actor(_login_turns("alice", "orchid-42"))
    eng = _eng(tmp_path, actor)
    r1 = eng.act(task, f"{shop.url}/login", commit_approved=True, fallback=False)
    assert r1.ok and r1.answer == "Welcome back, alice!" and r1.source == "action_cold" and r1.learned
    assert actor.calls == 1  # `expect` proved it without a second look

    r2 = eng.act(task, f"{shop.url}/login", commit_approved=True, fallback=False)
    assert r2.ok and r2.source == "action_exact_replay" and r2.model_calls == 0 and r2.answer == "Welcome back, alice!"
    assert all(s["check"] == "passed" for s in r2.metadata["trace"]["steps"])

    task_bob = f"Sign in to {shop.url}/login as bob with password maple-17 and tell me the welcome message"
    r3 = eng.act(task_bob, f"{shop.url}/login", commit_approved=True, fallback=False)
    assert r3.ok and r3.source == "action_template_replay" and r3.model_calls == 0 and r3.answer == "Welcome back, bob!"
    assert actor.calls == 1
    logins = [w for w in shop.writes if w["path"] == "/login"]
    assert len(logins) == 3  # one per run: nothing was sent twice

    eng.close()
    raw = (tmp_path / "c.sqlite").read_bytes()
    assert b"orchid-42" not in raw and b"maple-17" not in raw  # passwords are never stored
    assert "orchid-42" not in json.dumps(r1.metadata["trace"]) and "maple-17" not in json.dumps(r3.metadata["trace"])


def test_sends_are_refused_without_approval(tmp_path, shop):
    actor = Actor(_login_turns("alice", "orchid-42"))
    eng = _eng(tmp_path, actor)
    r = eng.act(f"Sign in to {shop.url}/login as alice with password orchid-42", f"{shop.url}/login", fallback=False)
    assert r.status == "approval_required" and not r.ok
    assert not shop.writes
    assert classify_failure(r.metadata["trace"]) == "safety_stop"
    eng.close()


def test_changed_page_fails_its_check_and_repair_saves_the_new_route(tmp_path, shop):
    task = f"Add the Steel Bottle to the cart at {shop.url}/shop and tell me the cart total"
    cold = [{"steps": [("click", ("button", "Add to cart", "Steel Bottle"), "")], "expect": "Cart total: $18.50",
             "answer": "$18.50", "params": {"item": "Steel Bottle"}}]
    actor = Actor(cold)
    eng = _eng(tmp_path, actor)
    r1 = eng.act(task, f"{shop.url}/shop", commit_approved=True, fallback=False)
    assert r1.ok and r1.answer == "$18.50"

    other = f"Add the Camp Mug to the cart at {shop.url}/shop and tell me the cart total"
    r2 = eng.act(other, f"{shop.url}/shop", commit_approved=True, fallback=False)
    assert r2.ok and r2.answer == "$9.75" and r2.model_calls == 0

    shop.variant = 1  # the button is now "Add to basket" and the list is reversed
    actor.turns = [{"steps": [("click", ("button", "Add to basket", "Wool Socks"), "")], "expect": "Cart total: $12.00",
                    "answer": "$12.00", "params": {"item": "Wool Socks"}}]
    r3 = eng.act(f"Add the Wool Socks to the cart at {shop.url}/shop and tell me the cart total", f"{shop.url}/shop",
                 commit_approved=True, fallback=False)
    t = r3.metadata["trace"]
    assert r3.ok and r3.answer == "$12.00" and r3.source == "action_repair"
    assert t["steps"][0]["check"] == "target_missing" and t["failed_at"] == 0
    assert "failed its check" in actor.seen[-1]
    adds = [w for w in shop.writes if w["path"] == "/cart/add"]
    assert len(adds) == 3  # the failed check stopped before clicking anything

    r4 = eng.act(f"Add the Head Torch to the cart at {shop.url}/shop and tell me the cart total", f"{shop.url}/shop",
                 commit_approved=True, fallback=False)
    assert r4.ok and r4.answer == "$27.25" and r4.model_calls == 0  # the repaired route replays
    eng.close()


def test_client_side_steps_replay_and_read_a_changed_count(tmp_path, shop):
    task = f"On {shop.url}/todo add the todos milk, eggs and bread, tick off eggs, and tell me how many items are left"
    cold = [
        {"steps": [("fill", ("textbox", "New todo"), "milk"), ("press", ("textbox", "New todo"), "Enter"),
                   ("fill", ("textbox", "New todo"), "eggs"), ("press", ("textbox", "New todo"), "Enter"),
                   ("fill", ("textbox", "New todo"), "bread"), ("press", ("textbox", "New todo"), "Enter")]},
        {"steps": [("check", ("checkbox", "Toggle eggs"), "")], "expect": "2 items left", "answer": "2",
         "params": {"first": "milk", "second": "eggs", "third": "bread"}},
    ]
    actor = Actor(cold)
    eng = _eng(tmp_path, actor)
    r1 = eng.act(task, f"{shop.url}/todo", fallback=False)
    assert r1.ok and r1.answer == "2", r1.reason
    r2 = eng.act(task, f"{shop.url}/todo", fallback=False)
    assert r2.ok and r2.answer == "2" and r2.model_calls == 0
    assert not shop.writes
    eng.close()


def test_done_needs_a_line_that_is_really_on_the_page(tmp_path, shop):
    turns = [{"done": True, "answer": "$5.00", "evidence": "Cart total: $5.00"},
             {"done": True, "answer": "$0.00", "evidence": "Cart total: $0.00"}]
    actor = Actor(turns)
    eng = _eng(tmp_path, actor)
    r = eng.act(f"Open the cart at {shop.url}/cart and tell me the cart total", f"{shop.url}/cart", commit_approved=True,
               fallback=False)
    assert r.ok and r.answer == "$0.00"
    assert "NOT DONE YET" in actor.seen[1]
    eng.close()


def test_checks_tolerate_what_varies_and_catch_what_does_not():
    assert _path_matches("/item/{id}", "http://x/item/7", {"id": "7"})
    assert not _path_matches("/item/4", "http://x/item/5", {})
    # the number the task gave has to stand there, whatever other numbers vary
    assert not _path_matches("/problem={id}", "http://x/problem=96", {"id": "215"}) and not _path_matches("/item/{id}", "http://x/item/5", {"id": "4"})
    assert _path_matches("/{year}/draw/12", "http://x/2026/draw/14", {"year": "2026"}) and not _path_matches("/{year}/draw/12", "http://x/2025/draw/14", {"year": "2026"})
    assert not _path_matches("/shop/12/{id}", "http://x/shop/4/12", {"id": "4"}) and not _path_matches("/p/{id}-7", "http://x/p/140-7", {"id": "14"})
    assert _path_matches("/search?q={q}", "http://x/search?q=socks&page=1", {"q": "socks"})
    assert not _path_matches("/search?q={q}", "http://x/search?q=hats", {"q": "socks"})
    step = {"after": {"appear": ["Items in cart: 1", "Removed from cart"]}}
    assert check_after(step, "http://x/cart", "Items in cart: 3", {})  # numbers inside a line may differ
    assert not check_after(step, "http://x/cart", "Your cart is empty", {})
    assert check_after({"after": {"gone": ["Loading"]}}, "http://x/", "Done", {})


def test_answer_patterns_and_templates():
    spec = make_answer_spec("$18.50", "Cart total: $18.50", "Items in cart: 1\nCart total: $18.50", {})
    assert spec["kind"] == "pattern"
    assert read_answer(spec, "Items in cart: 2\nCart total: $30.50", {})[0] == "$30.50"
    lit = make_answer_spec("Welcome back, alice!", "Welcome back, alice!", "Welcome back, alice!", {"username": "alice"})
    assert lit["kind"] == "literal" and lit["line"] == "Welcome back, {username}!"
    assert read_answer(lit, "Welcome back, bob!", {"username": "bob"})[0] == "Welcome back, bob!"
    assert read_answer(lit, "Welcome back, eve!", {"username": "bob"})[0] is None
    assert templatize("Add Steel Bottle", {"item": "Steel Bottle"}) == "Add {item}"
    rx = template_regex("add the {item} to the cart")
    assert rx.match("add the camp mug to the cart").group("item") == "camp mug"


def test_failure_classes():
    assert classify_failure({"failure": "external"}) == "external"
    assert classify_failure({"failure": "target_missing", "failed_at": 0, "steps": [{}], "planned_steps": 5}) == "first_step"
    assert classify_failure({"failure": "no_change", "failed_at": 4, "planned_steps": 5, "steps": []}) == "late"
    assert classify_failure({"failure": "no_change", "failed_at": 2, "planned_steps": 6, "steps": []}) == "mid"
    assert classify_failure({"outcome": "done", "steps": [{"ok": True}]}, graded="wrong") == "misunderstanding"


def test_a_different_outcome_becomes_a_branch_and_both_replay_without_the_model(tmp_path, shop):
    url = f"{shop.url}/login"
    tmpl = f"Sign in to {url} as {{u}} with password {{p}} and tell me what the page says"
    actor = Actor([{"steps": [("fill", ("textbox", "User name"), "alice"), ("fill", ("textbox", "Password"), "orchid-42"),
                              ("click", ("button", "Sign in"), "")],
                    "expect": "Welcome back, alice!", "answer": "Welcome back, alice!",
                    "params": {"username": "alice", "password": "orchid-42"}}])
    eng = _eng(tmp_path, actor)
    assert eng.act(tmpl.format(u="alice", p="orchid-42"), url, commit_approved=True, fallback=False).ok

    # a wrong password: the same three steps, but the page lands elsewhere; the check sees it and the model finishes
    actor.turns = [{"done": True, "answer": "Invalid user name or password.", "evidence": "Invalid user name or password.",
                    "params": {"username": "alice", "password": "nope-1"}}]
    r2 = eng.act(tmpl.format(u="alice", p="nope-1"), url, commit_approved=True, fallback=False)
    assert r2.ok and r2.source == "action_repair" and r2.metadata["trace"]["steps"][2]["check"] == "no_change"
    calls = actor.calls

    r3 = eng.act(tmpl.format(u="bob", p="wrong-2"), url, commit_approved=True, fallback=False)
    assert r3.ok and r3.answer == "Invalid user name or password." and r3.model_calls == 0
    r4 = eng.act(tmpl.format(u="bob", p="maple-17"), url, commit_approved=True, fallback=False)
    assert r4.ok and r4.answer == "Welcome back, bob!" and r4.model_calls == 0
    assert actor.calls == calls
    eng.close()


def test_a_message_quoted_in_the_page_instructions_is_not_an_answer():
    # a practice page prints "Verify error message text is Your username is invalid!" as an instruction
    start = "Test login\nVerify error message text is Your username is invalid!\nVerify error message text is Your password is invalid!"
    spec = make_answer_spec("Your username is invalid!", "Your username is invalid!", start + "\nYour username is invalid!", {},
                            start_text=start)
    assert read_answer(spec, start + "\nYour password is invalid!", {}, start_text=start)[0] is None
    assert read_answer(spec, start + "\nYour username is invalid!", {}, start_text=start)[0] == "Your username is invalid!"
    # a line that was already on the start page proves nothing on a replay
    stale = make_answer_spec("Ready", "Ready", "Ready", {}, start_text="")
    assert read_answer(stale, "Ready", {}, start_text="Ready")[0] is None
    price = make_answer_spec("$18.50", "Cart total: $18.50", "Cart total: $18.50", {})
    assert read_answer(price, "Note: Cart total: $30.50 is shown below", {})[0] is None


def test_a_table_row_known_only_by_other_data_is_not_taken_for_the_answer(tmp_path, shop):
    """"1 James Linda" was learned; another year has "3 James Melissa" (set 12 answered that, and it was wrong)."""
    actor = Actor([{"steps": [("choose", ("combobox", "Year"), "1950"), ("click", ("button", "Go"), "")], "last": True,
                    "params": {"year": "1950"}},
                   {"read": {"answer": "Linda", "evidence": "1 James Linda"}},
                   {"read": {"answer": "Jennifer", "evidence": "1 Michael Jennifer"}},
                   {"read": {"answer": "Jessica", "evidence": "1 Michael Jessica"}}])
    eng = _eng(tmp_path, actor)
    task = "On {u}/ranks show the year {y} and tell me the most popular girls' name"
    first, again, other, third = _each(eng, actor, shop, "/ranks", task, {"y": "1950"}, {"y": "1950"}, {"y": "1975"}, {"y": "1995"})
    assert first[0].answer == again[0].answer == "Linda" and again[0].model_calls == 0, first[0].metadata
    assert other[0].answer == "Jennifer" and third[0].answer == "Jessica", (other[0].metadata, third[0].metadata)
    eng.close()


def test_a_number_the_task_gives_is_not_any_number_and_its_link_is_found_by_address(tmp_path, shop):
    """Set 13 read "4xx Client Error" on an exact repeat, because the learned "409 " fitted any number."""
    actor = Actor([{"steps": [("click", ("link", "409 Conflict"), "")], "last": True, "params": {"code": "409"}},
                   {"read": {"answer": "Conflict", "evidence": "409 Conflict"}}])
    eng = _eng(tmp_path, actor)
    first, again, other = _each(eng, actor, shop, "/codes", "On {u}/codes open the code {c} and tell me its name",
                                {"c": "409"}, {"c": "409"}, {"c": "425"})
    assert first[0].answer == again[0].answer == "Conflict" and again[0].model_calls == 0
    assert other[0].answer == "Too Early" and other[0].model_calls == 0, other[0].metadata
    assert other[0].metadata["trace"]["steps"][0]["how"] == "address"
    eng.close()


def test_an_address_with_a_number_is_not_used_for_another_word(tmp_path, shop):
    actor = Actor([{"steps": [("goto", None, f"{shop.url}/element/76/osmium")], "last": True, "params": {"element": "osmium"}},
                   {"read": {"answer": "1803", "evidence": "Found in 1803"}},
                   {"steps": [("goto", None, f"{shop.url}/element/74/tungsten")], "last": True, "params": {"element": "tungsten"}},
                   {"read": {"answer": "1783", "evidence": "Found in 1783"}}])
    eng = _eng(tmp_path, actor)
    first, again, other = _each(eng, actor, shop, "/elements", "On {u}/elements open {e} and tell me the year it was found",
                                {"e": "osmium"}, {"e": "osmium"}, {"e": "tungsten"})
    assert first[0].answer == again[0].answer == "1803" and again[0].model_calls == 0
    assert other[0].answer == "1783", other[0].metadata
    eng.close()
    assert pinned("https://x.org/element/76/{e}", "https://x.org/") and pinned("https://x.org/p/{e}-76.html", "https://x.org/")
    assert not pinned("https://x.org/3.12/library/{m}.html", "https://x.org/") and not pinned("https://x.org/s?q={e}&page=1", "https://x.org/")
    assert not pinned("https://x.org/list/5/{e}", "https://x.org/list/5/")


def test_a_page_that_does_not_name_what_was_asked_is_not_read():
    from compass.act_runner import ActionRunner

    class Page:
        start_text, start_url = "", "http://x/"
        said_numbers: list[str] = []
        state = staticmethod(lambda: ("http://x/76", "Osmium\nFound in 1803"))
        url = staticmethod(lambda: "http://x/76")
    skill = {"answer": {"kind": "pattern", "pre": "Found in ", "post": "", "named": ["e"]}, "steps": []}
    read = lambda e, exact: ActionRunner._read(Page, skill, Page.state()[1], {"e": e}, True, exact)[0]  # noqa: E731
    assert read("osmium", False) == "1803" and read("tungsten", False) is read("tungsten", True) is None  # also when the task is word for word the old one


def test_a_fact_is_found_by_its_label_and_never_by_place_alone(tmp_path, shop):
    actor = Actor([{"steps": [("click", ("link", "Ore"), "")], "last": True, "params": {"thing": "Ore"}},
                   {"read": {"answer": "Basic", "evidence": "Basic"}}, {"read": {"answer": "Rare", "evidence": "It is Rare."}}])
    eng = _eng(tmp_path, actor)
    first, orb, coin = _each(eng, actor, shop, "/things", "On {u}/things open the {t} and tell me its rarity",
                             {"t": "Ore"}, {"t": "Orb"}, {"t": "Coin"})
    assert first[0].answer == "Basic"
    assert orb[0].answer == "Exotic" and orb[0].model_calls == 0, orb[0].metadata  # its second fact is "Moon"
    assert coin[0].answer == "Rare" and coin[0].model_calls >= 1, coin[0].metadata  # its second fact is "Mint"
    eng.close()


def test_a_value_under_its_label_is_read_again(tmp_path, shop):
    actor = Actor([{"steps": [("click", ("link", "Orca"), "")], "last": True, "params": {"taxon": "Orca"}},
                   {"read": {"answer": "137102", "evidence": "TaxonID 137102"}}])
    eng = _eng(tmp_path, actor)
    first, again, other = _each(eng, actor, shop, "/taxa", "On {u}/taxa open {t} and tell me its TaxonID",
                                {"t": "Orca"}, {"t": "Orca"}, {"t": "Whale"})
    assert first[0].answer == again[0].answer == "137102" and again[0].model_calls == 0, again[0].metadata
    assert other[0].answer == "88" and other[0].model_calls == 0, other[0].metadata
    eng.close()
    assert line_below("Linda", "James Linda", "1\nJames\nLinda") == ("James", "Linda") and not asked_for(
        "James", "tell me the most popular name", {})  # data, not a label: never used


def test_a_counter_is_read_after_it_has_counted(shop):
    """The label was right, but the number was still the 0 from before the typing (a word counter answered 0)."""
    from compass.act_runner import ActionRunner

    def work(tab):
        spec = {"kind": "pattern", "pre": "Characters: ", "post": " in all", "fresh": True,
                "el": {"attr": "text", "sel": "#c", "label": "characters", "asked": True}}
        skill, read = {"answer": spec, "steps": []}, []
        stood = ActionRunner._stood(tab, skill, {})
        for text in ("", "north by west"):
            if text:
                box = next(e["i"] for e in tab.observe()["els"] if e["name"] == "Text")
                tab.act("fill", f'[data-compass-i="{box}"]', text)
                tab.wait_until(lambda _u, t: "Characters 13" in t or "Characters\t13" in t, 5.0)
            read.append(ActionRunner._read(tab, skill, tab.state()[1], {}, True, True, stood)[0])
        return stood, read
    stood, read = _on(shop, "/counter", work)
    assert set(stood) == {"0"} and read == [None, "13"]


def test_a_row_known_by_a_name_is_not_read_by_its_place(tmp_path, shop):
    """Set 13 gave the first row's price for a thing that stood in the second."""
    actor = Actor([{"steps": [("click", ("link", "Fish"), "")], "last": True, "params": {"group": "Fish", "item": "Spotted Koi"}},
                   {"read": {"answer": "$18.50", "evidence": "F-4 Spotted Koi (young) $18.50 Buy"}},
                   {"read": {"answer": "$58.50", "evidence": "C-9 Tailless Manx (old) $58.50 Buy"}}])
    eng = _eng(tmp_path, actor)
    first, again, other = _each(eng, actor, shop, "/pets", "On {u}/pets open {g} and tell me the price of the {i}",
                                {"g": "Fish", "i": "Spotted Koi"}, {"g": "Fish", "i": "Spotted Koi"}, {"g": "Cats", "i": "Tailless Manx"})
    assert first[0].answer == again[0].answer == "$18.50" and again[0].model_calls == 0
    assert other[0].answer == "$58.50", other[0].metadata
    eng.close()


def test_part_of_a_number_is_no_proof(tmp_path, shop):
    """A quote that ended in "1" was found in the page's "Ammo loaded: 16"."""
    assert whole_at("1", "Ammo loaded: 16") == -1 and whole_at("849 m", "8,849 m") == -1 and whole_at("8", "8,849 m") == -1
    assert whole_at("1", "16 of 1") == 6 and whole_at("98.6", "= 98.6°F") == 2 and whole_at("20", "10, 20, 30") == 4
    assert whole_at("1803", "Found in 1803") == 9 and whole_at("25", "$25.00") == 1
    actor = Actor([{"steps": [("goto", None, f"{shop.url}/element/76/osmium")], "last": True, "params": {"name": "osmium"}},
                   {"read": {"answer": "180", "evidence": "Found in 180"}},
                   {"done": True, "answer": "180", "evidence": "Found in 180"},
                   {"done": True, "answer": "1803", "evidence": "Found in 1803"}])
    eng = _eng(tmp_path, actor)
    got = _each(eng, actor, shop, "/elements", "On {u}/elements open {n} and tell me the year it was found", {"n": "osmium"})
    assert got[0][0].answer == "1803", got[0][0].metadata
    eng.close()


def test_a_link_out_of_reach_is_opened_by_its_address_and_hidden_ones_are_not_listed(shop):
    def work(tab):
        els = {e["name"]: f'[data-compass-i="{e["i"]}"]' for e in tab.observe()["els"]}
        t = time.monotonic()
        tab.act("click", els["Open the report"])
        return "Skip to search" in els, tab.state()[1], time.monotonic() - t
    listed, text, took = _on(shop, "/under", work)
    assert not listed and "Total: 77" in text and took < 8


def _on(shop, path, work):
    from atlas.compass import pageweb
    from compass.actions import Tab
    web = pageweb.Web(shop.url, commit_approved=True, deadline=time.monotonic() + 30, fresh=True)
    tab = Tab(web, f"{shop.url}{path}")
    try:
        return work(tab)
    finally:
        tab.close()
        web.close()


def test_a_wall_in_a_shadow_root_can_be_seen_and_answered(shop):
    def work(tab):
        els = {e["name"]: f'[data-compass-i="{e["i"]}"]' for e in tab.observe()["els"]}
        with pytest.raises(Exception, match="covered by 'We value your privacy"):
            tab.act("click", els["Work it out"])
        tab.act("click", tab.resolve({"role": "button", "name": "Accept all", "near": "", "cands": []})["sel"])
        tab.act("click", els["Work it out"])
        return tab.state()[1]
    assert "Ready: 42" in _on(shop, "/shadow-wall", work)


def test_lists_and_named_links_are_shown_behind_hundreds_of_menu_links(shop):
    """Set 14 got stuck on Serebii: only the first 160 controls were listed, the lists came after 400 links, and scrolling changed nothing."""
    def work(tab):
        tab.words = task_words("On https://x.test/menu choose Snorlax from the lists, then open the Zubrowka details of the menu thing")
        seen = tab.observe()
        tab.act("scroll", "", "More 450")
        return seen, [e["name"] for e in tab.observe()["els"]]
    seen, later = _on(shop, "/menus", work)
    lists = [e for e in seen["els"] if e["tag"] == "select"]
    assert len(seen["els"]) == MAX_ELEMENTS and len(lists) == 2 and lists[0]["options"][0] == "031 Snorlax"
    assert "(32 in all)" in render_observation(seen) and "Zubrowka details" in [e["name"] for e in seen["els"]]
    assert "More 450" in later and "More 450" not in [e["name"] for e in seen["els"]]


def test_an_answer_far_down_a_long_page_is_shown(shop):
    """On Serebii the answer stood 29,000 characters down; the model was shown 5,000 and scrolling showed no others."""
    def work(tab):
        tab.words = task_words("On https://x.test/deep tell me its classification")
        first = render_observation(tab.observe())
        tab.act("scroll", "", "Footer remark 250")
        return first, render_observation(tab.observe())
    first, later = _on(shop, "/deep", work)
    assert "Classification Height\nSleeping kind 2.1m" in first and "Footer remark 250" not in first and "Footer remark 250" in later
    assert len(later.split("PAGE TEXT:")[1]) < TEXT_CHARS + MORE_CHARS + 900
    assert excerpt("short", ["x"], 100) == "short"


def test_an_open_dialog_is_listed_first_on_a_crowded_page(shop):
    def work(tab):
        tab.act("click", tab.resolve({"role": "button", "name": "Open search", "near": "", "cands": []})["sel"])
        return [e["name"] for e in tab.observe()["els"]]
    assert _on(shop, "/crowded", work)[0] == "Search the shop"


def test_a_page_with_its_own_thing_called_map_can_be_read(shop):
    assert _on(shop, "/map", lambda tab: "Total: 12" in tab.state()[1] and "Total: 12" in tab.observe()["text"])


def test_blind_action_set_is_pinned():
    import hashlib

    data = json.loads((Path(__file__).resolve().parents[1] / "benchmarks" / "actions_v1" / "tasks.json").read_text(encoding="utf-8"))
    digest = hashlib.sha256(json.dumps(data["blind"], sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()
    assert digest == "5fb9f0183e0837bd49aabd51ae9b03f8958fa1f0ce683e04641d1c36ed56c138"
    assert len(data["blind"]) == 28 and len(data["dev"]) == 24
    v2 = json.loads((Path(__file__).resolve().parents[1] / "benchmarks" / "actions_v1" / "tasks_v2.json").read_text(encoding="utf-8"))
    digest2 = hashlib.sha256(json.dumps(v2["blind"], sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()
    assert digest2 == "19f76f675b74acef6fd9c7bdab3ec4c3548ac192697d1fdfa386a5ed5fd870ab"
    v3 = json.loads((Path(__file__).resolve().parents[1] / "benchmarks" / "actions_v1" / "tasks_v3.json").read_text(encoding="utf-8"))
    digest3 = hashlib.sha256(json.dumps(v3["blind"], sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()
    assert digest3 == "679c210c48b0bc7cc14e8e053015d9e216b825b372750fc7f105bd6d0d62199e"
    v4 = json.loads((Path(__file__).resolve().parents[1] / "benchmarks" / "actions_v1" / "tasks_v4.json").read_text(encoding="utf-8"))
    digest4 = hashlib.sha256(json.dumps(v4["blind"], sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()
    assert digest4 == "b03ff27025d96956f79db340e6ea2f65f67e82c9e30d00cfbaceec679e793fc1"
    v5 = json.loads((Path(__file__).resolve().parents[1] / "benchmarks" / "actions_v1" / "tasks_v5.json").read_text(encoding="utf-8"))
    digest5 = hashlib.sha256(json.dumps(v5["blind"], sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()
    assert digest5 == "d42ec377273c3de5c46726d2706dfb86e4a97f51bff8589706e3094448b6f617"
    v6 = json.loads((Path(__file__).resolve().parents[1] / "benchmarks" / "actions_v1" / "tasks_v6.json").read_text(encoding="utf-8"))
    digest6 = hashlib.sha256(json.dumps(v6["blind"], sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()
    assert digest6 == "985296e1d99c36af1ebc335cffc2316e28677ca771d7ce621bbf6f0ff5a58f03"
    v7 = json.loads((Path(__file__).resolve().parents[1] / "benchmarks" / "actions_v1" / "tasks_v7.json").read_text(encoding="utf-8"))
    digest7 = hashlib.sha256(json.dumps(v7["blind"], sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()
    assert digest7 == "b81de1506082d4479c90ba7de10ff8d2045134ee5f1f12700d74ff429ff2a762"
    v8 = json.loads((Path(__file__).resolve().parents[1] / "benchmarks" / "actions_v1" / "tasks_v8.json").read_text(encoding="utf-8"))
    digest8 = hashlib.sha256(json.dumps(v8["blind"], sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()
    assert digest8 == "8f0de6ba30c1fbd443aef83cadfadf04356de436bae7619da441908c4309af70"
    v9 = json.loads((Path(__file__).resolve().parents[1] / "benchmarks" / "actions_v1" / "tasks_v9.json").read_text(encoding="utf-8"))
    digest9 = hashlib.sha256(json.dumps(v9["blind"], sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()
    assert digest9 == "4f8198b93b2d1037b57342cc45e0b96ffb1770f95920d9cc89be78a28bdf4b9a"
    v10 = json.loads((Path(__file__).resolve().parents[1] / "benchmarks" / "actions_v1" / "tasks_v10.json").read_text(encoding="utf-8"))
    digest10 = hashlib.sha256(json.dumps(v10["blind"], sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()
    assert digest10 == "21e4cad4207ad31f310568abbe5f6e558b11537219a355782a3038ad077a2b1e"
    v11 = json.loads((Path(__file__).resolve().parents[1] / "benchmarks" / "actions_v1" / "tasks_v11.json").read_text(encoding="utf-8"))
    digest11 = hashlib.sha256(json.dumps(v11["blind"], sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()
    assert digest11 == "0b46b736582100c86cd2337a34210f851971f3815471b3308dd2667d11e8245c"
    v12 = json.loads((Path(__file__).resolve().parents[1] / "benchmarks" / "actions_v1" / "tasks_v12.json").read_text(encoding="utf-8"))
    digest12 = hashlib.sha256(json.dumps(v12["blind"], sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()
    assert digest12 == "62c745fde7a5a7b70b4ecf7fff1acbc587318a2d8d0d485ee4c085f47bcf2ba5"
    v13 = json.loads((Path(__file__).resolve().parents[1] / "benchmarks" / "actions_v1" / "tasks_v13.json").read_text(encoding="utf-8"))
    digest13 = hashlib.sha256(json.dumps(v13["blind"], sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()
    assert digest13 == "8d4562f4f59855872b9b13eadf62f5e6418f1483d8b5cc6a07cf3a261d8a424a"
    v14 = json.loads((Path(__file__).resolve().parents[1] / "benchmarks" / "actions_v1" / "tasks_v14.json").read_text(encoding="utf-8"))
    digest14 = hashlib.sha256(json.dumps(v14["blind"], sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()
    assert digest14 == "58aba97bc07e8f39be3d0025e523a302365aa9ac04bb223f0d30aba80da2adbb"
    v15 = json.loads((Path(__file__).resolve().parents[1] / "benchmarks" / "actions_v1" / "tasks_v15.json").read_text(encoding="utf-8"))
    digest15 = hashlib.sha256(json.dumps(v15["blind"], sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()
    assert digest15 == "2f8c7e680e37f468817134af6ef6855d48ae0835118ff65060d2a564449b6929"
    v16 = json.loads((Path(__file__).resolve().parents[1] / "benchmarks" / "actions_v1" / "tasks_v16.json").read_text(encoding="utf-8"))
    digest16 = hashlib.sha256(json.dumps(v16["blind"], sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()
    assert digest16 == "31da8af63797478e0870353501c78af8a5ebe60233651cec414960f7453c801a"
    assert len(v16["blind"]) == 94
    v17 = json.loads((Path(__file__).resolve().parents[1] / "benchmarks" / "actions_v1" / "tasks_v17.json").read_text(encoding="utf-8"))
    digest17 = hashlib.sha256(json.dumps(v17["blind"], sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()
    assert digest17 == "aa3684c95f02ddb314a566962034eb362723cae06c572fe46e279d1fd984b4ab"
    v18 = json.loads((Path(__file__).resolve().parents[1] / "benchmarks" / "actions_v1" / "tasks_v18.json").read_text(encoding="utf-8"))
    digest18 = hashlib.sha256(json.dumps(v18["blind"], sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()
    assert digest18 == "cfab7f8d8f95debc71d2610d831b1aecb149f4dc99729823535744e03fda60c0"
    v19 = json.loads((Path(__file__).resolve().parents[1] / "benchmarks" / "actions_v1" / "tasks_v19.json").read_text(encoding="utf-8"))
    digest19 = hashlib.sha256(json.dumps(v19["blind"], sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()
    assert digest19 == "421284b983e470a684c248214a489ee77dfedd913ae920d97075f65ff532619b"
    v20 = json.loads((Path(__file__).resolve().parents[1] / "benchmarks" / "actions_v1" / "tasks_v20.json").read_text(encoding="utf-8"))
    digest20 = hashlib.sha256(json.dumps(v20["blind"], sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()
    assert digest20 == "c290857ef115ed996373bb0ff18b6f4d6b30af5db270771d41eada694b0742f3"
    v21 = json.loads((Path(__file__).resolve().parents[1] / "benchmarks" / "actions_v1" / "tasks_v21.json").read_text(encoding="utf-8"))
    digest21 = hashlib.sha256(json.dumps(v21["blind"], sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()
    assert digest21 == "3508282d851b4b6b9d1e48e00506c84aa4fec8b5302ad793c22f018284a3eda8"
    v22 = json.loads((Path(__file__).resolve().parents[1] / "benchmarks" / "actions_v1" / "tasks_v22.json").read_text(encoding="utf-8"))
    digest22 = hashlib.sha256(json.dumps(v22["blind"], sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()
    assert digest22 == "ef9cb4bedba0d644b39e202430a449f16b3274f0a454344057d5b675e1c59a96"
    v23 = json.loads((Path(__file__).resolve().parents[1] / "benchmarks" / "actions_v1" / "tasks_v23.json").read_text(encoding="utf-8"))
    digest23 = hashlib.sha256(json.dumps(v23["blind"], sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()
    assert digest23 == "dbdd28696984ceff91d3a517c2a5c46ac18c7ade314c504fc5011542f65c17f7"
    v24 = json.loads((Path(__file__).resolve().parents[1] / "benchmarks" / "actions_v1" / "tasks_v24.json").read_text(encoding="utf-8"))
    digest24 = hashlib.sha256(json.dumps(v24["blind"], sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()
    assert digest24 == "18539e8edd76ac54a92c361cb017614283056d21483b5e41a4e939dad6bed92f"
    v25 = json.loads((Path(__file__).resolve().parents[1] / "benchmarks" / "actions_v1" / "tasks_v25.json").read_text(encoding="utf-8"))
    digest25 = hashlib.sha256(json.dumps(v25["blind"], sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()
    assert digest25 == "0622e8afb6e4a2231b4e4f1e6429a0346d04b618485e33e4b0c527d664e5f790"
    v26 = json.loads((Path(__file__).resolve().parents[1] / "benchmarks" / "actions_v1" / "tasks_v26.json").read_text(encoding="utf-8"))
    digest26 = hashlib.sha256(json.dumps(v26["blind"], sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()
    assert digest26 == "d070109f9130ae5f78c632815610d9ad33772934c94e0f3dc233037fbcde38e6"
    hard1 = json.loads((Path(__file__).resolve().parents[1] / "benchmarks" / "actions_v1" / "tasks_hard1.json").read_text(encoding="utf-8"))
    digest_hard1 = hashlib.sha256(json.dumps(hard1["blind"], sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()
    assert digest_hard1 == "3d6342f7ed886e31d03a991f7be2960698b4985416ffe9e54a5bdcbbf7e42b88"
    v27 = json.loads((Path(__file__).resolve().parents[1] / "benchmarks" / "actions_v1" / "tasks_v27.json").read_text(encoding="utf-8"))
    digest27 = hashlib.sha256(json.dumps(v27["blind"], sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()
    assert digest27 == "e31c50601f1ae0e75159054f0e5c45e20292775349ae641a7662a6a2ba6a83dd"
    v28 = json.loads((Path(__file__).resolve().parents[1] / "benchmarks" / "actions_v1" / "tasks_v28.json").read_text(encoding="utf-8"))
    digest28 = hashlib.sha256(json.dumps(v28["blind"], sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()
    assert digest28 == "5879a0938b420a8e751e90d1c8d21ff19be8a31b830e5a6f13d83d44716a02be"
    v29 = json.loads((Path(__file__).resolve().parents[1] / "benchmarks" / "actions_v1" / "tasks_v29.json").read_text(encoding="utf-8"))
    digest29 = hashlib.sha256(json.dumps(v29["blind"], sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()
    assert digest29 == "a2899fc278f7d6212028a06d91e437772e1002e6ab7fac8adca132925f84c261"
    v30 = json.loads((Path(__file__).resolve().parents[1] / "benchmarks" / "actions_v1" / "tasks_v30.json").read_text(encoding="utf-8"))
    digest30 = hashlib.sha256(json.dumps(v30["blind"], sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()
    assert digest30 == "625883a105bfc68e9b7e5562777611b7ad97ed8447fe940a615fe947d9858bb1"
    v31 = json.loads((Path(__file__).resolve().parents[1] / "benchmarks" / "actions_v1" / "tasks_v31.json").read_text(encoding="utf-8"))
    digest31 = hashlib.sha256(json.dumps(v31["blind"], sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()
    assert digest31 == "b1d01703bff8515df25b4d392ba1aba5bca986aaf3c76ebb42014d4115d971af"
    assert len(v17["blind"]) == 94


def test_templates_keep_the_host_and_compare_decoded_addresses():
    # a user name that is also part of the host name is not a gap in the host
    assert templatize("Log in at https://practice.example.com/login as practice", {"user": "practice"}) == \
        "Log in at https://practice.example.com/login as {user}"
    skill = route_skill(site="example.com", start_url="https://practice.example.com/login", task="as practice",
                        params={"user": "practice"}, steps=[], answer_spec={}, secret_params=set())
    assert skill["start_url"] == "https://practice.example.com/login"
    # an encoded value in an address matches the value typed
    tpl = templatize("/done?text=Compass+test&n=2", {"text": "Compass test"}, url=True)
    assert tpl == "/done?text={text}&n=2"
    assert _path_matches(tpl, "http://x/done?text=Hello+again&n=2", {"text": "Hello again"})
    assert not _path_matches(tpl, "http://x/done?text=Hello+again&n=2", {"text": "Other"})
    # a one-character value is a gap only as a whole piece of the address
    assert templatize("/laptops?page=3", {"page": "3"}, url=True) == "/laptops?page={page}"
    assert templatize("/v3/laptops?page=3", {"page": "3"}, url=True) == "/v3/laptops?page={page}"


def test_a_target_renamed_by_an_earlier_step_in_the_same_batch_is_still_saved(tmp_path, shop):
    task = f"On {shop.url}/samples add a sample, open the basket and tell me what it holds"
    actor = Actor([{"steps": [("click", ("button", "Add a sample"), ""), ("click", ("link", "Basket, empty"), "")],
                    "expect": "Basket holds 1 sample(s)", "answer": "Basket holds 1 sample(s)"}])
    eng = _eng(tmp_path, actor)
    r1 = eng.act(task, f"{shop.url}/samples", fallback=False)
    assert r1.ok and r1.learned, r1.metadata["trace"]
    r2 = eng.act(task, f"{shop.url}/samples", fallback=False)
    assert r2.ok and r2.model_calls == 0 and r2.answer == "Basket holds 1 sample(s)"
    eng.close()


def test_an_answer_read_by_position_follows_the_same_shaped_task(tmp_path, shop):
    task = "On {u}/lists open the {c} list from the sidebar and tell me the second item"
    actor = Actor([{"steps": [("click", ("link", "Fruit"), "")], "expect": "Quince", "answer": "Quince",
                    "params": {"list": "Fruit"}}])
    eng = _eng(tmp_path, actor)
    r1 = eng.act(task.format(u=shop.url, c="Fruit"), f"{shop.url}/lists", fallback=False)
    assert r1.ok and r1.answer == "Quince"
    r2 = eng.act(task.format(u=shop.url, c="Tools"), f"{shop.url}/lists", fallback=False)
    assert r2.ok and r2.answer == "Chisel" and r2.model_calls == 0
    assert r2.metadata["trace"]["steps"][-1]["how"] in ("position", "beside")
    eng.close()


def test_a_link_chosen_by_a_task_value_may_open_an_address_with_another_id(tmp_path, shop):
    task = "On {u}/catalogue open the {p}, add it to the cart and tell me the cart total"
    actor = Actor([{"steps": [("click", ("link", "Steel Bottle"), "")]},
                   {"steps": [("click", ("button", "Add to cart"), "")], "expect": "Cart total: $18.50", "answer": "$18.50",
                    "params": {"product": "Steel Bottle"}}])
    eng = _eng(tmp_path, actor)
    assert eng.act(task.format(u=shop.url, p="Steel Bottle"), f"{shop.url}/catalogue", commit_approved=True, fallback=False).ok
    r = eng.act(task.format(u=shop.url, p="Camp Mug"), f"{shop.url}/catalogue", commit_approved=True, fallback=False)
    assert r.ok and r.answer == "$9.75" and r.model_calls == 0  # /item?id=p2 was recorded; /item?id=p6 is right here
    assert _path_matches("/item?id=p2", "http://x/item?id=p6", {}, ids_follow=True)
    assert not _path_matches("/item?id=p2", "http://x/item?id=p6", {})
    assert not _path_matches("/item?id=p2", "http://x/cart?id=p6", {}, ids_follow=True)
    eng.close()


def test_a_password_the_page_shows_is_read_there_on_replay_and_never_stored(tmp_path, shop):
    task = f"Sign in at {shop.url}/demo-login with the demo account shown on the page and tell me the message"
    actor = Actor([{"steps": [("fill", ("textbox", "User"), "guest"), ("fill", ("textbox", "Password"), "tulip-88"),
                              ("click", ("button", "Enter"), "")],
                    "expect": "Demo sign-in worked.", "answer": "Demo sign-in worked."}])
    eng = _eng(tmp_path, actor)
    r1 = eng.act(task, f"{shop.url}/demo-login", commit_approved=True, fallback=False)
    assert r1.ok and r1.learned
    r2 = eng.act(task, f"{shop.url}/demo-login", commit_approved=True, fallback=False)
    assert r2.ok and r2.model_calls == 0 and r2.answer == "Demo sign-in worked."
    eng.close()
    assert b"tulip-88" not in (tmp_path / "c.sqlite").read_bytes()
    assert "tulip-88" not in json.dumps(r1.metadata["trace"]) + json.dumps(r2.metadata["trace"])


def test_a_route_that_ignores_a_value_never_replays_for_another_value(tmp_path, shop):
    # every card starts with the same badge, so "near" must be the product name, and the route must follow it
    task = "On {u}/cards add the {p} to the cart and tell me the cart subtotal"
    actor = Actor([{"steps": [("click", ("button", "Add to cart", "Skater Hoodie"), "")], "expect": "SUBTOTAL $ 25.90",
                    "answer": "$ 25.90", "params": {"product": "Skater Hoodie"}}])
    eng = _eng(tmp_path, actor)
    r1 = eng.act(task.format(u=shop.url, p="Skater Hoodie"), f"{shop.url}/cards", fallback=False)
    assert r1.ok and r1.answer == "$ 25.90"
    r2 = eng.act(task.format(u=shop.url, p="Blue Tee"), f"{shop.url}/cards", fallback=False)
    assert r2.ok and r2.answer == "$ 9.00" and r2.model_calls == 0  # the click follows the product name
    eng.close()

    # a route whose value only shows up in what the page says afterwards is good for its own task only
    blind = {"steps": [{"verb": "click", "target": {"role": "button", "name": "Add to cart", "near": "Free shipping"},
                        "value": "", "before": "/cards", "after": {"appear": ["{product} in bag"]}}],
             "params": ["product"], "start_url": "http://x/cards"}
    assert acting_params(blind) == set()
    blind["steps"][0]["target"]["near"] = "{product}"
    assert acting_params(blind) == {"product"}


def test_a_line_that_was_already_there_does_not_prove_a_step():
    step = {"after": {"appear": ["Blue Tee"]}}
    listing = "Free shipping\nBlue Tee\n$9.00\nAdd to cart"
    assert not check_after(step, "http://x/cards", listing + "\nSUBTOTAL $ 13.25", {}, before_text=listing)
    step2 = {"after": {"appear": ["{product} in bag"]}}
    assert check_after(step2, "http://x/cards", listing + "\nBlue Tee in bag", {"product": "Blue Tee"}, before_text=listing)
    counter = {"after": {"appear": ["Items in cart: 1"]}}
    assert check_after(counter, "http://x/", "Items in cart: 2", {}, before_text="Items in cart: 1")


def test_a_search_result_named_by_the_task_replays_for_another_name_without_the_model(tmp_path, shop):
    # results repeat a name (an older listing at another price), the product page address is a slug of the name
    task = "On {u}/find search for {p}, open the {p} page and tell me its product code"
    actor = Actor([{"steps": [("fill", ("textbox", "Search products"), "Steel Bottle"), ("click", ("button", "Find"), "")]},
                   {"steps": [("click", ("link", "Steel Bottle"), "")]},
                   {"done": True, "answer": "CODE-P27", "evidence": "Product code: CODE-P27", "params": {"product": "Steel Bottle"}}])
    eng = _eng(tmp_path, actor)
    r1 = eng.act(task.format(u=shop.url, p="Steel Bottle"), f"{shop.url}/find", fallback=False)
    assert r1.ok and r1.learned and r1.answer == "CODE-P27"
    r2 = eng.act(task.format(u=shop.url, p="Steel Bottle"), f"{shop.url}/find", fallback=False)
    assert r2.ok and r2.model_calls == 0 and r2.answer == "CODE-P27"  # /steel-bottle is filled back as a slug
    r3 = eng.act(task.format(u=shop.url, p="Camp Mug"), f"{shop.url}/find", fallback=False)
    assert r3.ok and r3.model_calls == 0 and r3.answer == "CODE-P67"  # the first "Camp Mug", as the route took the first
    eng.close()


def test_slugs_gaps_and_selectors_with_task_values():
    assert templatize("/htc-touch-hd?route=p&search=HTC+Touch+HD", {"q": "HTC Touch HD"}, url=True) == "/{q:slug}?route=p&search={q}"
    assert _path_matches("/{q:slug}?route=p&search={q}", "http://x/canon-eos-5d?route=p&search=Canon+EOS+5D", {"q": "Canon EOS 5D"})
    assert not _path_matches("/{q:slug}?route=p&search={q}", "http://x/nikon-d300?route=p&search=Canon+EOS+5D", {"q": "Canon EOS 5D"})
    # a value never lands inside a gap made for another (user name "user", password "user")
    both = {"username": "user", "password": "user"}
    assert templatize("/ok.html?username=user&password=user", both, url=True) == "/ok.html?username={username}&password={username}"
    assert "{{" not in templatize("#username", both)
    assert not value_in("#username", both) and value_in('a[href="/x?search=HTC+Touch+HD"]', {"q": "HTC Touch HD"})
    assert _param_for("user", both, password=True, used={"username"}) == "password"
    assert _param_for("user", both, password=False, used=set()) == "username"


def test_a_password_in_an_address_never_reaches_a_trace():
    t = Trace(hide=["s3cr et"])
    t.add(verb="click", url="http://x/ok.html?username=bob&password=s3cr+et", ok=True)
    t.turns.append({"seen": "http://x/ok.html?password=s3cr%20et"})
    d = json.dumps(t.to_dict())
    assert "s3cr" not in d and "username=bob" in d


def test_session_ids_in_the_query_and_opaque_ids_in_the_path():
    # a session id differs on every visit; the recorded page is the same
    rec = "/products/{q:slug}?_pos=1&_sid=a6bae056f&_ss=r"
    assert _path_matches(rec, "http://x/products/noir-jacket?_pos=1&_sid=b1469e1ed&_ss=r", {"q": "Noir jacket"})
    assert not _path_matches(rec, "http://x/products/noir-jacket?_pos=2&_sid=b1469e1ed&_ss=r", {"q": "Noir jacket"})
    # a product a task value picked may have an opaque id; nothing else about the address may change
    assert _path_matches("/product/01MA376DD82H7RJXE9H21XRYBP", "http://x/product/01MA376DD4J1QMEYV0ND5WZ8S9", {}, ids_follow=True)
    assert not _path_matches("/product/01MA376DD82H7RJXE9H21XRYBP", "http://x/product/01MA376DD4J1QMEYV0ND5WZ8S9", {})
    assert not _path_matches("/product/01MA376DD82H7RJXE9H21XRYBP", "http://x/category/01MA376DD4J1QMEYV0ND5WZ8S9", {}, ids_follow=True)


def test_a_card_named_by_the_task_value_is_found_when_its_text_grows_and_never_by_a_longer_name(tmp_path, shop):
    task = "On {u}/tools search for {s}, open the {n} page and tell me its price"
    actor = Actor([{"steps": [("fill", ("textbox", "Search tools"), "pliers"), ("click", ("button", "Search"), "")]},
                   {"steps": [("click", ("link", "Slip Joint Pliers A B C $9.17"), "")]},
                   {"done": True, "answer": "$9.17", "evidence": "$9.17", "params": {"search": "pliers", "product": "Slip Joint Pliers"}}])
    eng = _eng(tmp_path, actor)
    assert eng.act(task.format(u=shop.url, s="pliers", n="Slip Joint Pliers"), f"{shop.url}/tools", fallback=False).learned
    r = eng.act(task.format(u=shop.url, s="pliers", n="Long Nose Pliers"), f"{shop.url}/tools", fallback=False)
    assert r.ok and r.model_calls == 0 and r.answer == "$14.24"  # its card also says "Out of stock"; its id is opaque
    r = eng.act(task.format(u=shop.url, s="hammer", n="Claw Hammer"), f"{shop.url}/tools", fallback=False)
    assert r.ok and r.model_calls == 0 and r.answer == "$11.48"  # not "Claw Hammer with Grip", listed first
    eng.close()


def test_a_button_chosen_by_the_task_may_show_its_own_message(tmp_path, shop):
    task = "On {u}/sounds click the {a} button and tell me the message it shows"
    actor = Actor([{"steps": [("click", ("button", "Cat"), "")], "expect": "Meow!", "answer": "Meow!", "params": {"animal": "Cat"}}])
    eng = _eng(tmp_path, actor)
    assert eng.act(task.format(u=shop.url, a="Cat"), f"{shop.url}/sounds", fallback=False).learned
    r = eng.act(task.format(u=shop.url, a="Dog"), f"{shop.url}/sounds", fallback=False)
    assert r.ok and r.model_calls == 0 and r.answer == "Woof!"
    eng.close()


def test_a_filter_that_listens_for_keys_sees_a_filled_value(tmp_path, shop):
    task = "On {u}/keyfilter type {q} into the book filter and tell me the author of the first book still shown"
    actor = Actor([{"steps": [("fill", ("textbox", "Filter books"), "java")], "done": False},
                   {"done": True, "answer": "Ravi Mehta", "evidence": "Ravi Mehta", "params": {"q": "java"}},
                   {"done": True, "answer": "Mia Holt", "evidence": "Mia Holt"}])
    eng = _eng(tmp_path, actor)
    r1 = eng.act(task.format(u=shop.url, q="java"), f"{shop.url}/keyfilter", fallback=False)
    assert r1.ok and r1.answer == "Ravi Mehta" and r1.learned
    r2 = eng.act(task.format(u=shop.url, q="agile"), f"{shop.url}/keyfilter", fallback=False)
    steps = r2.metadata["trace"]["steps"]
    assert steps[0]["verb"] == "fill" and steps[0]["check"] == "passed"  # the filled value filtered the list
    # the learned answer sat in the 2nd book, now hidden: its text is never read; the first book still shown is
    assert r2.ok and r2.answer == "Mia Holt"
    eng.close()


def _mcp_call(tmp_path):
    import asyncio

    from atlas.compass.connector import Connector
    from atlas.compass.memory_store import MemoryStore
    from compass.mcp_server import build_mcp
    from compass.store import CompassStore

    class _Port:
        def sweep(self, ttl_s):
            return []

        def close_all(self):
            pass

    store = CompassStore(tmp_path / "c.sqlite")
    mcp = build_mcp(Connector(MemoryStore(tmp_path / "m.db"), _Port()), store)  # type: ignore[arg-type]

    def call(tool: str, **args):
        out = asyncio.run(mcp.call_tool(tool, args))
        head, _, page = out.content[0].text.partition("\n")  # one line of JSON, then the page as it is
        return {**json.loads(head), **({"page": page} if page else {})}
    return call, store


def _el(page: str, role: str, name: str) -> int:
    hit = [e for e in _els(page) if e["role"] == role and e["name"].lower() == name.lower()]
    assert hit, f"no {role} {name!r} in:\n{page}"
    return hit[0]["i"]


def test_an_mcp_client_drives_a_task_with_no_key_and_the_repeat_needs_no_model(tmp_path, shop):
    call, store = _mcp_call(tmp_path)
    task = f"Sign in at {shop.url}/login as alice with password orchid-42 and tell me the greeting"
    s = call("act_start", task=task, start_url=f"{shop.url}/login", allow_sends=True)
    assert s["status"] == "driving", s
    page = s["page"]
    out = call("act_step", session_id=s["session_id"], steps=[
        {"verb": "fill", "el": _el(page, "textbox", "User name"), "value": "alice"},
        {"verb": "fill", "el": _el(page, "textbox", "Password"), "value": "orchid-42"},
        {"verb": "click", "el": _el(page, "button", "Sign in"), "value": ""}])
    assert out["ok"] and "Welcome back, alice!" in out["page"], out
    bad = call("act_done", session_id=s["session_id"], answer="Hello", evidence="Hello there")
    assert not bad["ok"] and "not proven" in bad["error"]  # a line that is not on the page proves nothing
    done = call("act_done", session_id=s["session_id"], answer="Welcome back, alice!", evidence="Welcome back, alice!",
                params=[{"name": "username", "value": "alice"}, {"name": "password", "value": "orchid-42"}])
    assert done["ok"] and done["saved"] and done["by"] == "you", done
    again = call("act_start", task=task, start_url=f"{shop.url}/login", allow_sends=True)
    assert again["status"] == "verified" and again["answer"] == "Welcome back, alice!" and again["by"] == "saved route"
    other = call("act_start", task=task.replace("alice", "bob").replace("orchid-42", "maple-17"),
                 start_url=f"{shop.url}/login", allow_sends=True)
    assert other["status"] == "verified" and other["answer"] == "Welcome back, bob!", other
    store.close()
    assert b"orchid-42" not in (tmp_path / "c.sqlite").read_bytes()


def test_a_password_the_mcp_client_did_not_name_is_still_a_gap_and_the_steps_are_saved(tmp_path, shop):
    call, store = _mcp_call(tmp_path)
    task = f"Sign in at {shop.url}/login as alice with password orchid-42 and tell me the greeting"
    s = call("act_start", task=task, start_url=f"{shop.url}/login", allow_sends=True)
    call("act_step", session_id=s["session_id"], steps=[
        {"verb": "fill", "el": _el(s["page"], "textbox", "User name"), "value": "alice"},
        {"verb": "fill", "el": _el(s["page"], "textbox", "Password"), "value": "orchid-42"},
        {"verb": "click", "el": _el(s["page"], "button", "Sign in"), "value": ""}])
    done = call("act_done", session_id=s["session_id"], answer="Welcome back, alice!", evidence="Welcome back, alice!")
    assert done["ok"] and done["saved"], done
    again = call("act_start", task=task, start_url=f"{shop.url}/login", allow_sends=True)
    assert again["status"] == "verified" and again["by"] == "saved route", again
    store.close()
    assert b"orchid-42" not in (tmp_path / "c.sqlite").read_bytes()


def test_an_mcp_client_maps_a_reworded_task_onto_a_saved_route_and_sends_need_approval(tmp_path, shop):
    call, store = _mcp_call(tmp_path)
    task = f"Sign in at {shop.url}/login as alice with password orchid-42 and tell me the greeting"
    s = call("act_start", task=task, start_url=f"{shop.url}/login")
    out = call("act_step", session_id=s["session_id"], steps=[
        {"verb": "fill", "el": _el(s["page"], "textbox", "User name"), "value": "alice"},
        {"verb": "fill", "el": _el(s["page"], "textbox", "Password"), "value": "orchid-42"},
        {"verb": "click", "el": _el(s["page"], "button", "Sign in"), "value": ""}])
    assert out["status"] == "approval_required"  # the form posts: nothing is sent without the user's say-so
    s = call("act_start", task=task, start_url=f"{shop.url}/login", allow_sends=True)
    call("act_step", session_id=s["session_id"], steps=[
        {"verb": "fill", "el": _el(s["page"], "textbox", "User name"), "value": "alice"},
        {"verb": "fill", "el": _el(s["page"], "textbox", "Password"), "value": "orchid-42"},
        {"verb": "click", "el": _el(s["page"], "button", "Sign in"), "value": ""}])
    done = call("act_done", session_id=s["session_id"], answer="Welcome back, alice!", evidence="Welcome back, alice!",
                params=[{"name": "username", "value": "alice"}, {"name": "password", "value": "orchid-42"}])
    reworded = f"Using the account bob (password maple-17), log into {shop.url}/login; what does it greet me with?"
    s2 = call("act_start", task=reworded, start_url=f"{shop.url}/login", allow_sends=True)
    assert s2["status"] == "driving" and s2["saved_routes"][0]["skill_id"]
    call("act_close", session_id=s2["session_id"])
    r = call("act_start", task=reworded, start_url=f"{shop.url}/login", allow_sends=True,
             skill_id=s2["saved_routes"][0]["skill_id"], values={"username": "bob", "password": "maple-17"})
    assert r["status"] == "verified" and r["answer"] == "Welcome back, bob!" and r["by"] == "saved route", r
    wrong = call("act_start", task=reworded, start_url=f"{shop.url}/login", allow_sends=True,
                 skill_id=done.get("skill_id") or s2["saved_routes"][0]["skill_id"], values={"username": "carol", "password": "x"})
    assert wrong["status"] == "error"  # values must be copied from the task
    store.close()


def _twice(tmp_path, shop, path: str, task: str, turns: list[dict], first: str, task2: str = "", second: str = ""):
    """Learn on the first task, then repeat it (and a same-shaped one) with no model."""
    eng = _eng(tmp_path, Actor(turns))
    r1 = eng.act(task, f"{shop.url}{path}", fallback=False)
    assert r1.ok and r1.answer == first and r1.learned, (r1.reason, r1.metadata.get("trace"))
    r2 = eng.act(task, f"{shop.url}{path}", fallback=False)
    assert r2.ok and r2.model_calls == 0 and r2.answer == first, (r2.reason, r2.metadata.get("trace"))
    if task2:
        r3 = eng.act(task2, f"{shop.url}{path}", fallback=False)
        assert r3.ok and r3.model_calls == 0 and r3.answer == second, (r3.reason, r3.metadata.get("trace"))
    eng.close()


def test_hover_opens_a_menu_and_the_route_replays(tmp_path, shop):
    t = "On {u}/menu open {p} from the Products menu and tell me its price"
    _twice(tmp_path, shop, "/menu", t.format(u=shop.url, p="Wool Socks"), [
        {"steps": [("hover", ("button", "Products"), "")]},
        {"steps": [("click", ("link", "Wool Socks"), "")]},
        {"done": True, "answer": "$12.00", "evidence": "Price $12.00", "params": {"product": "Wool Socks"}}],
        "$12.00", t.format(u=shop.url, p="Head Torch"), "$27.25")


def test_buttons_made_of_divs_and_covered_checkboxes_work_and_replay(tmp_path, shop):
    t = "On {u}/phones show only {b} phones, add {p} to the bag and tell me the subtotal"
    _twice(tmp_path, shop, "/phones", t.format(u=shop.url, b="Acme", p="Acme Two"), [
        {"steps": [("check", ("checkbox", "Acme"), "")]},
        {"steps": [("click", ("button", "Add to cart", "Acme Two"), "")]},
        {"done": True, "answer": "$299.00", "evidence": "Bag subtotal: $299.00", "params": {"brand": "Acme", "phone": "Acme Two"}}],
        "$299.00", t.format(u=shop.url, b="Orbit", p="Orbit Mini"), "$149.00")


def test_drawings_with_a_click_handler_are_listed_and_replay(tmp_path, shop):
    t = "On {u}/cups add a {d} and tell me the total"
    _twice(tmp_path, shop, "/cups", t.format(u=shop.url, d="Latte"), [
        {"steps": [("click", ("button", "Latte"), "")]},
        {"done": True, "answer": "$4.00", "evidence": "Total: $4.00", "params": {"drink": "Latte"}}],
        "$4.00", t.format(u=shop.url, d="Mocha"), "$5.00")


def test_links_with_no_address_are_listed_and_replay(tmp_path, shop):
    t = "On {u}/sweets add {s} to the basket and tell me the total"
    _twice(tmp_path, shop, "/sweets", t.format(u=shop.url, s="Nerds"), [
        {"steps": [("click", ("link", "Add to basket", "Nerds"), "")]},
        {"done": True, "answer": "$0.60", "evidence": "Basket total: $0.60", "params": {"sweet": "Nerds"}}],
        "$0.60", t.format(u=shop.url, s="Bon Bons"), "$1.00")


def test_a_run_that_gets_nowhere_hands_over_early(tmp_path, shop):
    asked = []

    def hand_over(task, url, **kw):
        asked.append(task)
        return FallbackOutcome(ok=True, answer="$0.60", visited_urls=[], final_url=url, elapsed_s=0.1, model_calls=1, usd=0.0)
    actor = Actor([{"steps": [("press", None, "Tab")]} for _ in range(12)])
    eng = _eng(tmp_path, actor)
    r = eng.act(f"On {shop.url}/sweets add Nerds to the basket and tell me the total", f"{shop.url}/sweets",
                fallback_runner=hand_over, commit_approved=True)
    assert r.source == "browser_use_fallback" and len(asked) == 1
    assert actor.calls == 3 and r.metadata["trace"]["failure"] == "stuck"
    eng.close()


def test_filling_a_long_form_turn_by_turn_is_not_getting_nowhere(tmp_path, shop):
    fills = [{"steps": [("fill", ("textbox", "Filter books"), v)]} for v in ("a", "b", "c", "d", "e")]
    actor = Actor([*fills, {"impossible": "enough"}])
    eng = _eng(tmp_path, actor)
    r = eng.act(f"On {shop.url}/keyfilter try some letters", f"{shop.url}/keyfilter", fallback=False)
    assert actor.calls == 6 and r.metadata["trace"]["failure"] == "gave_up"
    eng.close()


def test_a_visitor_counter_is_not_something_sent(tmp_path, shop):
    """Giving up after only a page's own statistics were posted still hands over; a real form post never does."""
    asked = []

    def hand_over(task, url, **kw):
        asked.append(task)
        return FallbackOutcome(ok=True, answer="$4.00", visited_urls=[], final_url=url, elapsed_s=0.1, model_calls=1, usd=0.0)
    eng = _eng(tmp_path, Actor([{"impossible": "nothing to click"}]))
    r = eng.act(f"On {shop.url}/cups add a Latte and tell me the total", f"{shop.url}/cups", commit_approved=True,
                fallback_runner=hand_over)
    assert r.source == "browser_use_fallback" and len(asked) == 1 and r.metadata["trace"]["sent"] == []
    eng.close()


def test_scrolling_loads_more_and_the_route_replays(tmp_path, shop):
    task = f"On {shop.url}/feed scroll until story 12 shows and tell me its title"
    _twice(tmp_path, shop, "/feed", task, [
        {"steps": [("scroll", None, "down"), ("scroll", None, "down"), ("scroll", None, "down")]},
        {"done": True, "answer": "Story 12: Rivers of the north", "evidence": "Story 12: Rivers of the north"}],
        "Story 12: Rivers of the north")


def test_a_link_that_opens_a_new_tab_is_followed(tmp_path, shop):
    task = f"On {shop.url}/popup open the torch in a new tab and tell me its price"
    _twice(tmp_path, shop, "/popup", task, [
        {"steps": [("click", ("link", "Open the torch in a new tab"), "")]},
        {"done": True, "answer": "$27.25", "evidence": "Price $27.25"}], "$27.25")


def test_tabs_can_be_switched_and_closed(tmp_path, shop):
    task = f"On {shop.url}/popup open the jacket, go back to the first tab, open the torch and tell me both prices"
    _twice(tmp_path, shop, "/popup", task, [
        {"steps": [("click", ("button", "Open the jacket"), "")]},
        {"steps": [("keep", None, "jacket = $89.90"), ("close_tab", None, "")]},
        {"steps": [("click", ("link", "Open the torch in a new tab"), "")]},
        {"done": True, "table": {"names": ["jacket", "torch"], "rows": [["$89.90", "$27.25"]]}}],
        "jacket: $89.90\ntorch: $27.25")


def test_alerts_and_confirms_are_accepted_and_read(tmp_path, shop):
    task = f"On {shop.url}/alerts show my code and tell me what it is"
    _twice(tmp_path, shop, "/alerts", task, [
        {"steps": [("click", ("button", "Show my code"), "")]},
        {"done": True, "answer": "4417", "evidence": "Dialog: Your code is 4417"}], "4417")
    task = f"On {shop.url}/alerts delete the draft and tell me the result"
    _twice(tmp_path / "b", shop, "/alerts", task, [
        {"steps": [("click", ("button", "Delete draft"), "")]},
        {"done": True, "answer": "Draft deleted", "evidence": "Draft deleted"}], "Draft deleted")


def test_a_form_inside_a_frame_is_filled_and_replays_for_another_value(tmp_path, shop):
    t = "On {u}/framed apply the coupon {c} and tell me the result"
    _twice(tmp_path, shop, "/framed", t.format(u=shop.url, c="SAVE10"), [
        {"steps": [("fill", ("textbox", "Coupon code"), "SAVE10"), ("click", ("button", "Apply"), "")]},
        {"done": True, "answer": "Coupon SAVE10 applied", "evidence": "Coupon SAVE10 applied", "params": {"coupon": "SAVE10"}}],
        "Coupon SAVE10 applied", t.format(u=shop.url, c="WINTER5"), "Coupon WINTER5 applied")


def test_a_file_named_in_the_task_is_uploaded_and_no_other(tmp_path, shop):
    (tmp_path / "notes.txt").write_text("hello", encoding="utf-8")
    (tmp_path / "plan.txt").write_text("hello world", encoding="utf-8")
    t = "On {u}/upload choose the file {f} and tell me what the page says"
    f1, f2 = str(tmp_path / "notes.txt"), str(tmp_path / "plan.txt")
    _twice(tmp_path, shop, "/upload", t.format(u=shop.url, f=f1), [
        {"steps": [("upload", ("textbox", "Choose a file"), f1)]},
        {"done": True, "answer": "Selected: notes.txt (5 bytes)", "evidence": "Selected: notes.txt (5 bytes)",
         "params": {"file": f1}}], "Selected: notes.txt (5 bytes)")
    eng = _eng(tmp_path / "x", Actor([{"steps": [("upload", ("textbox", "Choose a file"), f2)]},
                                      {"impossible": "stop"}]))
    r = eng.act(t.format(u=shop.url, f=f1), f"{shop.url}/upload", fallback=False)
    assert not r.ok and "named in the task" in json.dumps(r.metadata["trace"])  # a file the task did not name: refused
    eng.close()


def test_drag_and_drop_onto_a_control_or_a_place_named_by_text(tmp_path, shop):
    t = "On {u}/board move {c} to Done and tell me what the board says"
    _twice(tmp_path, shop, "/board", t.format(u=shop.url, c="Fix login bug"), [
        {"steps": [("drag", ("button", "Fix login bug"), "Done")]},
        {"done": True, "answer": "Fix login bug moved to Done", "evidence": "Fix login bug moved to Done",
         "params": {"card": "Fix login bug"}}],
        "Fix login bug moved to Done", t.format(u=shop.url, c="Write release notes"), "Write release notes moved to Done")
    t = "On {u}/board drag Fix login bug onto Write release notes and tell me what the board says"
    _twice(tmp_path / "b", shop, "/board", t.format(u=shop.url), [
        {"steps": [("drag", ("button", "Fix login bug"), ("button", "Write release notes"))]},
        {"done": True, "answer": "Fix login bug moved to To do", "evidence": "Fix login bug moved to To do"}],
        "Fix login bug moved to To do")


def test_back_returns_to_the_last_page(tmp_path, shop):
    task = f"On {shop.url}/catalogue open the Steel Bottle, go back, open the Camp Mug and tell me both prices"
    _twice(tmp_path, shop, "/catalogue", task, [
        {"steps": [("click", ("link", "Steel Bottle"), "")]},
        {"steps": [("keep", None, "Steel Bottle = $18.50"), ("back", None, "")]},
        {"steps": [("click", ("link", "Camp Mug"), "")]},
        {"done": True, "table": {"names": ["bottle", "mug"], "rows": [["$18.50", "$9.75"]]}}],
        "bottle: $18.50\nmug: $9.75")


# ---- fewer model calls, and no wrong answer for it ----------------------------------------------------------------------


def _each(eng, actor, shop, path: str, task: str, *runs: dict, **kw):
    """Run the same-shaped task once per dict of values; (result, model calls) for each."""
    out = []
    for vals in runs:
        before = actor.calls
        out.append((eng.act(task.format(u=shop.url, **vals), f"{shop.url}{path}", fallback=False, **kw), actor.calls - before))
    return out


def test_a_button_is_found_by_the_product_in_its_card_not_by_the_price_next_to_it(tmp_path, shop):
    actor = Actor([{"steps": [("click", ("button", "Add to cart", "$13.25"), "")], "expect": "Bag subtotal: {answer}", "answer": "$0.00",
                    "params": {"product": "Cactus Tee"}}, {"impossible": "there is no Green Tee"}])
    eng = _eng(tmp_path, actor)
    first, blue, green = _each(eng, actor, shop, "/priced", "On {u}/priced add the {p} to the cart and tell me the subtotal",
                                {"p": "Cactus Tee"}, {"p": "Blue Tee"}, {"p": "Green Tee"})
    assert first[0].answer == "$13.25" and first[1] == 1  # read where the model said it would be, not the made-up "$0.00"
    assert blue[0].ok and blue[0].answer == "$9.00" and blue[1] == 0
    steps = green[0].metadata["trace"]["steps"]
    assert not green[0].ok and steps[0]["check"] == "target_missing"  # no other card's button is pressed
    eng.close()


def test_the_line_the_model_expects_is_read_only_when_beyond_doubt():
    old = "Cart\nTotal: $0.00\nSort by price: low to high"
    assert expected_line("Total: {answer}", "$1.00", old, "Cart\nTotal: $18.50") == ("$18.50", "Total: $18.50")
    assert expected_line("Subtotal {answer}", "$1.00", old, "Cart\nSubtotal:\n$18.50\nCheckout") == ("$18.50", "$18.50")
    assert expected_line("Total: {answer}", "$1.00", old, old) is None  # it was there before the steps
    assert expected_line("Total: {answer}", "$1.00", old, "Total: $18.50\nTotal: $20.00") is None  # two readings
    assert expected_line("Total: {answer}", "$1.00", old, "Total: unknown") is None  # no number
    crew = "Michael Bradsell\nEditor\nJim Howe\nFirst Assistant Editor\nEditor Emeritus"
    assert expected_line("{answer} Editor", "Jane Doe", old, crew) is None and expected_line("Editor {answer}", "Jane Doe", old, crew) is None  # set 26
    assert expected_line("Editor: {answer}", "Jane Doe", old, "Editor\nEditor: Jim Howe") == ("Jim Howe", "Editor: Jim Howe")
    assert expected_line("Editor {answer}", "Jane Doe", old, "Editor:\nJim Howe\nEditor Emeritus") is None
    assert expected_line("{answer}", "$1.00", old, "$18.50") is None and expected_line("$ {answer}", "1", old, "$ 18.50") is None
    assert expected_line("Subtotal {answer}", "$1.00", old, "Subtotal\n2 x Polo") is None  # a heading over something else
    assert expected_line("Total: $18.50", "$18.50", old, "Total: $18.50") is None  # no gap: the exact-line check does it


def test_a_choice_sent_as_a_code_in_the_address_replays_for_another_choice(tmp_path, shop):
    actor = Actor([{"steps": [("fill", ("textbox", "Name"), "Ada"), ("choose", ("combobox", "Size"), "Small"),
                              ("click", ("button", "Order"), "")], "expect": "Order received", "answer": "Order received",
                    "params": {"name": "Ada", "size": "Small"}}])
    eng = _eng(tmp_path, actor)
    _, again = _each(eng, actor, shop, "/sizes", "On {u}/sizes enter the name {n}, choose {s}, press the button and tell me what it says",
                      {"n": "Ada", "s": "Small"}, {"n": "Grace", "s": "Large"}, commit_approved=True)
    assert again[0].ok and again[0].answer == "Order received" and again[1] == 0  # size=2, learned with size=1
    assert _path_matches("/sent?who={n}&size={*}", "http://x/sent?who=Grace&size=2", {"n": "Grace"})
    assert not _path_matches("/sent?who={n}&size={*}", "http://x/sent?who=Ada&size=2", {"n": "Grace"})
    assert not _path_matches("/sent?who={n}&size={*}", "http://x/sent?who=Grace", {"n": "Grace"})
    eng.close()


def test_a_title_cut_short_is_read_in_full(tmp_path, shop):
    actor = Actor([{"steps": [("click", ("button", "Poetry"), "")], "expect": "Short Poems", "answer": "Short Poems",
                    "params": {"shelf": "Poetry"}}])
    eng = _eng(tmp_path, actor)
    _, again = _each(eng, actor, shop, "/shelves", "On {u}/shelves open the {c} shelf and tell me the first title",
                      {"c": "Poetry"}, {"c": "Humor"})
    assert again[0].answer == "Old School (Diary of a Kid)" and again[1] == 0
    eng.close()


def test_the_first_one_still_shown_is_counted_among_those_shown(tmp_path, shop):
    task = "On {u}/keyfilter type {q} into the book filter and tell me the author of the first book still shown"
    fill = lambda v, who: [{"steps": [("fill", ("textbox", "Filter books"), v)]},  # noqa: E731
                           {"done": True, "answer": who, "evidence": who, "params": {"q": v}}]
    actor = Actor(fill("cucumber", "Tom Reyes"))
    eng = _eng(tmp_path, actor)
    _, agile = _each(eng, actor, shop, "/keyfilter", task, {"q": "cucumber"}, {"q": "agile"})
    assert agile[0].answer == "Mia Holt" and agile[1] == 0  # another row, the first one shown
    eng.close()
    # learned on the second row; now the first and second both show: the second author is on the page and is wrong
    (tmp_path / "b").mkdir()
    actor = Actor([*fill("java", "Ravi Mehta"), {"done": True, "answer": "Ada Lane", "evidence": "Ada Lane"}])
    eng = _eng(tmp_path / "b", actor)
    _, testing = _each(eng, actor, shop, "/keyfilter", task, {"q": "java"}, {"q": "testing"})
    assert testing[0].answer == "Ada Lane" and testing[1] == 1  # in doubt, so the model looked
    eng.close()


def test_an_answer_in_the_row_of_what_the_task_names_follows_the_name(tmp_path, shop):
    actor = Actor([{"steps": [("scroll", None, "down")]},
                   {"done": True, "answer": "$18.50", "evidence": "$18.50", "params": {"item": "Steel Bottle"}},
                   {"impossible": "no Tent"}])
    eng = _eng(tmp_path, actor)
    first, mug, tent = _each(eng, actor, shop, "/prices", "On {u}/prices scroll down until the {p} shows and tell me its price",
                              {"p": "Steel Bottle"}, {"p": "Camp Mug"}, {"p": "Tent"})
    assert first[0].learned and mug[0].answer == "$9.75" and mug[1] == 0
    assert not tent[0].ok and tent[1] == 1  # "$18.50" is on the page and is not the price of a tent
    eng.close()
    unmarked = {"steps": [{"verb": "click", "target": {"role": "button", "name": "Add to cart", "near": "$18.50"}, "value": ""}],
                "answer": {"beside": {"param": "item", "up": 1, "rel": "i"}}}
    assert acting_params(unmarked) == set()  # that click may have been about the item: never for another one


def test_something_that_only_looks_like_text_can_be_clicked_and_replays(tmp_path, shop):
    actor = Actor([{"steps": [("click", None, "Grab it")]}, {"steps": [("click", None, "Grab it @ Nerds")],
                                                          "expect": "Basket total: {answer}", "answer": "$1.23", "params": {"sweet": "Nerds"}}])
    eng = _eng(tmp_path, actor)
    first, again = _each(eng, actor, shop, "/quiet", "On {u}/quiet put the {p} in the basket and tell me the total",
                          {"p": "Nerds"}, {"p": "Bon Bons"})
    assert first[0].answer == "$0.60" and "2 places say that" in actor.seen[1]
    assert again[0].answer == "$1.00" and again[1] == 0
    eng.close()


def test_a_page_that_wakes_up_slowly_is_waited_for_without_the_model(tmp_path, shop):
    nap = {"steps": [("wait", None, "0.2")]}
    actor = Actor([nap, nap, {"done": True, "answer": "sunny", "evidence": "Today: sunny"}])
    eng = _eng(tmp_path, actor)
    r = eng.act(f"On {shop.url}/asleep tell me the weather", f"{shop.url}/asleep", fallback=False)
    assert r.answer == "sunny" and actor.calls == 3
    eng.close()


def test_a_tab_that_opens_late_is_still_followed_on_a_replay(tmp_path, shop):
    actor = Actor([{"steps": [("click", ("button", "Open"), ""), ("wait", None, "1.5")]},
                   {"done": True, "answer": "$27.25", "evidence": "Price $27.25"}])
    eng = _eng(tmp_path, actor)
    _, again = _each(eng, actor, shop, "/late-tab", "On {u}/late-tab open it and tell me the price", {}, {})
    assert again[0].answer == "$27.25" and again[1] == 0
    eng.close()


def test_a_kind_of_task_compass_got_stuck_on_goes_straight_to_browser_use_next_time(tmp_path, shop):
    handed = []

    def hand_over(task, url, **kw):
        handed.append(task)
        return FallbackOutcome(ok=True, answer="$4.00", visited_urls=[], final_url=url, elapsed_s=0.1, model_calls=1, usd=0.0)
    actor = Actor([{"impossible": "nothing to click"}, {"impossible": "other task"}])
    eng = _eng(tmp_path, actor)
    ask = lambda t: eng.act(t, f"{shop.url}/cups", fallback_runner=hand_over, commit_approved=True)  # noqa: E731
    task = "On {u}/cups add a {c} to the order and tell me the new total it shows"
    ask(task.format(u=shop.url, c="Latte"))
    r = ask(task.format(u=shop.url, c="Mocha"))
    assert actor.calls == 1 and len(handed) == 2 and r.metadata["trace"]["failure"] == "known_stuck"
    ask(f"On {shop.url}/cups read the page heading")  # another kind of task there is tried as usual
    assert actor.calls == 2
    db = (tmp_path / "c.sqlite").read_bytes()
    assert b"Latte" not in db and b"Mocha" not in db  # only hashes of its words are kept
    eng.close()


def test_short_values_slugs_and_variant_ids():
    skill = route_skill(site="x", start_url="http://x/l3", task="On http://x/l3 go to page 3 of the laptops", params={"page": "3"},
                        steps=[{"verb": "click", "target": {"name": "{page}"}}], answer_spec={}, secret_params=set())
    assert skill["summary"] == "On http://x/l3 go to page {page} of the laptops"
    twice = route_skill(site="x", start_url="http://x/", task="open page 3 and tell me line 3", params={"page": "3"}, steps=[],
                        answer_spec={}, secret_params=set())
    assert "{page}" not in twice["summary"]  # which 3 is meant is not known
    assert _path_matches("/{p}?search={p}", "http://x/ipod-nano?search=iPod+Nano", {"p": "iPod Nano"})
    rec = "/i?id=9&variant=22&rewrite={p:slug}"
    assert _path_matches(rec, "http://x/i?id=6&rewrite=red-mug", {"p": "Red Mug"}, ids_follow=True)
    assert not _path_matches(rec, "http://x/i?id=6&rewrite=red-cup", {"p": "Red Mug"}, ids_follow=True)
    assert not _path_matches(rec, "http://x/i?id=9&rewrite=red-mug", {"p": "Red Mug"})


def test_a_filter_that_answers_late_is_waited_for_and_an_old_line_proves_nothing(tmp_path, shop):
    task = "On {u}/keyfilter?slow=1 type {q} into the book filter and tell me the author of the first book still shown"
    actor = Actor([{"steps": [("fill", ("textbox", "Filter books"), "field")], "expect": "Ada Lane", "answer": "Ada Lane"},
                   {"done": True, "answer": "Ada Lane", "evidence": "Ada Lane", "params": {"q": "field"}}])
    eng = _eng(tmp_path, actor)
    first, agile = _each(eng, actor, shop, "/keyfilter?slow=1", task, {"q": "field"}, {"q": "agile"})
    assert first[1] == 2  # "Ada Lane" stood there before anything was typed: the model looked again
    assert agile[0].answer == "Mia Holt" and agile[1] == 0
    eng.close()


def test_a_cut_title_in_the_row_of_the_named_thing_is_read_in_full(tmp_path, shop):
    actor = Actor([{"steps": [("click", ("button", "Show one"), "")]},
                   {"done": True, "answer": "Short Poems", "evidence": "Short Poems", "params": {"shelf": "One"}}])
    eng = _eng(tmp_path, actor)
    _, two = _each(eng, actor, shop, "/rows", "On {u}/rows show shelf {c} and tell me its title", {"c": "One"}, {"c": "Two"})
    assert two[0].answer == "Old School (Diary of a Kid)" and two[1] == 0
    eng.close()


def test_a_route_that_jumps_to_one_products_address_is_never_used_for_another_product(tmp_path, shop):
    actor = Actor([{"steps": [("click", ("link", "Steel Bottle"), "")]}, {"steps": [("goto", None, f"{shop.url}/item?id=p2")]},
                   {"done": True, "answer": "$18.50", "evidence": "Price $18.50", "params": {"product": "Steel Bottle"}},
                   {"steps": [("click", ("link", "Camp Mug"), "")], "expect": "Price {answer}", "answer": "$1.00"}])
    eng = _eng(tmp_path, actor)
    first, same, mug = _each(eng, actor, shop, "/catalogue", "On {u}/catalogue open the {p} and tell me its price",
                             {"p": "Steel Bottle"}, {"p": "Steel Bottle"}, {"p": "Camp Mug"})
    assert first[0].learned and same[0].answer == "$18.50" and same[1] == 0
    assert mug[0].answer == "$9.75" and mug[1] >= 1
    eng.close()
    cart = {"steps": [{"verb": "click", "target": {"name": "Add {p}"}}, {"verb": "goto", "value": "http://x/cart"}]}
    assert acting_params(cart) == {"p"}  # a fixed page about no one thing is fine


def test_a_control_next_to_the_named_thing_is_never_swapped_for_the_only_other_one(tmp_path, shop):
    actor = Actor([{"steps": [("click", ("button", "Open", "Shelf 1"), "")], "expect": "Opened shelf 1", "answer": "Opened shelf 1",
                    "params": {"shelf": "Shelf 1"}}, {"impossible": "there is no such shelf"}])
    eng = _eng(tmp_path, actor)
    _, other = _each(eng, actor, shop, "/one-shelf", "On {u}/one-shelf open {s} and tell me what it says", {"s": "Shelf 1"}, {"s": "Shelf 2"})
    assert not other[0].ok and other[0].metadata["trace"]["steps"][0]["check"] == "target_missing"
    eng.close()


def test_a_search_is_saved_though_its_button_is_drawn_again_and_one_hit_opens_at_once(tmp_path, shop):
    find = lambda q: {"steps": [("fill", ("textbox", "Seek products"), q), ("click", ("button", "Seek"), "")], "last": True,  # noqa: E731
                      "params": {"product": q}}
    price = lambda v: {"read": {"answer": v, "evidence": f"Price {v}"}}  # noqa: E731
    actor = Actor([find("Wool Socks"), price("$12.00"), price("$9.75")])
    eng = _eng(tmp_path, actor)
    task = "On {u}/seek search for {p}, open its page and tell me its price"
    first, same, mug, part = _each(eng, actor, shop, "/seek", task, {"p": "Wool Socks"}, {"p": "Wool Socks"}, {"p": "Head Torch"},
                                   {"p": "Camp"})
    assert first[0].learned and first[0].answer == "$12.00" and first[1] == 1 and len(actor.reads) == 2
    assert same[0].answer == "$12.00" and same[1] == 0 and same[0].model_calls == 0
    assert mug[0].answer == "$27.25" and mug[0].model_calls == 0  # /item?id=p4, learned on /item?id=p3
    # "Camp" opens the Camp Mug. No line says just "Camp", so the saved steps do not vouch for it: a model reads the page
    assert part[0].answer == "$9.75" and part[0].model_calls == 1 and part[0].metadata["replay_failed"]["why"] == "no_change"
    eng.close()


def test_the_small_call_that_reads_the_result_is_checked_like_any_claim(tmp_path, shop):
    task = f"On {shop.url}/search?q=e find the Head Torch, open it and tell me its price"
    go = {"steps": [("goto", None, f"{shop.url}/item?id=p4")], "last": True}
    look = {"done": True, "answer": "$27.25", "evidence": "Price $27.25"}
    actor = Actor([go, {"read": {"answer": "$99.00", "evidence": "Price $99.00"}}, look])  # not on the page: the main model looks
    eng = _eng(tmp_path, actor)
    r = eng.act(task, f"{shop.url}/search?q=e", fallback=False)
    assert r.answer == "$27.25" and actor.calls == 2 and len(actor.reads) == 1
    assert "[0]" not in actor.reads[0] and "goto" in actor.reads[0]  # the text and what was done, not the list of elements
    eng.close()
    (tmp_path / "b").mkdir()
    actor = Actor([{"steps": [("press", None, "Shift")], "last": True}, {"impossible": "stop"}])
    eng = _eng(tmp_path / "b", actor)
    eng.act(task, f"{shop.url}/search?q=e", fallback=False)
    assert actor.reads == []  # nothing changed, so there is nothing to read
    eng.close()


def test_input_written_to_the_prompt_cache_is_charged_at_its_own_rate():
    from compass.spend import extract_usage, price_usd
    usage = {"usage": {"input_tokens": 3000, "output_tokens": 100, "input_tokens_details": {"cached_tokens": 1000, "cache_write_tokens": 2000}}}
    inp, cached, out, written = extract_usage(usage)
    assert price_usd("gpt-6.1-sol", inp, out, cached, written) == pytest.approx((2000 * 2.5 + 1000 * 0.1 + 100 * 10) / 1e6)


def test_a_search_box_that_comes_back_different_and_its_suggestions_replay(tmp_path, shop):
    task = "On {u}/seek search for {p}, open its page and tell me its price"
    # Enter in a box that was drawn again (now with suggestions) when it was typed in
    actor = Actor([{"steps": [("fill", ("textbox", "Seek products"), "Wool Socks"), ("press", ("textbox", "Seek products"), "Enter")],
                    "expect": "Price {answer}", "answer": "$1.00", "params": {"product": "Wool Socks"}}])
    eng = _eng(tmp_path, actor)
    first, torch = _each(eng, actor, shop, "/seek", task, {"p": "Wool Socks"}, {"p": "Head Torch"})
    assert first[0].learned and first[0].answer == "$12.00" and torch[0].answer == "$27.25" and torch[0].model_calls == 0
    eng.close()
    # a suggestion says the name, then a description that differs for each
    (tmp_path / "b").mkdir()
    actor = Actor([{"steps": [("fill", ("textbox", "Seek products"), "Wool Socks")]},
                   {"steps": [("click", ("link", "Wool Socks For trip 2"), "")], "expect": "Price {answer}", "answer": "$1.00",
                    "params": {"product": "Wool Socks"}}, {"impossible": "no such thing"}])
    eng = _eng(tmp_path / "b", actor)
    first, torch, part = _each(eng, actor, shop, "/seek", task, {"p": "Wool Socks"}, {"p": "Head Torch"}, {"p": "Camp"})
    assert first[0].learned and torch[0].answer == "$27.25" and torch[0].model_calls == 0
    assert not part[0].ok  # the one suggestion is the Camp Mug: not what was asked for
    eng.close()
    assert templatize("/wiki/Mount_Kenya", {"q": "Mount Kenya"}, url=True) == "/wiki/{q}"
    assert _path_matches("/wiki/{q}", "http://x/wiki/Ben_Nevis", {"q": "Ben Nevis"})
    assert not _path_matches("/wiki/{q}", "http://x/wiki/Ben_Nevis_(hill)", {"q": "Ben Nevis"})


def test_an_answer_that_shows_a_moment_later_is_waited_for(tmp_path, shop):
    actor = Actor([{"steps": [("click", ("button", "Add", "Tent"), "")], "last": True, "params": {"item": "Tent"}},
                   {"read": {"sleep": 1.3}}, {"read": {"answer": "$80.00", "evidence": "Basket total: $80.00"}}])
    eng = _eng(tmp_path, actor)
    first, same, stove = _each(eng, actor, shop, "/slow-basket", "On {u}/slow-basket add the {p} and tell me the basket total",
                               {"p": "Tent"}, {"p": "Tent"}, {"p": "Stove"})
    assert first[0].answer == "$80.00" and same[0].answer == "$80.00" and stove[0].answer == "$35.00"
    assert first[0].model_calls == 3 and "Adding..." in actor.reads[0]  # not sure, and the page moved on: asked once more
    assert same[0].source.endswith("exact_replay") and same[0].model_calls <= 1 and stove[0].model_calls <= 1  # at most a question asked while it waited
    eng.close()


def test_a_word_that_steers_nothing_stays_a_word_and_only_the_same_word_matches(tmp_path, shop):
    actor = Actor([{"steps": [("click", ("link", "Steel Bottle"), "")], "last": True, "params": {"item": "Steel Bottle", "part": "price"}},
                   {"read": {"answer": "$18.50", "evidence": "Price $18.50"}}, {"impossible": "only the price is known"}])
    eng = _eng(tmp_path, actor)
    task = "On {u}/catalogue open the {p} and tell me the {w} shown"
    first, mug, name = _each(eng, actor, shop, "/catalogue", task, {"p": "Steel Bottle", "w": "price"}, {"p": "Camp Mug", "w": "price"},
                             {"p": "Camp Mug", "w": "weight"})
    assert first[0].learned and mug[0].answer == "$9.75" and mug[0].model_calls == 0
    assert not name[0].ok and name[0].source != "action_template_replay"  # another word there: never answered with the price
    skill = {"fixed": ["second"]}
    assert says_fixed(skill, "tell me the Second laptop") and not says_fixed(skill, "tell me the third laptop, in seconds")
    eng.close()


def test_a_title_the_page_cuts_short_is_not_accepted_from_the_small_call(tmp_path, shop):
    actor = Actor([{"steps": [("click", ("button", "Humor"), "")], "last": True},
                   {"read": {"answer": "Old School (Di ...", "evidence": "Old School (Di ..."}}, {"impossible": "stop"}])
    eng = _eng(tmp_path, actor)
    r = eng.act(f"On {shop.url}/shelves open the Humor shelf and tell me the first title", f"{shop.url}/shelves", fallback=False)
    assert not r.ok and actor.calls == 2
    eng.close()


def test_footnote_marks_at_the_end_of_a_line_may_differ():
    spec = make_answer_spec("5,199 m", "Elevation 5,199 m (17,057 ft)[1]", "Elevation 5,199 m (17,057 ft)[1]", {})
    assert read_answer(spec, "Elevation 5,642 m (18,510 ft)[1][2][3]", {})[0] == "5,642 m"
    assert read_answer(spec, "Elevation 5,642 m (18,510 ft) above the sea", {})[0] is None


def test_a_result_shown_in_a_text_box_is_an_answer_and_typed_text_is_not(tmp_path, shop):
    t = "On {u}/encode encode the text {w} and tell me the result"
    _twice(tmp_path, shop, "/encode", t.format(u=shop.url, w="Hello"), [
        {"steps": [("fill", ("textbox", "Text"), "Hello"), ("click", ("button", "Encode"), "")]},
        {"done": True, "answer": "Hello", "evidence": 'Box "Text": Hello'},  # what was typed proves nothing
        {"done": True, "answer": "SGVsbG8=", "evidence": 'Box "Result": SGVsbG8=', "params": {"text": "Hello"}}],
        "SGVsbG8=", t.format(u=shop.url, w="Ship it"), "U2hpcCBpdA==")


def test_a_page_that_freezes_ends_the_run_soon_and_the_next_run_gets_another_browser(tmp_path, shop, monkeypatch):
    monkeypatch.setattr("compass.actions.CALL_S", 1.0)
    monkeypatch.setattr("compass.actions.ACT_S", 2.0)
    eng = _eng(tmp_path, Actor([{"steps": [("click", ("button", "Work"), "")]}]))
    t0 = time.monotonic()
    r = eng.act(f"On {shop.url}/freeze press Work and tell me the state", f"{shop.url}/freeze", fallback=False)
    assert not r.ok and r.metadata["trace"]["failure"] == "frozen" and time.monotonic() - t0 < 5
    eng.close()
    (tmp_path / "b").mkdir()
    t0 = time.monotonic()
    _twice(tmp_path / "b", shop, "/sweets", f"On {shop.url}/sweets add Nerds to the basket and tell me the total", [
        {"steps": [("click", ("link", "Add to basket", "Nerds"), "")]},
        {"done": True, "answer": "$0.60", "evidence": "Basket total: $0.60", "params": {"sweet": "Nerds"}}], "$0.60")


def test_a_host_that_is_slow_to_look_up_does_not_hold_up_the_page(monkeypatch):
    from atlas.compass import pageweb
    real = pageweb.public_addresses

    def lookup(host, *a, **k):
        if host == "ads.slow.example":
            time.sleep(6)
        return real(host, *a, **k)
    monkeypatch.setattr(pageweb, "public_addresses", lookup)
    shop = ShopFixture()
    try:
        web = pageweb.Web(shop.url, commit_approved=True, deadline=time.monotonic() + 30, fresh=True)
        from compass.actions import Tab
        tab = Tab(web, f"{shop.url}/advert")
        t0 = time.monotonic()
        tab.act("click", tab.resolve({"role": "button", "name": "Go", "near": "", "cands": []})["sel"])
        assert "Done now" in tab.state()[1] and time.monotonic() - t0 < 3.5
        tab.close()
        web.close()
    finally:
        shop.close()


def test_the_page_a_named_link_points_to_is_the_right_one_whatever_its_address(tmp_path, shop):
    actor = Actor([{"steps": [("click", ("link", "Men's Pine Lodge"), "")]},
                   {"steps": [("click", ("button", "Hold for $1,120.00"), "")], "expect": "Held at {answer}", "answer": "$0.00",
                    "params": {"lodge": "Men's Pine Lodge"}}, {"impossible": "fault"}, {"impossible": "asks to sign in"}])
    eng = _eng(tmp_path, actor)
    first, hut, barn, den = _each(eng, actor, shop, "/lodges", "On {u}/lodges open {p}, hold it and tell me the price it is held at",
                                  {"p": "Men's Pine Lodge"}, {"p": "The Sea Hut"}, {"p": "Old Barn"}, {"p": "Members' Den"})
    assert first[0].learned and hut[0].answer == "$95.50" and hut[0].model_calls == 0, hut[0].metadata
    assert not barn[0].ok and barn[0].metadata["replay_failed"]["why"] == "no_change"  # the link leads to a fault
    assert not den[0].ok and den[0].metadata["replay_failed"]["why"] == "no_change"  # another kind of page
    eng.close()


def test_a_choice_whose_sign_changes_and_a_line_that_holds_the_answer(tmp_path, shop):
    t = "On {u}/money show the price in {c} and tell me the price"
    _twice(tmp_path, shop, "/money", t.format(u=shop.url, c="Euro"), [
        {"steps": [("click", ("button", "\u20ac Euro"), "")], "expect": "Price now {answer}", "answer": "$0.00",
         "params": {"currency": "Euro"}}], "\u20ac9.00", t.format(u=shop.url, c="Pound Sterling"), "\u00a38.00")


def test_lists_that_offer_the_same_units_and_a_unit_in_the_plural(tmp_path, shop):
    t = "On {u}/units convert {n} {a} to {b} and tell me the result"
    _twice(tmp_path, shop, "/units", t.format(u=shop.url, n=125, a="Mile", b="Metre"), [
        {"steps": [("choose", ("combobox", "from"), "Mile"), ("choose", ("combobox", "to"), "Metre"),
                   ("fill", ("textbox", "Amount"), "125"), ("click", ("button", "Convert"), "")], "expect": "That is {answer}",
         "answer": "1.0", "params": {"amount": "125", "from_unit": "Mile", "to_unit": "Metre"}}],
        "201168.00", t.format(u=shop.url, n=700, a="Yards", b="Metre"), "640.08")


def test_enter_goes_to_the_box_just_typed_in_though_it_is_named_anew_and_examples_are_no_values(tmp_path, shop):
    t = "On {u}/shy search for {p}, open it and tell me its price"
    for k, word in enumerate(("Wool Socks", "psd")):
        (tmp_path / str(k)).mkdir()
        eng = _eng(tmp_path / str(k), Actor([
            {"steps": [("fill", ("textbox", "Search (e.g. psd, docx)"), word), ("press", ("textbox", "Search (e.g. psd, docx)"), "Enter")],
             "expect": "{answer} results for " + word, "answer": "1", "params": {"q": word}}]))
        r = eng.act(t.format(u=shop.url, p=word), f"{shop.url}/shy", fallback=False)
        step = eng.store.action_skills_for_site(r.metadata["trace"]["site"])[0]["steps"][0]
        assert r.learned and step["target"]["name"] == "Search (e.g. psd, docx)" and step["value"] == "{q}"
        again = eng.act(t.format(u=shop.url, p="Steel Bottle"), f"{shop.url}/shy", fallback=False)
        assert again.model_calls == 0 and again.ok, again.metadata
        eng.close()


def test_a_result_already_on_the_page_is_read_again_without_the_model_but_only_for_the_same_task(tmp_path, shop):
    actor = Actor([{"done": True, "answer": "Bag is empty", "evidence": "Bag is empty"}, {"impossible": "another task"}])
    eng = _eng(tmp_path, actor)
    first, same, other = _each(eng, actor, shop, "/priced", "On {u}/priced tell me what the {w} says", {"w": "bag"}, {"w": "bag"}, {"w": "till"})
    assert first[0].ok and same[0].ok and same[0].model_calls == 0 and not other[0].ok
    eng.close()


def test_a_reworded_task_reads_the_same_place_only_when_it_asks_for_the_same_one():
    from compass.actions import same_option, same_place_asked, went_to
    link = {"verb": "click", "target": {"name": "{p}"}, "after": {"url": "/x/{p:slug}"}}
    skill = {"summary": "On https://s.test/2 open {p} and tell me its price", "steps": [link]}
    assert same_place_asked(skill, "Find Blue Tee 2 at https://s.test/2, what does it cost?", {"p": "Blue Tee 2"})
    assert not same_place_asked(skill, "Find Blue Tee, what does the second size cost?", {"p": "Blue Tee"})
    assert not same_place_asked(skill, "Find Blue Tee, what does it cost without tax?", {"p": "Blue Tee"})
    assert not same_place_asked({**skill, "steps": [link, {"verb": "click", "target": {"name": "More"}, "after": {"url": "/y"}}]},
                                "what does Blue Tee cost?", {"p": "Blue Tee"})
    a, b = "https://s.test/x/mens-tee", "https://s.test/list"
    assert went_to(a, "/x/{p:slug}", b, a + "?size=1") and not went_to(a, "/x/{p:slug}", b, "https://s.test/login")
    assert not went_to(a, "/x/{p:slug}/more", b, a) and not went_to(b, "/list", b, b)
    assert not went_to(a + "?id=2", "/x/{p:slug}", b, a + "?id=3") and not went_to(a, "/x/{p:slug}", b, "https://t.test/x/mens-tee")
    assert same_option("Yard", "Yards") and same_option("Extra Large", "extra large") and not same_option("Large", "Extra Large")


def test_a_click_under_a_cookie_wall_says_so_at_once_and_adverts_do_not_hold_up_the_rest(tmp_path, shop):
    work = ("click", ("button", "Work it out"), "")
    done = {"expect": "Ready: {answer}", "answer": "42"}
    actor = Actor([{"steps": [work]}, {"steps": [("click", ("button", "Close"), ""), work], **done}])
    eng = _eng(tmp_path, actor)
    t0 = time.monotonic()
    r = eng.act(f"On {shop.url}/grown-up work it out and tell me the number", f"{shop.url}/grown-up", fallback=False)
    assert r.ok and r.answer == "42" and time.monotonic() - t0 < 7, r.metadata
    assert "Are you over 18?" in actor.seen[1] and "covered by" in actor.seen[1]  # not a cookie notice: for the model to answer
    eng.close()
    (tmp_path / "b").mkdir()
    eng = _eng(tmp_path / "b", Actor([{"steps": [work], **done}]))
    task = f"On {shop.url}/restless work it out and tell me the number"
    assert eng.act(task, f"{shop.url}/restless", fallback=False).learned
    again = eng.act(task, f"{shop.url}/restless", fallback=False)
    assert again.ok and again.model_calls == 0 and again.metadata["trace"]["elapsed_s"] < 4, again.metadata
    eng.close()


@pytest.mark.parametrize("page,button", [("walled", "Accept all"), ("shadow-wall", "Accept all"), ("notice", "Reject all")])
def test_a_cookie_notice_over_a_button_is_closed_without_the_model(tmp_path, shop, page, button):
    eng = _eng(tmp_path, Actor([{"steps": [("click", ("button", "Work it out"), "")], "expect": "Ready: {answer}", "answer": "1"}]))
    for calls in (1, 0):
        r = eng.act(f"On {shop.url}/{page} work it out and tell me the number", f"{shop.url}/{page}", fallback=False)
        assert r.ok and r.answer == "42" and r.model_calls == calls, r.metadata
        done = [(s["target"] or {}).get("name") for s in r.metadata["trace"]["steps"] if s["check"] != "error"]
        assert done == [button, "Work it out"], r.metadata
    eng.close()


def test_a_cookie_notice_that_was_not_there_before_is_closed_on_a_replay(tmp_path, shop, monkeypatch):
    from benchmarks.actions_v1.fixture import EXTRA_PAGES

    title, body = EXTRA_PAGES["/notice"]
    monkeypatch.setitem(EXTRA_PAGES, "/notice", (title, body.partition("<div id=w>")[0]))
    eng = _eng(tmp_path, Actor([{"steps": [("click", ("button", "Work it out"), "")], "expect": "Ready: {answer}", "answer": "1"}]))
    task = f"On {shop.url}/notice work it out and tell me the number"
    assert eng.act(task, f"{shop.url}/notice", fallback=False).learned
    monkeypatch.setitem(EXTRA_PAGES, "/notice", (title, body))
    r = eng.act(task, f"{shop.url}/notice", fallback=False)
    assert r.ok and r.answer == "42" and r.model_calls == 0, r.metadata
    assert r.metadata["trace"]["steps"][0]["closed"] == "Reject all", r.metadata
    eng.close()


def test_a_number_given_with_the_unit_that_stands_further_on_is_proven(tmp_path, shop):
    eng = _eng(tmp_path, Actor([{"done": True, "answer": "297 mm", "evidence": "A3 297 x 420 mm"}]))
    r = eng.act(f"On {shop.url}/paper tell me the width of A3 paper in mm", f"{shop.url}/paper", fallback=False)
    assert r.ok and r.answer == "297" and r.model_calls == 1, r.metadata
    eng.close()
    for answer, line, want in (("29 mm", "A3 297 x 420 mm", "29 mm"), ("297 cm", "A3 297 x 420 mm", "297 cm"), ("5 km", "Distance 5 km", "5 km"),
                               ("420 mm", "A3 297 x 420 mm", "420 mm"), ("2019", "May 2019", "2019"), ("297 m", "A3 297 x 420 mm", "297 m")):
        assert without_unit(answer, line) == want, answer


def test_a_number_with_examples_in_brackets_is_read_for_another_value(tmp_path, shop):
    t = "On {u}/moons open {p} and tell me how many moons it has"
    _twice(tmp_path, shop, "/moons", t.format(u=shop.url, p="Saturn"), [
        {"steps": [("click", ("link", "Saturn"), "")]},
        {"done": True, "answer": "274", "evidence": "Moons: 274 (Titan, Rhea)", "params": {"planet": "Saturn"}}],
        "274", t.format(u=shop.url, p="Neptune"), "14")


def test_a_place_in_a_list_proves_nothing_when_the_label_under_it_is_another(tmp_path, shop):
    task = "On {u}/symbols open {s} and tell me the state bird"
    actor = Actor([{"steps": [("click", ("link", "Utah"), "")]},
                   {"done": True, "answer": "Gull", "evidence": "Gull", "params": {"state": "Utah"}}])
    eng = _eng(tmp_path, actor)
    ask = lambda s: eng.act(task.format(u=shop.url, s=s), f"{shop.url}/symbols", fallback=False)  # noqa: E731
    assert ask("Utah").learned
    same = ask("Idaho")  # the same list: read again without the model
    assert same.ok and same.answer == "Bluebird" and same.model_calls == 0, same.metadata
    for state in ("Ohio", "Guam"):  # the bird is elsewhere in the list, or there is none
        actor.turns = [{"done": True, "answer": "Cardinal", "evidence": "Cardinal"}] if state == "Ohio" else []
        r = ask(state)
        assert r.answer not in ("Adena Pipe", "Bougainvillea"), (state, r.metadata)
        assert state != "Ohio" or (r.ok and r.answer == "Cardinal"), r.metadata  # over the label the task asks for
    eng.close()


def test_a_button_that_fades_in_is_saved_and_used_again(tmp_path, shop):
    t = "On {u}/fading search for {w} and tell me what is found"
    _twice(tmp_path, shop, "/fading", t.format(u=shop.url, w="Nerds"), [
        {"steps": [("fill", ("textbox", "Word"), "Nerds"), ("click", ("button", "Search"), "")], "expect": "Found {answer}", "answer": "x", "params": {"word": "Nerds"}}],
        "Nerds", t.format(u=shop.url, w="Bon Bons"), "Bon Bons")


def test_a_link_that_sends_on_to_another_page_of_its_section(tmp_path, shop):
    actor = Actor([{"steps": [("click", ("link", "Recruitment"), "")], "expect": "{answer} records found", "answer": "1",
                    "params": {"module": "Recruitment"}}])
    eng = _eng(tmp_path, actor)
    first, leave = _each(eng, actor, shop, "/modules", "On {u}/modules open {p} and tell me how many records there are",
                         {"p": "Recruitment"}, {"p": "Leave"})
    assert first[0].learned and leave[0].ok and leave[0].answer == "15" and leave[0].model_calls == 0, leave[0].metadata
    eng.close()


def test_a_model_call_given_up_on_is_counted_at_its_worst_case(tmp_path, monkeypatch):
    import httpx

    from compass import spend

    class Slow:
        n = 0

        def post(self, *a, **k):
            self.n += 1
            if self.n == 1:
                raise httpx.ReadTimeout("read timed out")
            return httpx.Response(200, json={"output_text": "ok", "usage": {"input_tokens": 10, "output_tokens": 5}})
    slow = Slow()
    monkeypatch.setattr(spend, "_http_client", lambda: slow)
    monkeypatch.setattr(spend.time, "sleep", lambda s: None)
    ledger = spend.SpendLedger(tmp_path / "l.json", cap_usd=1.0)
    r = spend.responses_call(model="gpt-6.1-sol", system="s", messages=[{"role": "user", "content": "hi"}], max_out=100,
                          api_key="k", ledger=ledger)
    data = json.loads((tmp_path / "l.json").read_text())
    assert slow.n == 2 and not data["reservations"] and data["spent_usd"] == pytest.approx(r["usd"], abs=1e-6) and r["usd"] > 0.05


def test_a_click_whose_page_is_slow_to_come_counts_as_clicked(tmp_path, shop):
    task = f"On {shop.url}/slow-link open the report and tell me the total"
    actor = Actor([{"steps": [("click", ("link", "Open the report"), "")], "expect": "Total: {answer}", "answer": "1"}])
    eng = _eng(tmp_path, actor)
    for calls in (1, 0):
        r = eng.act(task, f"{shop.url}/slow-link", fallback=False)
        assert r.ok and r.answer == "77" and r.model_calls == calls, r.metadata
    eng.close()


def test_two_turns_that_waited_do_not_wait_again_for_a_page_that_has_changed(tmp_path, shop):
    actor = Actor([{"steps": [("click", ("button", "Enter"), "")]}, {"steps": [("wait", None, "1")]}, {"steps": [("wait", None, "5")]},
                   {"done": True, "answer": "77", "evidence": "Total: 77"}])
    eng = _eng(tmp_path, actor)
    t0 = time.monotonic()
    r = eng.act(f"On {shop.url}/letting-in press Enter and tell me the total", f"{shop.url}/letting-in", fallback=False)
    assert r.ok and r.answer == "77" and time.monotonic() - t0 < 20, r.metadata
    eng.close()


def test_a_page_that_never_finishes_loading_is_opened_once_more(tmp_path, shop):
    nap = {"steps": [("wait", None, "0.2")]}
    actor = Actor([{"steps": [("click", ("link", "Open the results"), "")]}, nap, nap, {"done": True, "answer": "88", "evidence": "Total: 88"}])
    eng = _eng(tmp_path, actor)
    t0 = time.monotonic()
    r = eng.act(f"On {shop.url}/stall open the results and tell me the total", f"{shop.url}/stall", fallback=False)
    assert r.ok and r.answer == "88" and time.monotonic() - t0 < 25, r.metadata
    eng.close()


def test_a_button_drawn_again_before_the_click_is_found_again_at_once(shop):
    from compass.actions import Gone, run_step
    redraw = "() => { const b = document.querySelector('button'); b.replaceWith(Object.assign(b.cloneNode(true), {onclick: b.onclick})); " \
             "document.querySelectorAll('[data-compass-t]').forEach(e => e.removeAttribute('data-compass-t')); }"

    def work(tab):
        spec = {"role": "button", "name": "Accept all"}
        got = tab.resolve(spec)
        tab.on(lambda t: t.evaluate(redraw))
        t0 = time.monotonic()
        with pytest.raises(Gone):
            tab.act("click", got["sel"])
        find, again = tab.resolve, []

        def once(s):  # the page draws it again right after it was found
            out = find(s)
            if not again:
                again.append(1)
                tab.on(lambda t: t.evaluate(redraw))
            return out
        tab.resolve = once
        ok, why, _ = run_step(tab, {"verb": "click", "target": spec, "after": {}}, {}, check=True)
        assert ok and "We value your privacy" not in tab.state()[1], why
        assert time.monotonic() - t0 < 8  # it used to wait 30 s for a button that was no more
    _on(shop, "/walled", work)


def test_an_answer_that_is_also_a_tag_is_read_under_the_name_the_task_asks_for(tmp_path, shop):
    actor = Actor([{"steps": [("click", ("link", "Ahri"), "")], "last": True, "params": {"champion": "Ahri"}},
                   {"read": {"answer": "Burst", "evidence": "Burst"}}])
    eng = _eng(tmp_path, actor)
    for n, kind, calls in (("Ahri", "Burst", 2), ("Garen", "Juggernaut", 0), ("Thresh", "Catcher", 0)):
        r = eng.act(f"On {shop.url}/champions open {n} and tell me its class", f"{shop.url}/champions", commit_approved=True, fallback=False)
        assert r.answer == kind and r.model_calls == calls, (n, r.answer, r.metadata)
    eng.close()


def test_an_answer_in_a_line_of_facts_is_read_after_its_name_and_not_by_its_place(tmp_path, shop):
    actor = Actor([{"steps": [("click", ("link", "Amanita"), "")], "last": True, "params": {"mushroom": "Amanita"}},
                   {"read": {"answer": "Amanitaceae", "evidence": "Amanitaceae"}}])
    eng = _eng(tmp_path, actor)
    for n, family, calls in (("Amanita", "Amanitaceae", 2), ("Boletus", "Boletaceae", 0), ("Cantharellus", "Cantharellaceae", 0)):
        r = eng.act(f"On {shop.url}/mushrooms open {n} and tell me its family", f"{shop.url}/mushrooms", commit_approved=True, fallback=False)
        assert r.answer == family and r.model_calls == calls, (n, r.answer, r.metadata)
    eng.close()


def test_the_only_one_in_a_line_is_not_read_by_its_place_where_there_are_two(tmp_path, shop):
    both = "Bo Ray and Cy Fox"
    actor = Actor([{"steps": [("click", ("link", "Amanita"), "")], "last": True, "params": {"mushroom": "Amanita"}},
                   {"read": {"answer": "Ann Lee", "evidence": "Ann Lee"}}, {"read": {"answer": both, "evidence": f"Recorded in York, sung by {both}"}}])
    eng = _eng(tmp_path, actor)
    for n, who, calls in (("Amanita", "Ann Lee", 2), ("Cantharellus", "Di May", 0), ("Boletus", both, 1)):
        r = eng.act(f"On {shop.url}/mushrooms open {n} and tell me who made the song", f"{shop.url}/mushrooms", commit_approved=True, fallback=False)
        assert r.answer == who and r.model_calls == calls, (n, r.answer, r.metadata)
    eng.close()


def test_the_row_of_another_name_is_read_after_a_link_that_only_opened_the_table(tmp_path, shop):
    actor = Actor([{"steps": [("click", ("link", "Drivers"), "")], "last": True, "params": {"driver": "ALONSO Fernando"}},
                   {"read": {"answer": "2001", "evidence": "ALONSO Fernando Spain 2001 2026"}, "params": {"driver": "ALONSO Fernando"}},
                   {"impossible": "not in the list"}])
    eng = _eng(tmp_path, actor)
    ask = lambda n: eng.act(f"On {shop.url}/paddock open the list of drivers and tell me the year {n} began", f"{shop.url}/paddock",  # noqa: E731
                            commit_approved=True, fallback=False)
    for n, year, calls in (("ALONSO Fernando", "2001", 2), ("GASLY Pierre", "2017", 0), ("HAMILTON Lewis", "2007", 0)):
        r = ask(n)
        assert r.answer == year and r.model_calls == calls, (n, r.answer, r.metadata)
    assert not ask("SENNA Ayrton").ok
    eng.close()


def test_a_banner_is_closed_when_its_button_is_gone_whatever_advert_comes_after(tmp_path, shop):
    actor = Actor([{"steps": [("click", ("button", "Accept necessary"), ""), ("click", ("button", "Show the total"), "")], "expect": "Total: 31",
                    "answer": "31"}])
    eng = _eng(tmp_path, actor)
    for calls in (1, 0):
        r = eng.act(f"On {shop.url}/adverts show the total and tell me what it is", f"{shop.url}/adverts", commit_approved=True, fallback=False)
        assert r.answer == "31" and r.model_calls == calls, r.metadata
    eng.close()


def test_which_buttons_only_close_a_banner():
    from compass.actions import DISMISS
    for name in ("Accept necessary", "Accept only essential", "Reject optional", "Do not consent", "Reject All", "Accept all cookies", "Got it"):
        assert DISMISS.search(name), name
    for name in ("Accept order", "Accept", "Accept invitation", "Accept necessary changes", "Essential oils", "Show all", "Delete all"):
        assert not DISMISS.search(name), name


def test_a_frame_with_a_whole_advert_for_a_name_does_not_fill_the_prompt(shop):
    from compass.actions import render_observation

    def work(tab):
        obs = tab.observe()
        assert len(render_observation(obs)) < 3000
        el = next(e for e in obs["els"] if e["name"] == "Coupon code")
        return tab.resolve({**tab.live_spec(el["i"]), "frame": el["frame"]})  # still found by the short name
    assert _on(shop, "/ad-frame", work)["sel"]


def test_an_answer_that_stands_in_several_places_is_not_read_by_its_place_for_another_value(tmp_path, shop):
    actor = Actor([{"steps": [("click", ("link", "Ahri"), "")], "last": True, "params": {"champion": "Ahri"}},
                   {"read": {"answer": "Burst", "evidence": "Burst"}}, {"read": {"answer": "Juggernaut", "evidence": "Juggernaut"}}])
    eng = _eng(tmp_path, actor)
    for n, kind, calls in (("Ahri", "Burst", 2), ("Ahri", "Burst", 0), ("Garen", "Juggernaut", 1)):  # "kind" names nothing on the page
        r = eng.act(f"On {shop.url}/champions open {n} and tell me what kind it is", f"{shop.url}/champions", commit_approved=True, fallback=False)
        assert r.answer == kind and r.model_calls == calls, (n, r.answer, r.metadata)
    eng.close()


def test_a_link_that_names_the_thing_and_then_something_of_its_own_is_followed_for_another_one(tmp_path, shop):
    actor = Actor([{"steps": [("click", ("link", "Garden Tiger Arctia caja"), "")], "last": True, "params": {"moth": "Garden Tiger"}},
                   {"read": {"answer": "Erebidae", "evidence": "Family: Erebidae"}}, {"impossible": "not listed"}])
    eng = _eng(tmp_path, actor)
    ask = lambda n: eng.act(f"On {shop.url}/moths open {n} and tell me its family", f"{shop.url}/moths", commit_approved=True, fallback=False)  # noqa: E731
    assert ask("Garden Tiger").answer == "Erebidae"
    r = ask("Brimstone Moth")
    assert r.answer == "Geometridae" and r.model_calls == 0, r.metadata
    assert not ask("Emperor Moth").ok  # "Emperor Moth Trap" is another thing
    eng.close()


def _asks(tmp_path, shop, turns, path, say, rows):
    """Each row of values, its answer (None: none may be given) and the model calls it may take."""
    actor = Actor(turns)
    eng = _eng(tmp_path, actor)
    for values, want, calls in rows:
        r = eng.act(f"On {shop.url}{path} " + say.format(*values), f"{shop.url}{path}", commit_approved=True, fallback=False)
        assert (r.answer == want and r.model_calls == calls) if want else not r.ok, (values, r.answer, r.metadata)
    eng.close()


def test_a_link_in_the_closed_part_of_a_menu_is_opened_by_its_address(tmp_path, shop):
    _asks(tmp_path, shop, [{"steps": [("click", ("link", "Clubs N-Z"), "")]},
                           {"steps": [("click", ("link", "Rhyl"), "")], "last": True, "params": {"club": "Rhyl"}},
                           {"read": {"answer": "3000", "evidence": "Capacity: 3000"}}, {"impossible": "which Derby?"}],
          "/grounds", "open the ground of {0} and tell me its capacity",
          [(["Rhyl"], "3000", 3), (["Skien"], "13500", 0), (["Molde"], "11249", 0), (["Derby"], None, 1)])


def test_a_card_whose_words_run_on_is_found_by_its_address(tmp_path, shop):
    _asks(tmp_path, shop, [{"steps": [("click", ("link", "Betta splendensFighting Fish Regan"), "")], "last": True, "params": {"fish": "Betta splendens"}},
                           {"read": {"answer": "70mm", "evidence": "Max size: 70mm"}}, {"impossible": "not listed"}],
          "/aquarium", "open {0} and tell me its maximum size",
          [(["Betta splendens"], "70mm", 2), (["Danio rerio"], "50mm", 0), (["Danio albolineatus"], "65mm", 0), (["Danio kyathit"], None, 1)])


def test_a_suggestion_that_starts_with_the_code_is_taken_for_another_code(tmp_path, shop):
    _asks(tmp_path, shop, [{"steps": [("fill", ("textbox", "Code"), "59718")]}, {"steps": [("click", ("option", "59718 Bozeman, MT"), "")]},
                           {"steps": [("click", ("button", "Look up"), "")], "last": True, "params": {"code": "59718"}},
                           {"read": {"answer": "Gallatin", "evidence": "County: Gallatin"}}, {"impossible": "two towns"}],
          "/areas", "look up the code {0} and tell me its county",
          [(["59718"], "Gallatin", 4), (["04609"], "Hancock", 0), (["10001"], None, 1)])


def test_a_letter_in_a_longer_name_that_the_task_says_is_a_value(tmp_path, shop):
    _asks(tmp_path, shop, [{"steps": [("click", ("link", "M Index"), "")]},
                           {"steps": [("click", ("link", "Malachite"), "")], "last": True, "params": {"letter": "M", "mineral": "Malachite"}},
                           {"read": {"answer": "3.8", "evidence": "Average density: 3.8"}}],
          "/minerals", "open the {0} index, then the page of {1}, and tell me its average density",
          [(["M", "Malachite"], "3.8", 3), (["T", "Talc"], "2.75", 0), (["G", "Galena"], "7.4", 0)])


def test_a_result_box_without_a_name_is_called_by_the_words_beside_it(tmp_path, shop):
    _asks(tmp_path, shop, [{"steps": [("fill", ("textbox", "", "Rise"), "8"), ("fill", ("textbox", "", "Run"), "4"), ("click", ("button", "Work out"), "")],
                            "expect": 'Box "Slope": 2', "answer": "2", "params": {"rise": "8", "run": "4"}}],
          "/slope", "work out the slope for a rise of {0} and a run of {1}",
          [(["8", "4"], "2", 1), (["15", "5"], "3", 0), (["30", "6"], "5", 0), (["4", "2"], "2", 0)])


def test_a_result_that_is_also_a_number_typed_is_still_a_result(tmp_path, shop):
    _asks(tmp_path, shop, [{"steps": [("fill", ("textbox", "", "Rise"), "4"), ("fill", ("textbox", "", "Run"), "2"), ("click", ("button", "Work out"), "")],
                            "expect": 'Box "Slope": 2', "answer": "2", "params": {"rise": "4", "run": "2"}}],
          "/slope", "work out the slope for a rise of {0} and a run of {1}", [(["4", "2"], "2", 1), (["15", "5"], "3", 0)])


def test_a_short_value_only_counts_in_a_name_the_task_says():
    from compass.actions import short_in_name
    assert short_in_name("M Index", {"x": "M"}, "open the M index") == "{x} Index"
    assert short_in_name("Page 2", {"n": "2"}, "go to page 2 of the list") == "Page {n}"
    for name, params, task in (("M Index", {"x": "M"}, "open the list under M"), ("Vitamin A Index", {"x": "a"}, "open the vitamin a index"),
                               ("2 of 2", {"n": "2"}, "open 2 of 2"), ("Index", {"x": "M"}, "open the M index")):
        assert short_in_name(name, params, task) == name, name


def test_a_letter_the_model_did_not_name_is_a_value_too(tmp_path, shop):
    from compass.actions import lone_letter
    _asks(tmp_path, shop, [{"steps": [("click", ("link", "M Index"), "")]},
                           {"steps": [("click", ("link", "Malachite"), "")], "last": True, "params": {"mineral": "Malachite"}},
                           {"read": {"answer": "3.8", "evidence": "Average density: 3.8"}}],
          "/minerals", "open the {0} index, then the page of {1}, and tell me its average density",
          [(["M", "Malachite"], "3.8", 3), (["T", "Talc"], "2.75", 0), (["G", "Galena"], "7.4", 0)])
    for name, task in (("A Index", "open the a index and a page"), ("M Index", "open the list under M"), ("Index", "open the index"),
                       ("The A Team", "open the A team")):
        assert lone_letter(name, task) == "", name


def test_a_number_in_the_row_the_task_names_is_read_in_another_table(tmp_path, shop):
    _asks(tmp_path, shop, [{"steps": [("click", ("link", "Wales"), "")], "last": True, "params": {"country": "Wales", "stand": "Liberty"}},
                           {"read": {"answer": "20,520", "evidence": "Swansea Swans Liberty 20,520 20,972"}}],
          "/stands", "open the stands of {0} and tell me the capacity of {1}",
          [(["Wales", "Liberty"], "20,520", 2), (["Norway", "Stadion"], "17,967", 0), (["Scotland", "Tannadice"], "14,223", 0)])


def test_a_repaired_reading_learns_the_row_too(tmp_path, shop):
    _asks(tmp_path, shop, [{"steps": [("click", ("link", "Malta"), "")], "last": True, "params": {"country": "Malta", "stand": "Ta Qali"}},
                           {"read": {"answer": "16,997", "evidence": "Attard Hibs Ta Qali 16,997 16,997"}},
                           {"read": {"answer": "17,967", "evidence": "Bergen Brann Stadion 17,967 24,800"}}],
          "/stands", "open the stands of {0} and tell me the capacity of {1}",
          [(["Malta", "Ta Qali"], "16,997", 2), (["Norway", "Stadion"], "17,967", 1), (["Scotland", "Tannadice"], "14,223", 0)])


def test_a_button_under_the_pages_own_layout_is_reached_with_the_keyboard(shop):
    def work(tab):
        el = next(e for e in tab.observe()["els"] if e["name"] == "Seek")
        tab.act("click", f'[data-compass-i="{el["i"]}"]', "")
        return tab.state()[0]
    assert _on(shop, "/beneath", work).partition("?")[0].endswith("/ground/rhyl")
    with pytest.raises(Exception, match="(?i)timeout|intercepts"):  # a window that wants an answer first is never gone round
        _on(shop, "/window", work)


def test_the_page_is_told_to_the_model_without_saying_things_twice():
    def link(i, name, near, href):
        return {"i": i, "role": "link", "name": name, "near": near, "href": href}
    els = [link(0, "Greek Gods", "Norse Gods", "https://x.test/greek-gods/"), link(1, "Help", "Greek Gods", "https://x.test/oracle?id=1"),
           link(2, "Details", "Blue Tee", "/item/1"), link(3, "Details", "Red Tee", "/item/2"), link(4, "View", "Thor of Asgard", "/v/7"),
           link(5, "B", "A B C", "../b/"), link(6, "Ta\u00df Forum", "Help", "https://x.test.org/f"), {"i": 7, "role": "button", "name": "Go", "near": "Search"}]
    said = render_observation({"url": "https://x.test/", "els": els, "text": "", "words": ["thor"]}).split("\n")[3:-2]
    assert said == ['[0] link "Greek Gods"', '[1] link "Help" href=/oracle?id=1', '[2] link "Details" near "Blue Tee" href=/item/1',
                    '[3] link "Details" near "Red Tee" href=/item/2', '[4] link "View" near "Thor of Asgard" href=/v/7',
                    '[5] link "B" near "A B C" href=../b/', '[6] link "Ta\u00df Forum" href=https://x.test.org/f', '[7] button "Go" near "Search"']
    render_observation({"url": "https://x.test/", "els": [link(0, "Hi \ud83d", "", "")], "text": ""}).encode("utf-8")  # half an emoji


def test_a_saved_suggestion_is_described_without_the_words_of_one_value():
    from compass.act_runner import _describe
    target = {"role": "option", "name": "{zip} Bozeman, MT", "lead": "{zip}"}
    assert _describe({"verb": "click", "target": target}) == 'click option "{zip} ..."'
    assert _describe({"verb": "click", "target": {**target, "role": "link", "name": "{team} Roster"}}) == 'click link "{team} Roster"'


def test_one_proper_name_beside_a_number_may_change_and_no_more():
    spec = {"kind": "pattern", "pre": "", "post": " - Japanese country code must be dialed next", "answer": "81"}
    page = "00 - Germany exit code to dial first\n354 - Icelandic country code must be dialed next"
    assert read_answer(spec, page, {})[0] == "354"
    assert read_answer(spec, page + "\n47 - Norwegian country code must be dialed next", {})[0] is None  # which one?
    assert read_answer(spec, "354 - Icelandic area code must be dialed next", {})[0] is None
    assert read_answer({**spec, "post": " - Japanese country code"}, "354 - Icelandic country code", {})[0] is None  # too short to know


def test_values_the_model_did_not_name_and_addresses_in_capitals():
    from compass.act_runner import straight_there
    from compass.actions import title_beside, typed_gaps
    assert typed_gaps("84, 126", {"a": "84", "b": "126"}) == "{a}, {b}"
    assert typed_gaps("4, 4", {"a": "4"}) == "4, 4" and typed_gaps("184", {"a": "84"}) == "184"
    assert templatize("/file-extension/EPUB", {"x": "epub"}, url=True) == "/file-extension/{x}"
    spec = {"kind": "pattern", "pre": "The Murder on the Links (", "post": ")"}
    task = "On https://x.org/ search for the series Hercule Poirot and tell me the year of the book The Murder on the Links"
    assert title_beside(spec, task, {"series": "Hercule Poirot"}) == "The Murder on the Links"
    assert title_beside(spec, task, {"book": "The Murder on the Links"}) == ""
    assert title_beside({**spec, "pre": "Number of pages "}, "tell me the number of pages", {}) == ""
    go = {"verb": "goto", "value": "https://x.org/list/{p:slug}", "before": "/list"}
    typed = [{"verb": "fill", "value": "{p}", "target": {}}, {"verb": "press", "value": "Enter", "target": {}}]
    assert straight_there([*typed, go], "https://x.org/list") == [{**go, "before": ""}]
    for kept in ([{**typed[0], "value": "{q}"}, go], [*typed, {"verb": "click", "value": "", "target": {"name": "Add to cart"}}, go],
                 [{**typed[1], "sends": True}, go], [*typed, {**go, "value": "https://other.org/{p}"}]):
        assert straight_there(kept, "https://x.org/list") == kept


def test_of_lists_with_one_name_the_one_that_offers_the_value_is_used(tmp_path, shop):
    from compass.actions import run_step
    step = {"verb": "choose", "value": "{p}", "target": {"role": "combobox", "name": "go", "near": "", "tag": "select",
                                                         "cands": ["select[name=\"go\"]"], "nth": 3, "count": 4}}
    for value, want in (("Snorlax", "Sleeping"), ("Lapras", "Transport"), ("Gengar", "Shadow")):
        def work(tab, value=value, want=want):
            ok, why, _ = run_step(tab, step, {"p": value}, check=True)
            assert ok and f"Kind: {want}" in tab.state()[1], (value, why)
        _on(shop, "/letters", work)
