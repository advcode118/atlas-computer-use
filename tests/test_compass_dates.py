"""A day named by how far it is ("tomorrow") or in the task's own words, and the form the page wants it in."""
from __future__ import annotations

from datetime import date

import pytest

from compass import fields
from compass.actions import fill_in, templatize
from tests.test_compass_actions import Actor, _eng
from tests.test_compass_several import _go, page, shop  # noqa: F401

pytestmark = pytest.mark.filterwarnings("ignore")


@pytest.fixture
def on(monkeypatch):
    def set_day(iso):
        monkeypatch.setattr(fields, "today", lambda: date.fromisoformat(iso))
    set_day("2026-12-22")  # a Tuesday
    return set_day


@pytest.mark.parametrize("said, day", [
    ("tomorrow", "2026-12-23"), ("the day after tomorrow", "2026-12-24"), ("in 3 days", "2026-12-25"), ("two weeks from now", "2027-01-05"), ("3 days ago", "2026-12-19"),
    ("Friday", "2026-12-25"), ("Tuesday", "2026-12-29"), ("14 March", "2027-03-14"), ("Dec 22", "2026-12-22"), ("29 February", "2028-02-29"), ("14 March 2027", "2027-03-14"),
    ("next Friday", None), ("3 days", None), ("03/04/2027", None), ("a kettle", None)])
def test_which_day_is_meant(on, said, day):
    assert (d and d.isoformat() if (d := fields.when(said)) else None) == day


def test_a_date_box_takes_the_words(on):
    assert fields.as_field("date", "tomorrow") == "2026-12-23"
    assert fields.as_field("datetime-local", "tomorrow at 2:30 pm") == "2026-12-23T14:30"


def test_the_dates_a_task_names(on):
    task = "On https://x.example/2026-01-01 find trains on Friday, back in 3 days or 14 March 2027, and read today's news about Black Friday"
    assert fields.dates_in(task) == ["Friday", "in 3 days", "14 March 2027"]
    assert fields.moves("a room for next Friday") and not fields.moves("a room for 14 March 2027")


@pytest.mark.parametrize("shown, url", [("23/12/2026", False), ("Wednesday, December 23, 2026", False), ("2026-12-23", False), ("/s?d=2026-12-23", True), ("/s/20261223/x", True)])
def test_the_form_the_page_has_it_in(on, shown, url):
    kept = templatize(shown, {"day": "tomorrow"}, url=url)
    assert "2026" not in kept and fill_in(kept, {"day": "tomorrow"}) == shown
    on("2027-01-04")
    again = fill_in(kept, {"day": "tomorrow"})
    assert "2027" in again and "2026" not in again


def test_the_fifth_of_may_does_not_say_which_comes_first(on):
    assert templatize("05/05/2027", {"day": "5 May 2027"}) == "05/05/2027"


TRAINS = """<h1>Trains</h1><label>Travel date (dd/mm/yyyy) <input id=d placeholder="dd/mm/yyyy"></label><button onclick="o.innerText = 'Trains for ' + d.value + ': ' + (d.value.slice(0, 2) * 2)">Find</button><p id=o></p>"""


def learn(day):
    return [{"steps": [("fill", ("textbox", "Travel date (dd/mm/yyyy)"), day), ("click", ("button", "Find"), "")], "last": True, "params": {}, "answer": "46", "evidence": f"Trains for {day}: 46"},
            {"done": True, "answer": "46", "evidence": f"Trains for {day}: 46", "params": {}}]


def test_tomorrow_is_another_day_tomorrow(tmp_path, shop, page, on):  # noqa: F811
    page("/trains", TRAINS)
    actor = Actor(learn("23/12/2026"))
    eng = _eng(tmp_path, actor)
    say = "find the trains for {} and tell me how many there are"
    assert _go(eng, shop, "/trains", say.format("tomorrow")).answer == "46"
    assert "TODAY: Tuesday 22 December 2026 (2026-12-22)" in actor.seen[0]
    r = _go(eng, shop, "/trains", say.format("tomorrow"))
    assert (r.answer, r.model_calls) == ("46", 0)
    on("2027-01-04")
    for said, n in (("tomorrow", "10"), ("14 March 2027", "28"), ("in 3 days", "14")):
        r = _go(eng, shop, "/trains", say.format(said))
        assert (r.answer, r.model_calls) == (n, 0), (said, r.answer, r.reason)
    eng.close()


def test_a_day_that_is_not_certain_is_good_for_once(tmp_path, shop, page, on):  # noqa: F811
    page("/trains", TRAINS)
    eng = _eng(tmp_path, Actor([*learn("23/12/2026"), *learn("23/12/2026")]))
    for _ in range(2):
        r = _go(eng, shop, "/trains", "find the trains for next Wednesday and tell me how many there are")
        assert r.answer == "46" and r.model_calls > 0 and not r.learned
    eng.close()


def test_a_second_date_of_a_repaired_route_never_takes_the_name_of_the_first(tmp_path, shop, page):  # noqa: F811
    from tests.test_compass_route_match import Router

    page("/events", """<label>Date <input id=inp></label><button onclick="location='/events?d=' + encodeURIComponent(inp.value)">Find</button><p id=o></p><script>
        const v = new URLSearchParams(location.search).get('d'), m = {'2015-01-01': 'Event: Alpha', '2014-01-01': 'Earliest: Beta', '2014-09-01': 'Earliest: Gamma'};
        if (v) o.innerText = m[v] || ''</script>""")
    turns = [{"steps": [("fill", ("textbox", "Date"), "2015-01-01"), ("click", ("button", "Find"), "")], "last": True},
             {"read": {"answer": "Alpha", "evidence": "Event: Alpha"}}, {"read": {"answer": "Beta", "evidence": "Earliest: Beta"}}, {"impossible": "stop"}]
    eng = _eng(tmp_path, Router(turns, {"values": ["2014-01-01"]}, {"route": "-1"}))
    assert _go(eng, shop, "/events", "find the event on 2015-01-01").answer == "Alpha"
    r2 = _go(eng, shop, "/events", "check 2014-01-01 event, listed since 2014-05-01")
    assert r2.answer == "Beta" and r2.source == "action_repair", r2.metadata
    r3 = _go(eng, shop, "/events", "check 2014-01-01 event, listed since 2014-09-01")
    assert r3.answer in ("Beta", None), r3.metadata
    repaired = next(s for s in eng.store.all_action_skills() if "listed since" in s["summary"])
    assert "check {date} event, listed since 2014-05-01" in repaired["summary"], repaired
    eng.close()
