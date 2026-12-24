"""What slowed the repeats of blind set 23, and its one wrong answer: result cards, month names, unit boxes, filters."""
from __future__ import annotations

import pytest

from compass.actions import acting_params, card_under, read_card
from tests.test_compass_actions import Actor, _eng
from tests.test_compass_several import _go, page, shop  # noqa: F401

pytestmark = pytest.mark.filterwarnings("ignore")

WORKS = [("The Hay Wain", "John Constable", "1821"), ("Whistlejacket", "George Stubbs", "About 1762"), ("Scrub", "George Stubbs", "About 1770"),
         ("Self Portrait", "Rembrandt", "1669"), ("Self Portrait", "Paul Cezanne", "1880"), ("Stratford Mill", "John Constable", "1820")]
SEARCH = """<h1>The collection</h1><input id=q aria-label="Search by keyword"><button onclick="find()">Submit</button><div id=r></div><script>
const W = %s; function find() { const t = q.value.toLowerCase(), by = (W.find(w => w[0].toLowerCase() === t) || [])[1];
  r.innerHTML = W.filter(w => w[0].toLowerCase() === t).concat(W.filter(w => w[0].toLowerCase() !== t && w[1] === by)).map(w =>
    `<article><h3>${w[0]}</h3><p>Artist: ${w[1]}</p><p>Date made: ${w[2]}</p></article>`).join(''); }</script>""" % [list(w) for w in WORKS]


def test_the_date_is_read_in_the_card_of_the_painting(tmp_path, shop, page):  # noqa: F811
    page("/works", SEARCH)
    actor = Actor([{"steps": [("fill", ("textbox", "Search by keyword"), "The Hay Wain"), ("click", ("button", "Submit"), "")]},
                   {"done": True, "answer": "1821", "evidence": "Date made: 1821", "params": {"painting": "The Hay Wain"}}])
    eng = _eng(tmp_path, actor)
    say = "search for the painting {} and tell me the year it was made"
    assert _go(eng, shop, "/works", say.format("The Hay Wain")).answer == "1821"
    for what, want in (("Whistlejacket", "About 1762"), ("Scrub", "About 1770"), ("Stratford Mill", "1820"), ("The Hay Wain", "1821")):
        r = _go(eng, shop, "/works", say.format(what))
        assert (r.answer, r.model_calls) == (want, 0), (what, r.reason, r.metadata)
    assert _go(eng, shop, "/works", say.format("Self Portrait")).answer is None  # two of that name: which one?
    eng.close()


def test_a_card_says_one_thing_or_nothing():
    spec = {"kind": "pattern", "pre": "1879-", "post": "", "answer": "1961"}
    text = "Results\nVanessa Bell\n1879-1961\nThe Letter\nVanessa Bell\nabout art"
    card = card_under(spec, text, {"artist": "Vanessa Bell"}, {"artist"})
    assert card == ["{artist}", 1, []]
    assert card_under(spec, text, {"artist": "Vanessa Bell"}, set()) is None  # not searched for: the page may be about her alone
    other = "Paul Nash\n1889-1946\nBlue House\nPaul Nash\n1919-22\nBehind the Inn"
    assert read_card(spec, card, other, {"artist": "Paul Nash"})[0] == "1946"  # 1919-22 is when a picture was made
    assert read_card(spec, card, other + "\nPaul Nash\n1901-1977", {"artist": "Paul Nash"})[0] is None
    assert read_card(spec, card, other, {"artist": "Naum Gabo"})[0] is None
    ship = {"kind": "pattern", "pre": "Launched in ", "post": "", "answer": "1901"}
    card = card_under(ship, "Alba\nThis ship\nLaunched in 1901\nBree\nThis ship\nLaunched in 1902", {"ship": "Alba"}, set())
    assert card == ["{ship}", 2, ["this ship"]]
    assert read_card(ship, card, "Cora\nHer sister\nLaunched in 1950", {"ship": "Cora"})[0] is None  # that line is about another one


TREES = {"Quercus robur": ("Fagaceae", "Pedunculate oak"), "Taxus baccata": ("Taxaceae", "Yew")}


