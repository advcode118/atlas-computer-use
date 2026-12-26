"""Offline tests for a new task that starts with saved steps: a route changed for it, or (for an agent) pieces of routes put together."""
from __future__ import annotations

import json
import re
import time

import pytest

from compass import actions as pageweb
from compass.act_agent import AgentActions
from compass.pieces import join, pieces_for, pieces_of
from test_compass_several import page  # noqa: F401
from test_compass_actions import Actor, _eng, shop  # noqa: F401 - the fixture

LOGIN = [{"steps": [("fill", ("textbox", "User name"), "alice"), ("fill", ("textbox", "Password"), "orchid-42"), ("click", ("button", "Sign in"), "")],
          "expect": "Welcome back, alice!", "answer": "Welcome back, alice!", "params": {"username": "alice", "password": "orchid-42"}}]
CART = {"steps": [("click", ("link", "Shop"), "")]}


class Planner(Actor):
    """An actor that also plays the planning call: ``plan`` gets the routes it is offered and says which one is like the task."""

    def __init__(self, turns, plan):
        super().__init__(turns)
        self.plan, self.plans = plan, []

    def __call__(self, **kw):
        if kw.get("tag") != "act_route":
            return super().__call__(**kw)
        asked = json.loads(kw["messages"][-1]["content"])
        self.plans.append(asked)
        got = self.plan(asked["routes"])
        return {"json": {"use": got and {"whole": False, "params": [], "like": "1", **got}}, "text": "", "usd": 0.0005, "attempts": 1}


def _piece(pieces, word):
    return next(p for p in pieces if word in json.dumps(p["steps"]))


def _given(piece, **values):
    return {"piece_id": piece["piece_id"], "params": [{"name": k, "value": v} for k, v in values.items()]}


def _learn_login(eng, shop):  # noqa: F811
    r = eng.act(f"Sign in to {shop.url}/login as alice with password orchid-42 and tell me the welcome message", f"{shop.url}/login",
                commit_approved=True, fallback=False)
    assert r.ok and r.learned


def test_a_sign_in_is_not_done_on_the_word_of_the_planner(tmp_path, shop):  # noqa: F811
    actor = Planner(LOGIN + [{"steps": [("fill", ("textbox", "User name"), "bob"), ("fill", ("textbox", "Password"), "maple-17"), ("click", ("button", "Sign in"), "")]}, CART,
                             {"steps": [("click", ("button", "Add to cart", "Steel Bottle"), "")], "expect": "Items in cart: {answer}",
                              "answer": "9", "params": {"item": "Steel Bottle", "username": "bob", "password": "maple-17"}}],
                    lambda routes: {"steps": ["bob", "maple-17", ""], "params": ["username=bob", "password=maple-17"]})
    eng = _eng(tmp_path, actor)
    _learn_login(eng, shop)
    r = eng.act(f"Sign in to {shop.url}/login as bob with password maple-17, go to the shop and tell me how many lines the cart has after adding a Steel Bottle",
                f"{shop.url}/login", commit_approved=True, fallback=False)
    assert r.ok and r.answer == "1" and r.source == "action_cold" and actor.plans and "DONE SO FAR" not in actor.seen[1], r.metadata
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


def test_no_planning_call_where_nothing_starts_on_this_page(tmp_path, shop):  # noqa: F811
    actor = Planner(LOGIN + [{"impossible": "x"}], lambda routes: None)
    eng = _eng(tmp_path, actor)
    _learn_login(eng, shop)
    eng.act(f"On {shop.url}/todo read the heading", f"{shop.url}/todo", commit_approved=True, fallback=False)
    assert not actor.plans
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


FOODS = {"cheese": (("Brie", "540"), ("Gouda", "810")), "bread": (("Rye", "55"), ("Naan", "22"))}


def _foods(page):  # noqa: F811
    page("/foods", "<h1>Foods</h1>" + " ".join(f"<a href=/f/{k}>{k.title()} foods</a>" for k in FOODS))
    for kind, foods in FOODS.items():
        page(f"/f/{kind}", f"<h1>{kind.title()}</h1>" + " ".join(f"<a href=/f/{kind}/{n.lower()}>{n}</a> has {v} mg" for n, v in foods))
        for n, v in foods:
            page(f"/f/{kind}/{n.lower()}", f"<h1>{n}</h1><a href=/f/{kind}/{n.lower()}/all>All values (per 100 g)</a>")
            page(f"/f/{kind}/{n.lower()}/all", f"<h1>{n}</h1><p>Mineral: {v} mg</p><p>Protein: {len(n)} g</p>")


MOST = [{"steps": [("click", ("link", "Cheese foods"), "")]}, {"steps": [("click", ("link", "Gouda"), "")]},
        {"steps": [("click", ("link", "All values (per 100 g)"), "")], "last": True, "params": {"kind": "cheese"}},
        {"read": {"answer": "5 g", "evidence": "Protein: 5 g"}}]


def test_a_changed_route_stops_for_one_look_and_goes_on_by_itself(tmp_path, shop, page):  # noqa: F811
    _foods(page)
    say = "On {u}/foods which {k} has the most of the mineral, and how many grams of protein does it have?"
    other = "In {u}/foods find the {k} richest in the mineral. Its protein in grams?"
    actor = Planner([*MOST, {"note": "SAVED: Rye", "steps": [("click", ("link", "Rye"), "")]}, {"read": {"answer": "3 g", "evidence": "Protein: 3 g"}}],
                    lambda routes: {"steps": ["Bread foods", "?", ""], "params": ["kind=bread"], "whole": True})
    eng = _eng(tmp_path, actor)
    assert eng.act(say.format(u=shop.url, k="cheese"), f"{shop.url}/foods", fallback=False).answer == "5 g"
    r = eng.act(other.format(u=shop.url, k="bread"), f"{shop.url}/foods", fallback=False)
    assert (r.answer, r.source, r.model_calls) == ("3 g", "action_like", 3), r.metadata  # the plan, the look, the reading
    assert "NOW: a saved route" in actor.seen[-1] and 'click link "All values (per 100 g)"' in actor.seen[-1]
    assert [s["target"]["name"] for s in r.metadata["trace"]["steps"]] == ["Bread foods", "Rye", "All values (per 100 g)"]
    eng.close()


