"""Another question about the same kind of page: the saved steps lead there, and the page's own labels often answer it."""
from __future__ import annotations

import pytest

from compass.act_agent import AgentActions
from compass.actions import acting_params, other_question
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


ROW = "<tr><th>{}</th><td>{}</td></tr>".format
DETAILS = "<section><h2><a href='/specs'>Details</a></h2>%s</section><aside><h2>Similar</h2><div><b>Vesta</b>%s</div></aside>"
LOOKS = {  # what a page says, what is asked of it, and the only right answer if there is one
    # a label that is only like the question is about something else as often as not
    "a web page of its own date": ("<p>Published: 12 Nov 2026</p><p>First published: 1951</p>", "the year it was published", "1951"), "planned": ("<p>Built: 1950 (planned)</p>", "the year it was built", None),
    "who made the site": ("<footer><p>Designed by: Studio Nine</p></footer>", "who designed it", None), "a menu": ("<p>By Ann Lee</p><div><b>Authors</b><span>All authors A-Z</span></div>", "its author", "Ann Lee"),
    "a menu of genres": ("<div><h4>Genres</h4><ul><li><a href='/g/1'>Fiction</a></li><li><a href='/g/2'>Poetry</a></li></ul></div>", "its genre", None),
    "a unit": ("<p>Range: 14,000 km (8,700 miles)</p>", "its range in miles", None), "several": ("<p>Ratings: 1,204</p>", "its rating", None),
    "the way it is spelt": ("<table>" + ROW("Color", "Red") + ROW("License", "MIT") + "</table>", "its colour", "Red"), "the way it is spelt here": ("<p>Licence: MIT</p>", "its license", "MIT"),
    # two values on one page, one of them of another thing: no answer, whatever the page's own section is called
    "own section, lines": (DETAILS % ("<p>Stock: 12</p>", "<p>Stock: 4</p>"), "its stock", "12"), "own section, tables": (DETAILS % (f"<table>{ROW('Stock', 12)}</table>", f"<table>{ROW('Stock', 4)}</table>"), "its stock", "12"),
    "own section, a list": (DETAILS % ("<dl><dt>Stock</dt><dd>12</dd></dl>", "<dl><dt>Stock</dt><dd>4</dd></dl>"), "its stock", "12"), "own section, blocks": (
        DETAILS % ("<div><span>Stock</span><span>12</span></div>", "<div><span>Stock</span><span>4</span></div>"), "its stock", "12"),
    "both ways": (f"<table>{ROW('Stock', 12)}</table><table>{ROW('Stock', 4)}</table><p>Stock: 7</p>", "its stock", None),
    # what only the card of another thing says
    "a card": ("<h2>Others</h2><div><h3><a href='/b0'>Vesta</a></h3><p>Berth: 9</p></div>", "its berth", None), "a card's table": (f"<h2>Others</h2><div><h3><a href='/b0'>Vesta</a></h3><table>{ROW('Berth', 9)}</table></div>", "its berth", None),
    "a card that agrees": (f"<table>{ROW('Berth', 9)}</table><h2>Others</h2><div><h3><a href='/b0'>Vesta</a></h3><p>Berth: 9</p></div>", "its berth", "9"),
    "a filter": ("<div><span>Color</span><ul><li>Red</li><li>Blue</li><li>Green</li></ul></div>", "its colour", None), "a filter under its very name": ("<div><span>Colour</span><ul><li>Red</li><li>Blue</li></ul></div>", "its colour", None),
}


def test_a_page_answers_the_next_question_only_under_that_very_name(tmp_path, shop, page):  # noqa: F811
    names = [f"Juno {chr(65 + i // 5)}{'aeiou'[i % 5]}x" for i in range(len(LOOKS))]
    page("/boats", "<h1>Boats</h1>" + "".join(f"<p><a href='/b{i}'>{n}</a></p>" for i, n in enumerate(["Vesta", *names])))
    page("/b0", f"<h1>Vesta</h1><table>{ROW('Crew', 44)}</table>", "Vesta")
    for i, (n, (body, *_)) in enumerate(zip(names, LOOKS.values()), 1):
        page(f"/b{i}", f"<header><h1>{n}</h1></header><table>{ROW('Crew', 39)}</table>{body}", n)
    eng = _eng(tmp_path, Actor([{"steps": [("click", ("link", "Vesta"), "")], "expect": "Crew {answer}", "answer": "44", "params": {"boat": "Vesta"}}]))
    assert _go(eng, shop, "/boats", "open the page of Vesta and tell me its crew").answer == "44"
    acts, wrong, right = AgentActions(eng), [], []
    for n, (what, (_, asked, want)) in zip(names, LOOKS.items()):
        out = acts.start(f"On {shop.url}/boats open the page of {n} and tell me {asked}", f"{shop.url}/boats")
        if got := out.get("answer"):
            (right if got == want else wrong).append((what, got))
        if out.get("session_id"):
            acts.close(out["session_id"])
    eng.close()
    assert not wrong and {"the way it is spelt", "the way it is spelt here", "a card that agrees"} <= {w for w, _ in right}, right


def test_only_the_spelling_of_a_fact_may_differ():
    asks = lambda fact: other_question("Open the page of {boat} and tell me its crew", f"open the page of juno and tell me {fact}")[1]  # noqa: E731
    assert asks("its colour") == ["colour", "color"] and asks("the license of it") == ["license of it", "licence of it"] and asks("its genre") == ["genre"]
    assert asks("the year it was published") == ["year it was published"] and asks("who designed it") == ["who designed it"] and asks("its range in miles") == ["range in miles"]