@pytest.mark.parametrize("filters", ["".join(f"<a href='?family={x}'>{x}</a> " for x in ("Asteraceae", "Fabaceae", "Poaceae")),
                                     "".join(f"<label><input type=checkbox>{x}</label> " for x in ("Asteraceae", "Fabaceae"))], ids=["links", "boxes"])
def test_a_filter_is_no_fact_about_the_plant(tmp_path, shop, page, filters):  # noqa: F811
    page("/plants", "<h1>Plants</h1>" + "".join(f"<p><a href='/plant-{i}'>{n}</a></p>" for i, n in enumerate(TREES)))
    for i, (n, (_family, name)) in enumerate(TREES.items()):
        page(f"/plant-{i}", f"<h1>{n}</h1><section><span>Family</span><div>{filters}</div></section><table><tr><th>Common name</th><td>{name}</td></tr></table>", n)
    eng = _eng(tmp_path, Actor([{"steps": [("click", ("link", "Taxus baccata"), "")]},
                                {"done": True, "answer": "Yew", "evidence": "Common name Yew", "params": {"plant": "Taxus baccata"}}, {"read": {}}, {"impossible": "the page does not say"}]))
    assert _go(eng, shop, "/plants", "open Taxus baccata and tell me its common name").answer == "Yew"
    assert _go(eng, shop, "/plants", "open Quercus robur and tell me its family").answer is None
    assert _go(eng, shop, "/plants", "open Quercus robur and tell me its common name").answer == "Pedunculate oak"
    eng.close()


def test_a_row_headed_jan_is_january(tmp_path, shop, page):  # noqa: F811
    rows = {"Vermont": [("Jan", 29, 13), ("Mar", 41, 24), ("Sept", 73, 53)], "Arizona": [("Jan", 68, 46), ("Mar", 78, 55), ("Sept", 100, 78)]}
    page("/climate", "<h1>States</h1>" + "".join(f"<p><a href='/state-{n}'>{n}</a></p>" for n in rows))
    for n, months in rows.items():
        page(f"/state-{n}", f"<h1>{n}</h1><p>In January it is cold.</p><table><tr><th>Month<th>High<th>Low</tr>" + "".join(
            f"<tr><th><abbr>{m}</abbr></th><td>{a}</td><td>{b}</td></tr>" for m, a, b in months) + "</table>", n)
    eng = _eng(tmp_path, Actor([{"steps": [("click", ("link", "Vermont"), "")]},
                                {"done": True, "answer": "29", "evidence": "Jan 29 13", "params": {"state": "Vermont", "month": "January"}}]))
    say = "open the page of {} and tell me the average high in {}"
    assert _go(eng, shop, "/climate", say.format("Vermont", "January")).answer == "29"
    for state, month, want in (("Arizona", "March", "78"), ("Vermont", "September", "73"), ("Arizona", "January", "68")):
        r = _go(eng, shop, "/climate", say.format(state, month))
        assert (r.answer, r.model_calls) == (want, 0), (state, month, r.reason, r.metadata)
    assert _go(eng, shop, "/climate", say.format("Arizona", "June")).answer is None
    eng.close()


UNITS = """<h1>Lengths</h1><form onsubmit="event.preventDefault(); const e = document.activeElement; foot.value = e.value * F[e.name]; history.replaceState(null, '', '?u=' + e.name + '&v=' + e.value)">
<label>furlong <input name=furlong></label><label>chain <input name=chain></label><label>inch <input name=inch></label><label>foot <input id=foot></label><input type=submit hidden></form>
<script>const F = {furlong: 660, chain: 66, inch: 1 / 12};</script>"""