def test_a_model_that_goes_another_way_is_not_led_back(tmp_path, shop, page):  # noqa: F811
    _foods(page)
    actor = Planner([*MOST, {"steps": [("click", ("link", "Nothing"), "")]}, {"impossible": "no such food"}], lambda routes: {"steps": ["Bread foods", "?", ""], "whole": True})
    actor.turns[4] = {"steps": [("goto", None, f"{shop.url}/foods"), ("click", ("link", "Rye"), "")]}
    eng = _eng(tmp_path, actor)
    eng.act(f"On {shop.url}/foods open the cheese with the most and tell me its protein", f"{shop.url}/foods", fallback=False)
    r = eng.act(f"In {shop.url}/foods find the best bread and tell me its protein", f"{shop.url}/foods", fallback=False)
    assert not r.ok and "NOW:" not in actor.seen[-1] and len(r.metadata["trace"]["steps"]) == 2, r.metadata
    eng.close()


def test_a_step_that_no_longer_fits_leaves_the_rest_to_the_model(tmp_path, shop, page):  # noqa: F811
    _foods(page)
    actor = Planner([*MOST, {"steps": [("click", ("link", "Bread foods"), "")]}, {"impossible": "enough"}],
                    lambda routes: {"steps": ["Breads", "?", ""], "whole": True})
    eng = _eng(tmp_path, actor)
    eng.act(f"On {shop.url}/foods open the cheese with the most and tell me its protein", f"{shop.url}/foods", fallback=False)
    r = eng.act(f"In {shop.url}/foods find the best bread and tell me its protein", f"{shop.url}/foods", fallback=False)
    assert "(Breads): not found; nothing done" in actor.seen[-1] and len([s for s in r.metadata["trace"]["steps"] if s["ok"]]) == 1, r.metadata
    eng.close()


def test_what_a_plan_may_hold():
    from compass.act_runner import ActionRunner
    click = lambda name, **k: {"verb": "click", "target": {"role": "link", "name": name}, **k}  # noqa: E731

    def plan(steps, texts, gone=frozenset()):
        got = ActionRunner._plan([ActionRunner._by_name(*x, gone, gone, {"rye", "2"}) for x in zip(steps, [{}, *steps])], texts, "the 3 towns of 2024 by age") or {"plan": [], "whole": False}
        return [t for _, t in got["plan"]], got["whole"]
    assert plan([click("A"), click("B")], ["", "C"]) == (["", "C"], True)
    assert plan([click("{x}"), click("B")], ["", ""]) == ([], False)  # which one, was not said
    for sends in ({"commits": "delete"}, {"sends": True}):
        assert plan([click("A"), click("Go", **sends), click("B")], ["", "", ""]) == ([""], False)
    assert plan([click("A"), click("Show", sends=True, asks=True)], ["", ""]) == (["", ""], True)  # it only asks for data
    assert plan([click("A"), {"verb": "keep", "value": "price = {answer}"}, click("B")], ["", "", ""]) == (["", "?", ""], True)
    assert plan([click("A"), click("B")], ["", "?"]) == ([""], False)
    add = {"verb": "click", "target": {"role": "button", "name": "Compare", "near": "{item}", "index": 1}}
    assert plan([click("A"), add, click("B")], ["", "", ""]) == (["", "?", ""], True)  # which of the buttons, somebody has to see
    find = {"verb": "click", "target": {"role": "button", "name": "Search", "near": "{q}, sliced", "type": "submit"}}  # beside a suggestion
    box = {"verb": "fill", "target": {"role": "textbox", "name": "Find", "type": "search"}, "value": "{q}"}
    assert plan([box, find], ["rye", ""]) == (["rye", ""], True) and plan([click("A"), find], ["", ""]) == ([""], False)
    assert [ActionRunner._by_name({"verb": "click", "target": {"role": "button", "name": "Pick", "near": n}}, {}, set(), set(), set())["target"].get("near") for n in ("Year:", "Kettle", "{x}:")] == ["Year:", None, None]
    goto = lambda to, before="": {"verb": "goto", "value": f"https://x.org{to}", "before": before}  # noqa: E731
    assert plan([goto("/y/2020/towns")], ["https://x.org/y/2024/towns"]) == (["https://x.org/y/2024/towns"], True)
    for vote in "73":  # which number that one has, only the site can say
        assert plan([goto("/race/2/towns")], [f"https://x.org/race/{vote}/towns"]) == ([], False)
    same = goto("/race/2?sort=size", "/race/2")
    assert plan([goto("/v?id=1")], ["https://x.org/v?id=3"]) == plan([goto("/v?id=1")], ["https://x.org/v?id=77"]) == ([], False)
    assert plan([click("Zinc"), click("B")], ["", ""], {"zinc"}) == (["?", ""], True) and plan([click("Zinc")], ["Iron"], {"zinc"}) == (["Iron"], True)
    assert plan([{**box, "value": "LHR"}, click("B")], ["", ""]) == plan([goto("/v?id=9", "/u"), click("B")], ["", ""]) == plan([goto("/air/LHR"), click("B")], ["", ""]) == (["?", ""], True)  # a code of the old thing
    assert plan([{**box, "target": {"role": "textbox", "name": "Note"}}, find], ["rye", ""]) == (["rye"], False)  # only a search box has suggestions beside its button
    assert plan([{**box, "value": "zinc"}, click("B")], ["", ""], {"zinc"}) == (["?", ""], True)
    for near in ("Kettle", "{item}"):  # the quantity of another thing, the button of another thing
        for verb, text in (("fill", "2"), ("click", "")):
            assert plan([{"verb": verb, "target": {"role": "x", "name": "Quantity", "near": near}}, click("B")], [text, ""], {"kettle"}) == (["?", ""], True)
    for name, text in (("Buy now", ""), ("See", "Buy now")):  # nor what does something, whatever was recorded of it
        assert plan([click("A"), click(name)], ["", text]) == ([""], False)
    assert plan([click("Put in", after={"url": "/basket/add?id=4"})], [""]) == ([], False) and plan([click("Next election")], [""]) == ([""], True)
    assert plan([same], [""]) == (["?sort=size"], True) and plan([same], ["https://x.org/race/2?sort=age"]) == (["?sort=age"], True)
    assert plan([same, click("A")], ["?", ""]) == (["?", ""], True) and plan([goto("/v?by={k}", "/v")], [""]) == ([], False)


