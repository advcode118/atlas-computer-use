"""Another question about the same kind of page: the saved steps lead there, and the page's own labels often answer it."""
from __future__ import annotations

import pytest

from compass.act_agent import AgentActions
from compass.actions import acting_params, fact_as_asked, label_names, other_question
from tests.test_compass_actions import Actor, _eng
from tests.test_compass_several import _go, page, shop  # noqa: F401

pytestmark = pytest.mark.filterwarnings("ignore")
ITEMS = {"Iron plate": ("100", "1,000", "Smelting"), "Coal": ("50", "500", "Mining"), "Stone brick": ("100", "600", "Smelting")}


@pytest.fixture
def items(page):  # noqa: F811
    page("/items", "<h1>Items</h1>" + "".join(f"<p><a href='/item-{i}'>{n}</a></p>" for i, n in enumerate(ITEMS)))
    for i, (n, (stack, rocket, how)) in enumerate(ITEMS.items()):
        page(f"/item-{i}", f"<h1>{n}</h1><table><tr><th>Stack size</th><td>{stack}</td></tr><tr><th>Rocket capacity</th><td>{rocket}[1]</td></tr></table>"
             f"<p>Made by: {how}</p><p>The colour of {n} is grey {i}.</p>", n)


def _first(n="Iron plate"):
    return {"steps": [("click", ("link", n), "")], "expect": "Stack size {answer}", "answer": "1", "params": {"item": n}},


def test_a_fact_the_page_labels_needs_no_model_and_any_other_one_look(tmp_path, shop, items):  # noqa: F811
    actor = Actor([*_first(), {"read": {"answer": "grey 1", "evidence": "The colour of Coal is grey 1."}}])
    eng = _eng(tmp_path, actor)
    ask = lambda item, what: _go(eng, shop, "/items", f"open the page of {item} and tell me {what}")  # noqa: E731
    assert ask("Iron plate", "its stack size").answer == "100"
    for item, what, want, calls in (("Coal", "its rocket capacity", "500", 0), ("Stone brick", "the rocket capacity its page gives", "600", 0),
                                    ("Coal", "its colour", "grey 1", 1), ("Stone brick", "its colour", "grey 2", 0), ("Coal", "its stack size", "50", 0)):
        r = ask(item, what)
        assert (r.answer, r.model_calls) == (want, calls), (item, what, r.reason, r.metadata.get("replay_failed"))
    assert not any("new_task" in x for x in actor.seen)  # the router was never asked
    eng.close()


def test_a_label_on_the_page_of_another_thing_is_not_read(tmp_path, shop, items, page):  # noqa: F811
    eng = _eng(tmp_path, Actor([*_first(), {"read": {}}, {"impossible": "that is another item"}]))
    assert _go(eng, shop, "/items", "open the page of Iron plate and tell me its stack size").answer == "100"
    page("/item-1", "<h1>Charcoal</h1><table><tr><th>Rocket capacity</th><td>7</td></tr></table><input aria-label=Search value=Coal>", "Charcoal")
    assert _go(eng, shop, "/items", "open the page of Coal and tell me its rocket capacity").answer is None
    eng.close()


def test_an_agent_gets_the_labelled_fact_at_once(tmp_path, shop, items):  # noqa: F811
    eng = _eng(tmp_path, Actor([*_first()]))
    _go(eng, shop, "/items", "open the page of Iron plate and tell me its stack size")
    acts = AgentActions(eng)
    ask = lambda what: acts.start(f"On {shop.url}/items open the page of Coal and tell me {what}", f"{shop.url}/items")  # noqa: E731
    assert ask("its rocket capacity")["answer"] == "500"
    out = ask("its colour")
    assert out["status"] != "verified" and "The colour of Coal" in out["page"]  # the page is open: only the answer is left
    eng.close()


SAVED = "On https://x.test/ search for {item}, open its page and tell me its stack size"


@pytest.mark.parametrize("task, names", [
    ("On https://x.test/ search for Coal, open its page and tell me its rocket capacity", ["rocket capacity"]),
    ("On https://x.test/ search for Coal, open its page and tell me which family it belongs to", ["family"]),
    ("On https://x.test/ search for Coal, open its page and tell me the number of recipes.", ["number of recipes", "recipes"]),
    ("On https://x.test/ search for Coal, open its page and tell me its stack size", None),  # the same question
    ("On https://x.test/ search for Coal, open its page and tell me its price and add it to the cart", None),
    ("On https://x.test/ search for Coal and tell me its rocket capacity", None),  # another way
    ("On https://x.test/ search for Coal, open its page and buy its rocket capacity", None),
])
def test_which_tasks_only_ask_something_else(task, names):
    got = other_question(SAVED, task.casefold())
    assert (got and got[1]) == names and (not got or got[0]["item"] == "coal")


def test_a_question_before_the_name():
    got = other_question("tell me the price of the {item}", "tell me the weight of the oak desk")
    assert got[1] == ["weight"] and got[0]["item"] == "oak desk"


def test_a_route_that_ends_at_one_fixed_address_serves_no_other_name():
    steps = [{"verb": "fill", "value": "{v}", "target": {"name": "Search"}},
             {"verb": "goto", "value": "https://x.test/card/7", "one_thing": True, "before": "/find?q={v}", "after": {"url": "/card/7"}}]
    skill = {"steps": steps, "answer": {"kind": "literal", "beside": {"param": "v"}}}
    assert acting_params(skill) == set()
    assert acting_params({**skill, "steps": [*steps, {"verb": "fill", "value": "{v}", "target": {"name": "Note"}}]}) == {"v"}