def test_the_box_is_the_one_of_the_unit_named(tmp_path, shop, page):  # noqa: F811
    page("/lengths", UNITS)
    eng = _eng(tmp_path, Actor([{"steps": [("fill", ("textbox", "furlong"), "7"), ("press", ("textbox", "furlong"), "Enter")]},
                                {"done": True, "answer": "4620", "evidence": 'Box "foot": 4620', "params": {"n": "7", "unit": "furlongs"}}]))
    say = "convert {} {} and tell me the result in feet"
    assert _go(eng, shop, "/lengths", say.format(7, "furlongs")).answer == "4620"
    for n, unit, want in ((23, "chains", "1518"), (36, "inches", "3"), (9, "furlongs", "5940")):
        r = _go(eng, shop, "/lengths", say.format(n, unit))
        assert (r.answer, r.model_calls) == (want, 0), (n, unit, r.reason, r.metadata)
    assert _go(eng, shop, "/lengths", say.format(9, "leagues")).answer is None  # there is no such box
    eng.close()


def test_an_answer_with_an_arrow_after_it_is_known_by_its_place(tmp_path, shop, page):  # noqa: F811
    dogs = {"Whippet": "Hound", "Samoyed": "Working"}
    page("/dogs", "<h1>Dogs</h1>" + "".join(f"<p><a href='/dog-{n}'>{n}</a></p>" for n in dogs))
    for n, g in dogs.items():
        page(f"/dog-{n}", f"<h1>{n}</h1><div><a class=grp href='/g'>{g} Group \u00bb</a><p>calm</p></div>", n)
    eng = _eng(tmp_path, Actor([{"steps": [("click", ("link", "Whippet"), "")]}, {"done": True, "answer": "Hound Group", "evidence": "Hound Group \u00bb", "params": {"dog": "Whippet"}}]))
    assert _go(eng, shop, "/dogs", "open Whippet and tell me its group").answer == "Hound Group"
    r = _go(eng, shop, "/dogs", "open Samoyed and tell me its group")
    assert "Working Group" in str(r.answer) and r.model_calls == 0, (r.answer, r.metadata)
    eng.close()


DUE = """<h1>Due date</h1><form action=/due-done><label>Day <select name=d><option>4<option>12</select></label>
<label>Cycle <select name=c><option>28<option>31</select></label><button>Calculate</button></form>"""


def test_a_setting_left_as_it_was_is_not_what_the_task_names(tmp_path, shop, page):  # noqa: F811
    """The first visit left the cycle at 28. Its address says 28 too, but a task with 31 must not get the date for 28: the cycle is set, or the model asked."""
    page("/due", DUE)
    page("/due-done", "<h1>Result</h1><p>Your due date is <b id=o></b></p><script>const q = new URLSearchParams(location.search); o.innerText = 'May ' + (+q.get('d') + +q.get('c') - 21);</script>")
    eng = _eng(tmp_path, Actor([{"steps": [("choose", ("combobox", "Day"), "4"), ("click", ("button", "Calculate"), "")]},
                                {"done": True, "answer": "May 11", "evidence": "Your due date is May 11", "params": {"day": "4", "cycle": "28"}},
                                {"impossible": "stop here"}, {"impossible": "stop here"}]))
    say = "work out the due date for a period on day {} with a cycle of {} days"
    assert _go(eng, shop, "/due", say.format(4, 28)).answer == "May 11"
    assert _go(eng, shop, "/due", say.format(12, 31)).answer in (None, "May 22")
    r = _go(eng, shop, "/due", say.format(12, 28))
    assert r.answer in (None, "May 19"), r.answer
    eng.close()


def test_which_numbers_steer_a_route():
    steps = [{"verb": "choose", "target": {"name": "Day"}, "value": "{day}"}, {"verb": "click", "target": {"name": "Go"}, "after": {"url": "/r/{cycle}/{day}-8"}}]
    assert acting_params({"steps": steps, "numbers": ["cycle", "day"]}) == {"day"}
    assert acting_params({"steps": steps, "numbers": []}) == {"day"}  # nor does a word: the address is checked, but only after "Go"
    link = {"verb": "click", "target": {"name": "Tiger", "role": "link"}, "after": {"url": "/sharks/{shark}"}}
    assert acting_params({"steps": [link]}) == {"shark"} and acting_params({"steps": [steps[0], link]}) == {"day"}
    typed = [steps[0], {**steps[0], "value": "{cycle}"}, steps[1]]
    assert acting_params({"steps": typed, "numbers": ["cycle", "day"]}) == {"cycle", "day"}