def test_something_that_comes_first_ends_the_plan(tmp_path, shop, page):  # noqa: F811
    """The filter is behind a panel now: opening the panel is not the filter, so what was to follow it does not."""
    _foods(page)
    actor = Planner([*MOST, {"steps": [("click", ("link", "Naan"), "")]}, {"impossible": "enough"}], lambda routes: {"steps": ["Bread foods", "?", ""], "whole": True})
    eng = _eng(tmp_path, actor)
    eng.act(f"On {shop.url}/foods open the cheese with the most and tell me its protein", f"{shop.url}/foods", fallback=False)
    r = eng.act(f"In {shop.url}/foods find the best bread and tell me its protein", f"{shop.url}/foods", fallback=False)
    assert not r.ok and [s["target"]["name"] for s in r.metadata["trace"]["steps"]] == ["Bread foods", "Naan"] and "NOW:" not in actor.seen[-1], r.metadata
    eng.close()


def test_what_a_name_goes_on_with_is_left_open_where_the_route_left_it_so(tmp_path, shop, page):  # noqa: F811
    for year, more in (("1940", "1960"), ("1950", "1950")):  # the second page has two that begin so
        page("/y", "".join(f"<a href=/y/{i}>{y} ({i}3th edition, held in spring)</a> " for i, y in enumerate((year, more, "1930"))))
        for i in range(3):
            page(f"/y/{i}", f"<h1>Year</h1><p>Winner: No. {i}</p>")
        target = {"role": "link", "name": "{y} (23th edition, held in spring)", "lead": "{y}", "near": "", "tag": "a", "cands": []}
        from compass.act_runner import ActionRunner
        web = pageweb.Web(shop.url, commit_approved=True, deadline=time.monotonic() + 30, fresh=True)
        try:
            el = ActionRunner._spot(pageweb.Tab(web, f"{shop.url}/y"), {"verb": "click", "target": target}, f"{year} ...", 9000)
            assert (el and el["name"][:4]) == ("1940" if year == "1940" else None)
        finally:
            web.close()


def test_a_name_that_only_begins_the_same_is_another_thing(tmp_path, shop, page):  # noqa: F811
    page("/k", "<a href=/k/1>Kettle</a> <a href=/k/2>Mixer (red)</a>")
    page("/k/1", "<h1>Kettle</h1><p>Price: $20</p>")
    page("/k/2", "<h1>Mixer</h1><p>Price: $60</p>")
    for asked, ends in (("Kettle Pro", "/k"), ("Mixer", "/k/2")):
        actor = Planner([{"steps": [("click", ("link", "Kettle"), "")], "expect": "Price: {answer}", "answer": "$20"}, {"impossible": "none"}],
                        lambda routes: {"steps": [asked]})  # noqa: B023
        (tmp_path / asked).mkdir()
        eng = _eng(tmp_path / asked, actor)
        assert eng.act(f"On {shop.url}/k what does the Kettle cost?", f"{shop.url}/k", fallback=False).answer == "$20"
        r = eng.act(f"The {asked} on {shop.url}/k, how much is it", f"{shop.url}/k", fallback=False)
        assert f"URL: {shop.url}{ends}\n" in actor.seen[-1], (asked, actor.seen[-1][:900], r.metadata)
        eng.close()


def test_after_a_repaired_step_the_saved_ones_go_on(tmp_path, shop, page):  # noqa: F811
    _foods(page)
    say = "On {u}/foods which {k} has the most of the mineral, and how many grams of protein does it have?"
    actor = Actor([*MOST, {"note": "SAVED: Rye", "steps": [("click", ("link", "Rye"), "")]}, {"read": {"answer": "3 g", "evidence": "Protein: 3 g"}}])
    eng = _eng(tmp_path, actor)
    assert eng.act(say.format(u=shop.url, k="cheese"), f"{shop.url}/foods", fallback=False).answer == "5 g"
    r = eng.act(say.format(u=shop.url, k="bread"), f"{shop.url}/foods", fallback=False)
    assert (r.answer, r.source, r.model_calls) == ("3 g", "action_repair", 2), r.metadata  # there is no Gouda: one look, one reading
    eng.close()


def test_a_box_that_opens_something_else_than_a_list_is_opened_again(tmp_path, shop, page):  # noqa: F811
    page("/awards", """<h1>Awards</h1><button id=b aria-haspopup=listbox role=combobox aria-label=Category onclick="document.getElementById('p').hidden=false">Pick</button>
        <div id=p hidden><label><input type=checkbox name=c value=1 onchange="document.getElementById('o').textContent='Wins: 7'">Costume Design</label></div><p id=o></p>""")
    eng = _eng(tmp_path, Actor([{"steps": [("choose", ("combobox", "Category"), "Costume Design")]},
                                {"steps": [("check", ("checkbox", "Costume Design"), "")], "expect": "Wins: {answer}", "answer": "3"}]))
    for calls in (2, 0):
        r = eng.act(f"On {shop.url}/awards pick Costume Design and tell me the number of wins", f"{shop.url}/awards", fallback=False)
        assert (r.answer, r.model_calls) == ("7", calls), r.metadata
    assert [s["verb"] for s in r.metadata["trace"]["steps"]][:2] == ["click", "check"]
    eng.close()


def test_a_sum_is_not_repeated_where_its_values_may_mean_something_else(tmp_path, shop, page):  # noqa: F811
    trip = lambda a: f"<h1>Flight</h1><p>Departs: 10:00</p><p>Arrives: {a}</p>"  # noqa: E731
    phones = lambda *rows: "<h1>Phones</h1><table><tr><th>Phone</th><th>Price</th></tr>" + "".join(f"<tr><td>{n}</td><td>{p}</td></tr>" for n, p in rows) + "</table>"  # noqa: E731
    two = (("Ace 2020", "$100"), ("Bee 2024", "$400"))
    for i, (ask, first, now, of, told, lines) in enumerate((
            ("how many minutes does the flight take?", trip("12:00"), trip("12:30<br>next day"), ["12:00", "10:00"], "120", "Arrives: 12:00\nDeparts: 10:00"),
            ("how much more does the newest phone cost than the first one?", phones(*two), phones(*two, ("Cat 2026", "$900")), ["$400", "$100"], "$300", "Bee 2024 $400\nAce 2020 $100"))):
        page(f"/sum{i}", first)
        (tmp_path / str(i)).mkdir()
        eng = _eng(tmp_path / str(i), Actor([{"done": True, "worked": told, "how": "difference", "of": of, "evidence": lines}, {"impossible": "x"}]))
        assert eng.act(f"On {shop.url}/sum{i} {ask}", f"{shop.url}/sum{i}", fallback=False).answer == told
        page(f"/sum{i}", now)
        assert not eng.act(f"On {shop.url}/sum{i} {ask}", f"{shop.url}/sum{i}", fallback=False).ok
        eng.close()