def test_a_label_in_other_words_counts_only_for_a_value_of_the_sort_asked(tmp_path, shop, page):  # noqa: F811
    row = lambda k, v: f"<tr><th>{k}</th><td>{v}</td></tr>"  # noqa: E731
    page("/boats", "<h1>Boats</h1>" + "".join(f"<p><a href='/b{i}'>{n}</a></p>" for i, n in enumerate(("Vesta", "Juno", "Ceres"))))
    page("/b0", "<h1>Vesta</h1><table>" + row("Crew", "44") + "</table>", "Vesta")
    page("/b1", "<h1>Juno</h1><table>" + row("Crew", "39") + row("Commissioned", "17 Dec 1938 (Kiel)") + row("Range", "8,700 miles") + row("Genres", "Submarine") + row("Designed by", "Otto Ruge")
         + row("Built", "2000 units") + row("Top speed", "120 km/h") + row("Weight", "12 kg/m") + row("Ratings", "1,204") + row("Orders", "88") + row("Opened", "3 May 1950") + row("Published", "4 June 1994")
         + row("Original edition", "1951") + row("Owners", "Red Line") + "</table>"
         "<h2>People also look at</h2><div><h3><a href='/b0'>Vesta</a></h3><p>Stock <strong>4</strong></p><p>Berth: 9</p><table>" + row("Draught", "7 m") + "</table><div><span>Mooring</span><span>North</span></div></div>", "Juno")
    page("/b2", "<h1>Ceres</h1><table>" + row("Crew", "40") + row("Commissioned", "in Kiel") + row("Launched", "3 May 1939, again 9 June 1941") + row("Range", "14,000 km (8,700 miles)") + row("Designed by", "1938")
         + row("Genres", "2") + "</table>", "Ceres")
    asked = [("Juno", "the date it was commissioned", "17 Dec 1938"), ("Juno", "the year it was commissioned", "1938"), ("Juno", "its range in miles", "8,700 miles"), ("Juno", "its genre", "Submarine"),
             ("Juno", "who designed it", "Otto Ruge"), ("Juno", "the year it was opened", "1950"), ("Juno", "its range in km", None),
             ("Juno", "its rating", None), ("Juno", "its order", None), ("Juno", "its owner", None),  # how many of them, or all of them
             ("Juno", "the date it was first published", None), ("Juno", "the date it was originally published", None), ("Juno", "the date it was first opened", None), ("Juno", "the date it was officially opened", None),
             ("Juno", "the year it was built", None), ("Juno", "its top speed in km", None), ("Juno", "its weight in kg", None),
             ("Juno", "its stock", None), ("Juno", "its berth", None), ("Juno", "its draught", None), ("Juno", "its mooring", None),  # those of the Vesta
             ("Ceres", "the date it was commissioned", None), ("Ceres", "the year it was launched", None), ("Ceres", "its range in miles", None), ("Ceres", "who designed it", None), ("Ceres", "its genre", None)]
    eng = _eng(tmp_path, Actor([{"steps": [("click", ("link", "Vesta"), "")], "expect": "Crew {answer}", "answer": "44", "params": {"boat": "Vesta"}}]))
    assert _go(eng, shop, "/boats", "open the page of Vesta and tell me its crew").answer == "44"
    acts, wrong = AgentActions(eng), []
    for boat, what, want in asked:
        out = acts.start(f"On {shop.url}/boats open the page of {boat} and tell me {what}", f"{shop.url}/boats")
        if out.get("answer") != want:
            wrong.append((boat, what, out.get("answer")))
        if out.get("session_id"):
            acts.close(out["session_id"])
    eng.close()
    assert not wrong


def test_what_a_page_may_call_a_fact():
    assert label_names("date it was commissioned")[0] == "commissioned" and label_names("cook time in minutes") == ["cook time"] and label_names("network it was on") == ["network"]
    assert "color of its streak" in label_names("colour of its streak") and "license" in label_names("licence") and label_names("stack size") == []
    assert all("first" in x for x in label_names("date it was first published")) and all("originally" in x for x in label_names("year it was originally built"))
    assert label_names("speed of this car") == [] and label_names("price it was sold for") == []
    assert fact_as_asked("boiling point in \u00b0c", "184.4 \u00b0C") and not fact_as_asked("boiling point in \u00b0c", "363 \u00b0F") and not fact_as_asked("average rain in may", "40 mm")
    assert fact_as_asked("cook time in minutes", "10 mins") and not fact_as_asked("cook time in minutes", "1 hr 10 mins") and not fact_as_asked("price in euros", "$45")
    for asked, said in (("top speed in km", "120 km/h"), ("top speed in km", "120 km per hour"), ("weight in kg", "12 kg/m"), ("weight in kg", "12 kg per box"), ("area in km", "30 km\u00b2"), ("length in m", "5 m x 3 m"),
                        ("year it was built", "2000 units"), ("year it was built", "1990 of them"), ("year it was built", "1990-2004"), ("year it was built", "2,000"), ("date it was opened", "3 May 1950 (again 1960)"),
                        ("date it was opened", "not before 3 May 1950"), ("year it was sold", "c. 1950 or 1951")):
        assert fact_as_asked(asked, said) is None, (asked, said)
