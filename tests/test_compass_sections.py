"""Tables that look alike under different headings: the row must be in the part of the page the task names. And tabs, radio
buttons and lists that already stand as a saved step would set them."""
from __future__ import annotations

import pytest

from compass.actions import in_section, section_of, template_regex
from tests.test_compass_actions import Actor, _eng
from tests.test_compass_several import _go, page, shop  # noqa: F401

pytestmark = pytest.mark.filterwarnings("ignore")

DAYS = {"Scotland": {"2027": [("26 March", "Friday", "Good Friday"), ("2 August", "Monday", "Summer holiday"), ("30 November", "Tuesday", "St Andrew's Day")],
                     "2028": [("14 April", "Friday", "Good Friday"), ("7 August", "Monday", "Summer holiday")],
                     "2025": [("4 August", "Monday", "Summer holiday"), ("1 December", "Monday", "St Andrew's Day")]},
        "England": {"2027": [("26 March", "Friday", "Good Friday"), ("30 August", "Monday", "Summer holiday")],
                    "2028": [("14 April", "Friday", "Good Friday"), ("28 August", "Monday", "Summer holiday")]}}


def _tabs(head):
    tables = lambda land: "".join(head.format(f"Holidays in {land}", y) + "".join(  # noqa: E731
        f"<tr><td>{d}<td>{w}<td>{n}" for d, w, n in rows) + "</table>" for y, rows in DAYS[land].items())
    return "".join(f"<button role=tab aria-selected={str(x == 'England').lower()} onclick=\"document.querySelectorAll('[role=tab]').forEach(t => t.setAttribute('aria-selected', t === this));"
                   f"document.querySelectorAll('section').forEach(s => s.hidden = s.id !== '{x}')\">{x}</button>" for x in ("England", "Scotland")) + "".join(
        f"<section id={x}{' hidden' if x != 'England' else ''}><p>Next in {x}</p>{tables(x)}</section>" for x in ("England", "Scotland"))


HEADS = {"caption": "<table><caption><span>{0}</span><br>{1}</caption>", "h3": "<h3>{0} {1}</h3><table>", "row": "<table><tr><th colspan=3>{1}</th></tr>"}


@pytest.mark.parametrize("head", HEADS)
@pytest.mark.parametrize("named", [True, False], ids=["year named", "year not named"])
def test_the_row_is_the_one_under_the_year_asked_for(tmp_path, shop, page, head, named):  # noqa: F811
    page("/days", _tabs(HEADS[head]))
    params = {"holiday": "Summer holiday", "land": "Scotland", **({"year": "2027"} if named else {})}
    actor = Actor([{"steps": [("click", ("tab", "Scotland"), "")]},
                   {"done": True, "answer": "2 August", "evidence": "2 August Monday Summer holiday", "params": params}])
    eng = _eng(tmp_path, actor)
    say = "tell me the date of the {} in {}"
    assert _go(eng, shop, "/days", say.format("Summer holiday 2027", "Scotland")).answer == "2 August"
    calls = actor.calls
    for what, land, want in (("St Andrew's Day 2027", "Scotland", "30 November"), ("Good Friday 2027", "Scotland", "26 March"), ("Summer holiday 2027", "England", "30 August"),
                             *((("Summer holiday 2028", "Scotland", "7 August"), ("Good Friday 2028", "England", "14 April")) if named else ())):
        r = _go(eng, shop, "/days", say.format(what, land))
        assert (r.answer, r.model_calls) == (want, 0), (what, land, r.reason, r.metadata)
    assert actor.calls == calls
    assert _go(eng, shop, "/days", say.format("St Andrew's Day 2028", "Scotland")).answer is None  # there under 2025 and 2027 only
    eng.close()


def test_a_section_is_only_kept_when_the_task_names_it():
    text = "Mains\nPie\n$9\nPuddings\nPie\n$5\nDrinks 2027\nTea\n$2"
    heads = [("H2", "Mains"), ("H2", "Puddings"), ("H2", "Drinks 2027")]
    assert section_of("$5", text, heads, "how much is the pie", {"dish": "pie"}, set()) is None
    assert section_of("$5", text, heads, "how much is the pie in Puddings", {"dish": "pie", "part": "Puddings"}, set()) == ["H2", "{part}"]
    assert section_of("$5", text, heads, "how much is the pie in Puddings", {"dish": "pie", "part": "Puddings"}, {"part"}) is None  # a step went by it
    assert in_section(["H2", "{part}"], text, heads, {"part": "Mains"}) == "Pie\n$9" and in_section(["H2", "{part}"], text, heads, {"part": "Soups"}) is None


def test_a_number_that_a_step_typed_is_no_section():
    text, heads = "Total\n$9\nCalculation for 6 years\n$5\nPlans\n$1", [("H2", "Total"), ("H2", "Calculation for 6 years"), ("H2", "Plans")]
    assert section_of("$5", text, heads, "what do I have after 6 years", {"years": "6"}, {"years"}) is None  # it is 9 the next time
    assert section_of("$5", text, heads, "what do I have after 6 years", {}, set()) is None  # and no part of the page is for another number
    more = [*heads, ("H2", "Calculation for 7 years")]
    assert section_of("$5", text + "\nCalculation for 7 years\n$8", more, "what do I have after 6 years", {}, set()) == ["H2", "Calculation for 6 years"]


def test_two_values_side_by_side():
    rx = template_regex("the date of {holiday} {year} in {land}", ["year"])
    assert rx.match("the date of new year's day 2028 in wales").groupdict() == {"holiday": "new year's day", "year": "2028", "land": "wales"}
    assert template_regex("the score of game {n}", ["n"]).match("the score of game seven")  # by itself a number may be a word


ROOMS = """<h1>Rooms</h1><div role=radiogroup><label><input type=radio name=r value=30 checked>Single</label><label><input type=radio name=r value=50>Double</label></div>
<p id=o>Price: $30</p><script>document.querySelectorAll('input').forEach(x => x.onchange = () => { o.innerText = 'Price: $' + x.value; });</script>"""


def test_the_choice_the_page_starts_with(tmp_path, shop, page):  # noqa: F811
    page("/rooms", ROOMS)
    actor = Actor([{"steps": [("click", ("radio", "Double"), "")]}, {"done": True, "answer": "$50", "evidence": "Price: $50", "params": {"room": "Double"}}])
    eng = _eng(tmp_path, actor)
    say = "tell me the price of a {} room"
    assert _go(eng, shop, "/rooms", say.format("Double")).answer == "$50"
    r = _go(eng, shop, "/rooms", say.format("Single"))
    assert (r.answer, r.model_calls) == ("$30", 0), (r.reason, r.metadata)
    eng.close()