def test_an_order_is_not_sent_by_a_plan_nor_twice(tmp_path, shop, page):  # noqa: F811
    """The repaired step did more than the saved one: what the route would send next is the model's to decide."""
    script = "<script>function f(){fetch('/order',{method:'POST'}).then(()=>document.getElementById('o').textContent='Orders: 1')}</script><p id=o></p>"
    page("/kit", "<button onclick=\"document.getElementById('b').hidden=false\">Kettle</button><button id=b hidden onclick=f()>Add to basket</button>" + script)
    actor = Actor([{"steps": [("click", ("button", "Kettle"), "")]}, {"steps": [("click", ("button", "Add to basket"), "")], "expect": "Orders: {answer}", "answer": "1"},
                   {"note": "SAVED: added", "steps": [("click", ("button", "Quick add"), "")]}, {"done": True, "answer": "1", "evidence": "Orders: 1"}])
    eng = _eng(tmp_path, actor)
    sent = lambda: len([w for w in shop.writes if w["path"] == "/order"])  # noqa: E731
    say = f"On {shop.url}/kit add the Kettle to the basket and tell me the number of orders"
    assert eng.act(say, f"{shop.url}/kit", commit_approved=True, fallback=False).answer == "1" and sent() == 1
    page("/kit", "<button onclick=f()>Quick add</button><button>Add to basket</button>" + script)
    r = eng.act(say, f"{shop.url}/kit", commit_approved=True, fallback=False)
    assert r.answer == "1" and sent() == 2, (sent(), r.metadata)
    eng.close()


def test_one_turn_notes_all_that_a_page_is_good_for(tmp_path, shop, page):  # noqa: F811
    page("/t", "<a href=/t/a>Ash</a> <a href=/t/b>Birch</a>")
    for k, name, h in (("a", "Ash", 31), ("b", "Birch", 17)):
        page(f"/t/{k}", f"<h1>{name}</h1><p>Height: {h} m</p><p>Age: {h * 2} years</p><a href=/t/end>Sources</a>")
    page("/t/end", "<h1>Sources</h1><p>Year: 2019</p>")
    keeps = lambda h: [("keep", None, f"height = {h} m"), ("keep", None, f"age = {h * 2} years")]  # noqa: E731
    told = lambda h: {"done": True, "table": {"names": ["height", "age", "year"], "rows": [[f"{h} m", f"{h * 2} years", "2019"]], "more": "", "want": 0, "pick": []}, "evidence": "Year: 2019"}  # noqa: E731
    actor = Planner([{"steps": [("click", ("link", "Ash"), "")]}, {"steps": [*keeps(31), ("click", ("link", "Sources"), "")], "params": {"tree": "Ash"}}, told(31),
                     {"note": "SAVED: both", "steps": keeps(17)}, told(17)], lambda routes: {"steps": ["Birch", "?", "?", ""], "params": ["tree=Birch"], "whole": False})
    eng = _eng(tmp_path, actor)
    assert eng.act(f"On {shop.url}/t open Ash and give its height and age and the year of the sources", f"{shop.url}/t", fallback=False).ok
    r = eng.act(f"For Birch in {shop.url}/t: how high, how old, and which year are the sources from?", f"{shop.url}/t", fallback=False)
    assert r.ok and r.model_calls == 3 and [s["verb"] for s in r.metadata["trace"]["steps"]] == ["click", "keep", "keep", "click"], (r.answer, r.metadata)
    eng.close()


def test_a_step_that_does_less_than_it_did_ends_the_plan(tmp_path, shop, page):  # noqa: F811
    """The list comes late this time, or a filter does nothing: the next step would be done on what stood there before."""
    page("/m", """<h1>Minerals</h1><input aria-label=Word id=w><button onclick="setTimeout(() => document.getElementById('l').innerHTML='<a href=/m/'+w.value+'>Top</a> best of '+w.value, w.value=='iron' ? 2500 : 0)">Find</button>
        <div id=l><a href=/m/none>Top</a></div>""")
    for k, v in (("none", 1), ("zinc", 5), ("iron", 9)):
        page(f"/m/{k}", f"<h1>Top</h1><p>Amount: {v} mg</p>")
    actor = Planner([{"steps": [("fill", ("textbox", "Word"), "zinc"), ("click", ("button", "Find"), "")]}, {"steps": [("click", ("link", "Top"), "")], "expect": "Amount: {answer}", "answer": "1 mg"},
                     {"impossible": "enough"}], lambda routes: {"steps": ["iron", "", ""], "whole": True})
    eng = _eng(tmp_path, actor)
    assert eng.act(f"On {shop.url}/m find zinc and open the top one: which amount?", f"{shop.url}/m", fallback=False).answer == "5 mg"
    r = eng.act(f"In {shop.url}/m, what amount has the top result for iron?", f"{shop.url}/m", fallback=False)
    assert not r.ok and [s["verb"] for s in r.metadata["trace"]["steps"]] == ["fill", "click"], r.metadata
    eng.close()


def test_a_total_is_added_up_anew(tmp_path, shop, page):  # noqa: F811
    bills = lambda *xs: "<h1>Invoices</h1><table><tr><th>No.</th><th>Sum</th></tr>" + "".join(f"<tr><td>{i}</td><td>${x}.00</td></tr>" for i, x in enumerate(xs, 1)) + "</table>"  # noqa: E731
    page("/bills", bills(10, 20, 30))
    eng = _eng(tmp_path, Actor([{"done": True, "worked": "$60.00", "how": "total", "of": ["$10.00", "$20.00", "$30.00"], "evidence": "1\t$10.00\n2\t$20.00\n3\t$30.00"}, {"impossible": "x"}]))
    say = f"On {shop.url}/bills what do all the invoices come to?"
    assert eng.act(say, f"{shop.url}/bills", fallback=False).answer == "$60.00"
    page("/bills", bills(10, 20, 30, 40))
    assert not eng.act(say, f"{shop.url}/bills", fallback=False).ok
    eng.close()


def test_what_the_planner_names_sends_nothing(tmp_path, shop, page):  # noqa: F811
    page("/kit2", """<h1>Kit</h1><button onclick="o.textContent='Price: $31'">Price of the Kettle</button>
        <button onclick="fetch('/order',{method:'POST'});o.textContent='Price: $8'">Remind me</button><p id=o></p>""")
    asked = []
    for i, how in enumerate(({"commit_approved": True}, {"commit_approved": False}, {"confirm": lambda about: not asked.append(about)})):
        (tmp_path / str(i)).mkdir()
        actor = Planner([{"steps": [("click", ("button", "Price of the Kettle"), "")], "expect": "Price: {answer}", "answer": "$1"}, {"impossible": "enough"}],
                        lambda routes: {"steps": ["Remind me"], "whole": True})
        eng = _eng(tmp_path / str(i), actor)
        assert eng.act(f"On {shop.url}/kit2 tell me the price of the Kettle", f"{shop.url}/kit2", fallback=False).answer == "$31"
        r = eng.act(f"In {shop.url}/kit2, what about the Pan, how dear is it?", f"{shop.url}/kit2", fallback=False, **how)
        assert not r.ok and "wanted to send" in r.reason and not asked and not [w for w in shop.writes if w["path"] == "/order"], r.metadata
        eng.close()


def test_steps_of_one_form_take_one_look(tmp_path, shop, page):  # noqa: F811
    """What only the model knows (where a town lies), in two boxes and a hidden round one that its label is drawn for."""
    page("/sun", """<h1>Sun</h1><input id=a aria-label=Latitude><input id=b aria-label=Longitude>
        <input type=radio name=s id=e value=E style="position:absolute;left:-999em"><label for=e>East</label><input type=radio name=s id=w value=W style="position:absolute;left:-999em"><label for=w>West</label>
        <button onclick="o.textContent='Hours: '+a.value+'/'+b.value+'/'+document.querySelector('[name=s]:checked').value">Work out</button><p id=o></p>""")
    form = lambda a, b, side, *more: [("fill", ("textbox", "Latitude"), a), ("fill", ("textbox", "Longitude"), b), ("check", ("radio", side), ""), *more]  # noqa: E731
    actor = Planner([{"steps": form("60", "5", "East", ("click", ("button", "Work out"), "")), "expect": "Hours: {answer}", "answer": "1"},
                     {"note": "SAVED: Lisbon", "steps": form("38", "9", "West")}, {"read": {"answer": "38/9/W", "evidence": "Hours: 38/9/W"}}],
                    lambda routes: {"steps": ["?", "?", "?", ""], "whole": True})
    eng = _eng(tmp_path, actor)
    t = time.monotonic()
    assert eng.act(f"On {shop.url}/sun how many hours are there in Bergen?", f"{shop.url}/sun", fallback=False).answer == "60/5/E"
    r = eng.act(f"In {shop.url}/sun, what are the hours for Lisbon?", f"{shop.url}/sun", fallback=False)
    assert (r.answer, r.model_calls) == ("38/9/W", 3) and time.monotonic() - t < 12, r.metadata
    eng.close()


def test_only_the_steps_that_were_done_are_ticked_off():
    from compass.act_runner import _planned
    asked = [({"verb": v}, "?") for v in ("fill", "click", "keep", "keep")]
    assert [_planned(x, asked) for x in (["fill"], ["fill", "check"], [], ["click"], ["keep"], ["fill", "scroll"], ["fill", "click", "keep", "keep", "click"])] == [1, 2, 0, 0, 0, 0, 0]
    assert _planned(["keep"], asked[2:]) == _planned(["keep"] * 3, asked[2:]) == 2


def test_a_step_that_was_not_done_is_not_ticked_off(tmp_path, shop, page):  # noqa: F811
    """Two steps given at once, and the first opened a page: the second never ran."""
    page("/q", "<h1>Q</h1><a href=/q/1>North</a> <a href=/q/9>South</a>")
    for i in (1, 9):
        page(f"/q/{i}", f"<h1>{i}</h1><a href=/q/{i}1>Adults</a> <a href=/q/{i}2>Children</a> <a href=/q/end>Total</a>")
        for k in (1, 2):
            page(f"/q/{i}{k}", f"<h1>{i}{k}</h1><a href=/q/{i}{k}t>Total</a>")
            page(f"/q/{i}{k}t", f"<h1>Total</h1><p>Sum: {i}{k}</p>")
    page("/q/end", "<h1>Total</h1><p>Sum: 999</p>")
    click = lambda n: ("click", ("link", n), "")  # noqa: E731
    actor = Planner([{"steps": [click("North")]}, {"steps": [click("Adults")]}, {"steps": [click("Total")], "expect": "Sum: {answer}", "answer": "1"},
                     {"note": "SAVED: both", "steps": [click("South"), click("North")]}, {"impossible": "enough"}], lambda routes: {"steps": ["?", "?", ""], "whole": True})
    eng = _eng(tmp_path, actor)
    assert eng.act(f"On {shop.url}/q what is the sum for grown-ups in the north?", f"{shop.url}/q", fallback=False).answer == "11"
    r = eng.act(f"In {shop.url}/q, how many children in the south, in all?", f"{shop.url}/q", fallback=False)
    assert not r.ok and "NOW:" not in actor.seen[-1] and len(r.metadata["trace"]["steps"]) == 1, r.metadata
    eng.close()


def test_the_best_of_a_list_is_looked_for_again_once_the_list_says_something_else(tmp_path, shop, page):  # noqa: F811
    _foods(page)
    actor = Actor([*MOST, {"note": "SAVED: Brie", "steps": [("click", ("link", "Brie"), "")]}, {"read": {"answer": "4 g", "evidence": "Protein: 4 g"}}])
    eng = _eng(tmp_path, actor)
    actor.turns.insert(5, {"note": "SAVED: values", "steps": [("click", ("link", "All values (per 100 g)"), "")]})  # Brie's page is not the one that was saved
    ask = lambda: eng.act(f"On {shop.url}/foods which cheese has the most of the mineral, and how many grams of protein does it have?", f"{shop.url}/foods", fallback=False)  # noqa: E731
    assert ask().answer == "5 g"
    r = ask()
    assert (r.answer, r.model_calls) == ("5 g", 0), r.metadata  # the list is as it was
    page("/f/cheese", "<h1>Cheese</h1><a href=/f/cheese/brie>Brie</a> has 990 mg <a href=/f/cheese/gouda>Gouda</a> has 810 mg")
    r = ask()
    assert (r.answer, r.source, r.model_calls) == ("4 g", "action_repair", 3), r.metadata
    r = ask()
    assert (r.answer, r.model_calls) == ("4 g", 0), r.metadata
    eng.close()


def test_a_pick_is_not_taken_over_where_the_list_has_changed(tmp_path, shop, page):  # noqa: F811
    """The start page changed too, so the saved steps go on after a repair. And a pick between two that the task names."""
    def world(n, *foods):
        page("/w", f"<h1>Welcome</h1><p>Visitor {n}</p><a href=/w/list>List</a>")
        page("/w/list", "<h1>List</h1>" + "".join(f"<p><a href=/w/{f.lower()}>{f}</a> {v} mg</p>" for f, v in foods))
        for f, _ in foods:
            page(f"/w/{f.lower()}", f"<h1>{f}</h1><p>Protein: {len(f)} g</p>")
    click = lambda n, **k: {"steps": [("click", ("link", n), "")], **k}  # noqa: E731
    for i, ask in enumerate(("how much protein has the food with the most iron?", "Which has more iron, Rye or Naan, and how much protein is in it?")):
        world(1, ("Rye", 9), ("Naan", 2))
        (tmp_path / str(i)).mkdir()
        eng = _eng(tmp_path / str(i), Actor([click("List"), click("Rye", expect="Protein: {answer}", answer="1 g"), click("List", note="SAVED: list"), click("Naan", expect="Protein: {answer}", answer="1 g")]))
        assert eng.act(f"On {shop.url}/w {ask}", f"{shop.url}/w", fallback=False).answer == "3 g"
        world(2, ("Rye", 9), ("Naan", 20))
        r = eng.act(f"On {shop.url}/w {ask}", f"{shop.url}/w", fallback=False)
        assert r.answer == "4 g", r.metadata
        eng.close()


@pytest.mark.parametrize("say", ["What is the fee for the account paying over 8% interest?", "Between Rye and Naan, what is the fee of the one that pays the most?",
                                 "Which pays more interest than the others, and what is its fee?"])
def test_what_a_list_said_is_looked_at_again_whatever_the_words(tmp_path, shop, page, say):  # noqa: F811
    def world(rye, naan):
        page("/w", "<h1>Accounts</h1>" + "".join(f"<p><a href=/w/{n.lower()}>{n}</a> {v}%</p>" for n, v in (("Rye", rye), ("Naan", naan))))
    world(9, 2)
    page("/w/rye", "<h1>Rye</h1><p>Fee: $3</p>")
    page("/w/naan", "<h1>Naan</h1><p>Fee: $4</p>")
    click = lambda n, a: {"steps": [("click", ("link", n), "")], "expect": "Fee: {answer}", "answer": a}  # noqa: E731
    eng = _eng(tmp_path, Actor([click("Rye", "$3"), click("Naan", "$4")]))
    for want, calls in (("$3", 1), ("$3", 0), ("$4", 1)):
        if want == "$4":
            world(2, 9)
        r = eng.act(f"On {shop.url}/w: {say}", f"{shop.url}/w", fallback=False)
        assert (r.answer, r.model_calls) == (want, calls), r.metadata
    eng.close()


@pytest.mark.parametrize("draw,role,other", [
    (lambda n, v: "".join(f"<p><a href=/w/{x.lower()}>{x if i else f'<strong>{x}</strong>'}</a> {y}%</p>" for i, (x, y) in enumerate(zip(n, v))), "link", "Naan"),
    (lambda n, v: f"<p>Rates, in order: {v[0]}%, {v[1]}%</p><div>" + "".join(f"<p><a href=/w/{x.lower()}>{x}</a></p>" for x in n) + "</div>", "link", "Naan"),
    (lambda n, v: "".join(f"<p><a href=/w/{x.lower()}>{x}</a> {y}%</p>" for x, y in zip(n, v)), "link", "AB"),
    (lambda n, v: "".join(f"<p><button onclick=\"document.body.innerHTML='<h1>{x}</h1><p>Fee: ${len(x)}</p>'\">{x}</button> {y}%</p>" for x, y in zip(n, v)), "button", "Naan"),
], ids=["other markup", "rates elsewhere", "short name", "same page"])
def test_a_pick_is_seen_however_the_page_draws_it(tmp_path, shop, page, draw, role, other):  # noqa: F811
    for x in ("Rye", other):
        page(f"/w/{x.lower()}", f"<h1>{x}</h1><p>Fee: ${len(x)}</p>")
    click = lambda n: {"steps": [("click", (role, n), "")], "expect": "Fee: {answer}", "answer": f"${len(n)}"}  # noqa: E731
    eng = _eng(tmp_path, Actor([click("Rye"), click(other)]))
    for rates, want, calls in (((9, 2), "$3", 1), ((9, 2), "$3", 0), ((2, 9), f"${len(other)}", 1)):
        page("/w", "<h1>Accounts</h1>" + draw(("Rye", other), rates))
        r = eng.act(f"On {shop.url}/w: Between Rye and {other}, what is the fee of the one that pays the most?", f"{shop.url}/w", fallback=False)
        assert (r.answer, r.model_calls) == (want, calls), r.metadata
    eng.close()


def test_opening_what_the_task_names_or_sending_a_form_is_no_pick(tmp_path, shop, page):  # noqa: F811
    """The page before it may then say something else each time."""
    page("/w/r", "<h1>Rye</h1><a href=/w/rye>Rye</a><a href=/w/naan>Naan</a>")
    page("/w/rye", "<h1>Rye</h1><p>Fee: $3</p>")
    eng = _eng(tmp_path, Actor([{"steps": [("fill", ("textbox", "Find"), "Rye"), ("click", ("button", "Search"), "")]}, {"steps": [("click", ("link", "Rye"), "")], "expect": "Fee: {answer}", "answer": "$3"}]))
    for n, calls in ((1, 2), (2, 0)):
        page("/w", f"<h1>Start</h1><p>Visitor {n}</p><form action=/w/r><input name=q aria-label=Find><button>Search</button></form>")
        r = eng.act(f"On {shop.url}/w what is the fee of Rye?", f"{shop.url}/w", fallback=False)
        assert (r.answer, r.model_calls) == ("$3", calls), r.metadata
    eng.close()


@pytest.mark.parametrize("draw,step", [
    ("<label><input type=radio name=a onchange=\"show('{x}')\">{x}</label> {y}%", ("check", ("radio", "{x}"), "")),
    ("<button onclick=\"show('{x}')\">{x}</button> {y}%", ("click", ("button", "{x}"), "")),
    ("<a href=/w/{x}>{x}</a> {y}%", ("press", ("link", "{x}"), "Enter")),
    ("<button onclick=\"show('{x}')\">Close {x}</button> {y}%", ("click", ("button", "Close {x}"), "")),
], ids=["ticked", "opened in place", "Enter on a link", "named like a banner"])
def test_a_pick_after_the_offers_were_opened_on_the_same_page_is_looked_at_again(tmp_path, shop, page, draw, step):  # noqa: F811
    def world(*rates):
        page("/w", "<h1>Accounts</h1><button onclick=\"document.getElementById('o').hidden=false\">Show offers</button><div id=o hidden>" + "".join(
            f"<p>{draw.format(x=x, y=y)}</p>" for x, y in zip(("Rye", "Naan"), rates)) + "</div><p id=f></p><script>function show(x) { document.getElementById('f').textContent = 'Fee: $' + x.length }</script>")
    for x in ("Rye", "Naan"):
        page(f"/w/{x}", f"<h1>{x}</h1><p>Fee: ${len(x)}</p>")
    pick = lambda x: {"steps": [(step[0], (step[1][0], step[1][1].format(x=x)), step[2])], "expect": "Fee: {answer}", "answer": f"${len(x)}"}  # noqa: E731
    world(9, 2)
    eng = _eng(tmp_path, Actor([{"steps": [("click", ("button", "Show offers"), "")]}, pick("Rye"), pick("Naan")]))
    for want, calls in (("$3", 2), ("$3", 0), ("$4", 1)):
        if want == "$4":
            world(2, 9)
        r = eng.act(f"On {shop.url}/w: what is the fee for the account paying over 8% interest?", f"{shop.url}/w", fallback=False)
        assert (r.answer, r.model_calls) == (want, calls), r.metadata
    eng.close()


def test_after_a_repair_the_rest_of_the_same_task_is_still_held_to_its_pages(tmp_path, shop, page):  # noqa: F811
    """The list has another address by now, which the saved step after the repaired one does not know."""
    def world(n, naan, at):
        page("/w", f"<h1>Welcome</h1><p>Visitor {n}</p><a href={at}>List</a>")
        page(at.partition("?")[0], f"<h1>List</h1><p><a href=/w/rye>Rye</a> 9 mg</p><p><a href=/w/naan>Naan</a> {naan} mg</p>")
    page("/w/rye", "<h1>Rye</h1><p>Protein: 3 g</p>")
    page("/w/naan", "<h1>Naan</h1><p>Protein: 4 g</p>")
    click = lambda n, **k: {"steps": [("click", ("link", n), "")], **k}  # noqa: E731
    world(1, 7, "/w/list")
    eng = _eng(tmp_path, Actor([click("All"), click("Rye", expect="Protein: {answer}", answer="3 g"), click("All", note="SAVED: All"), click("Naan", expect="Protein: {answer}", answer="4 g")]))
    page("/w", "<h1>Welcome</h1><p>Visitor 1</p><a href=/w/list>All</a>")
    ask = lambda: eng.act(f"On {shop.url}/w how much protein has the food with the most iron?", f"{shop.url}/w", fallback=False)  # noqa: E731
    assert ask().answer == "3 g"
    world(2, 14, "/w/list?v=2")
    page("/w", "<h1>Welcome</h1><p>Visitor 2</p><a href='/w/list?v=2'>All</a>")
    r = ask()
    assert r.answer == "4 g", r.metadata
    eng.close()


def test_a_button_beside_the_box_of_a_form_is_a_pick_too(tmp_path, shop, page):  # noqa: F811
    def world(rye, naan):
        page("/w", "<h1>Accounts</h1><form><input aria-label=City><button>Search</button>" + "".join(
            f"<p><button type=button onclick=\"document.getElementById('f').textContent='Fee: ${len(x)}'\">{x}</button> {y}%</p>" for x, y in (("Rye", rye), ("Naan", naan))) + "</form><p id=f></p>")
    world(9, 2)
    pick = lambda x, *first: {"steps": [*first, ("click", ("button", x), "")], "expect": "Fee: {answer}", "answer": f"${len(x)}"}  # noqa: E731
    eng = _eng(tmp_path, Actor([pick("Rye", ("fill", ("textbox", "City"), "Boston")), pick("Naan")]))
    for want in ("$3", "$3", "$4"):
        if want == "$4":
            world(2, 9)
        r = eng.act(f"On {shop.url}/w with city Boston: what is the fee for the account paying over 8%?", f"{shop.url}/w", fallback=False)
        assert r.answer == want, r.metadata
    eng.close()


def test_the_same_task_with_its_route_named_by_the_agent_is_the_same_task(tmp_path, shop, page):  # noqa: F811
    def world(rye, naan):
        page("/w", "<h1>Accounts</h1>" + "".join(f"<p><a href=/w/{n.lower()}>{n}</a> {v}%</p>" for n, v in (("Rye", rye), ("Naan", naan))))
    world(9, 2)
    page("/w/rye", "<h1>Rye</h1><p>Fee: $3</p>")
    eng = _eng(tmp_path, Actor([{"steps": [("click", ("link", "Rye"), "")], "expect": "Fee: {answer}", "answer": "$3"}]))
    say = f"On {shop.url}/w: what is the fee for the account paying over 8%?"
    r = eng.act(say, f"{shop.url}/w", fallback=False)
    assert r.answer == "$3"
    agent, sid = AgentActions(eng), eng.store.all_action_skills()[0]["skill_id"]
    out = agent.start(say, f"{shop.url}/w", skill_id=sid)
    assert (out["answer"], out["source"]) == ("$3", "action_template_replay"), out  # and no less is asked of its answer
    world(2, 9)
    for sid in ("", eng.store.all_action_skills()[0]["skill_id"]):
        out = agent.start(say, f"{shop.url}/w", skill_id=sid)
        assert out["status"] == "driving" and not out.get("answer"), out
        agent.close(out["session_id"])
    eng.close()


def test_going_back_to_a_list_whose_address_holds_a_code(tmp_path, shop, page):  # noqa: F811
    """What Rye said decided on Naan. The code of the city goes with the city, and the task is still known by its own words."""
    def world(rye):
        page("/w", "<h1>Accounts</h1><form action=/w/list><select name=city aria-label=City><option>-<option value=BOS>Boston</select><button>Go</button></form>")
        page("/w/list", f"<h1>List</h1><p>Rye now {rye}%</p><p><a href=/w/rye>Rye</a></p><p><a href=/w/naan>Naan</a></p>")
        page("/w/rye", f"<h1>Rye</h1><p>Rate: {rye}%</p><p>Fee: $3</p>")
    page("/w/naan", "<h1>Naan</h1><p>Fee: $4</p>")
    world(2)
    turns = [{"steps": [("choose", ("combobox", "City"), "Boston"), ("click", ("button", "Go"), "")]}, {"steps": [("click", ("link", "Rye"), "")]}, {"steps": [("back", None, "")]},
             {"steps": [("click", ("link", "Naan"), "")], "expect": "Fee: {answer}", "answer": "$4", "params": {"city": "Boston"}}]
    eng = _eng(tmp_path, Actor([*turns, {"impossible": "only looking"}]))
    ask = lambda: eng.act(f"On {shop.url}/w in Boston: what is the fee of Rye if it pays over 8%, else of Naan?", f"{shop.url}/w", fallback=False)  # noqa: E731
    assert ask().answer == "$4"
    r = ask()
    assert (r.answer, r.model_calls, r.metadata["route"]) == ("$4", 0, "template"), r.metadata  # the answer has to be of the right page
    world(9)
    assert ask().answer is None
    eng.close()


def test_the_same_task_with_a_code_in_the_address_reads_no_other_card(tmp_path, shop, page):  # noqa: F811
    page("/w", "<h1>Delivery</h1><form action=/w/fee><select name=city aria-label=City><option>-<option value=BOS>Boston</select><button>Go</button></form>")
    page("/w/fee", "<h1>Delivery to Boston</h1><p>Fee: $3</p>")
    eng = _eng(tmp_path, Actor([{"steps": [("choose", ("combobox", "City"), "Boston"), ("click", ("button", "Go"), "")], "expect": "Fee: {answer}", "answer": "$3", "params": {"city": "Boston"}},
                                {"impossible": "no delivery there"}]))
    ask = lambda: eng.act(f"On {shop.url}/w what is the delivery fee for Boston?", f"{shop.url}/w", fallback=False)  # noqa: E731
    assert ask().answer == "$3"
    page("/w/fee", "<h1>Delivery to Boston</h1><p>Unavailable</p><div><a href=/w/chi><h2>Chicago</h2><p>Fee: $8</p></a></div>")
    r = ask()
    assert r.answer is None, r.metadata
    eng.close()


def test_a_code_in_the_address_does_not_let_a_changed_page_answer(tmp_path, shop, page):  # noqa: F811
    form = "<form action=/w/{}><select name=city aria-label=City><option>-<option value=BOS>Boston</select><button>Go</button></form>"
    pages = {"a": ("which is the cheapest delivery fee for Boston?", "<h1>Delivery to Boston</h1><p>Rye: $3</p><p>Naan: $4</p>", "<h1>Delivery to Boston</h1><p>Rye: $3</p><p>Naan: $1</p>", "Rye: {answer}"),
             "b": ("what is the Express delivery fee for Boston?", "<h1>Delivery to Boston</h1><p>Fee: $3</p><p>Service: Express</p>", "<h1>Delivery to Boston</h1><p>Fee: $8</p><p>Service: Standard</p>", "Fee: {answer}")}
    for n, (ask, was, now, line) in pages.items():
        page(f"/f{n}", "<h1>Delivery</h1>" + form.format(n))
        page(f"/w/{n}", was)
        (tmp_path / n).mkdir()
        eng = _eng(tmp_path / n, Actor([{"steps": [("choose", ("combobox", "City"), "Boston"), ("click", ("button", "Go"), "")], "expect": line, "answer": "$3", "params": {"city": "Boston"}},
                                        {"impossible": "changed"}]))
        go = lambda: eng.act(f"On {shop.url}/f{n} {ask}", f"{shop.url}/f{n}", fallback=False)  # noqa: B023, E731
        assert [go().answer, go().answer] == ["$3", "$3"]
        page(f"/w/{n}", now)
        r = go()
        assert r.answer is None, r.metadata
        eng.close()


def test_a_value_that_stood_there_before_is_no_reason_to_take_the_other_one(tmp_path, shop, page):  # noqa: F811
    """The page on the way changed, so the model clicks again. Its "Fee: {answer}" fits two fees now, one of them seen on the way."""
    page("/w", "<h1>Delivery</h1><a href=/w/boston>Boston</a>")
    page("/w/boston", "<h1>Boston</h1><a href=/w/std>Shipping options</a>")
    page("/w/std", "<h1>Boston</h1><h2>Standard delivery</h2><p id=std>Fee: $3</p>")
    end = {"steps": [("click", ("link", "Shipping options"), "")], "expect": "Fee: {answer}", "answer": "$3", "params": {"city": "Boston"}}
    eng = _eng(tmp_path, Actor([{"steps": [("click", ("link", "Boston"), "")]}, end, end, {"done": True, "answer": "$3", "evidence": "Fee: $3"}]))
    ask = lambda: eng.act(f"On {shop.url}/w what is the standard delivery fee for Boston?", f"{shop.url}/w", fallback=False)  # noqa: E731
    assert ask().answer == "$3"
    page("/w/boston", "<h1>Boston</h1><p>Fee: $3</p><a href=/w/std>Shipping options</a>")
    page("/w/std", "<h1>Boston</h1><h2>Standard delivery</h2><p id=std>Fee: $3</p><h2>Express delivery</h2><p>Fee: $8</p>")
    r = ask()
    assert r.answer == "$3", r.metadata
    eng.close()


def test_going_back_to_the_home_page_of_a_site(tmp_path, monkeypatch):
    from tests.test_compass_replay_waits import site as made
    start = made.__wrapped__() if hasattr(made, "__wrapped__") else made.__pytest_wrapped__.obj()
    rate = [2]
    up = next(start)(lambda path, _q, _c: {"/": "<h1>Accounts</h1><p><a href=/rye>Rye</a></p><p><a href=/naan>Naan</a></p>", "/rye": f"<h1>Rye</h1><p>Rate: {rate[0]}%</p><p>Fee: $3</p>",
                                          "/naan": "<h1>Naan</h1><p>Fee: $4</p>"}.get(path, ""))
    eng = _eng(tmp_path, Actor([{"steps": [("click", ("link", "Rye"), "")]}, {"steps": [("back", None, "")]}, {"steps": [("click", ("link", "Naan"), "")], "expect": "Fee: {answer}", "answer": "$4"},
                                {"impossible": "only looking"}]))
    for rate[0], want in ((2, "$4"), (2, "$4"), (9, None)):
        assert eng.act(f"On {up.url}/ what is the fee of Rye if it pays over 8%, else of Naan?", f"{up.url}/", fallback=False).answer == want
    eng.close()
