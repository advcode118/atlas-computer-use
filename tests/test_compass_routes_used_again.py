"""Saved routes that were refused or not saved for no good reason: an example of the form taken for a date of the task, and the letter of an index as the last click.
And what they must not do then: open the entry of a list that stood in the winner's place for another question."""
from __future__ import annotations

import pytest

from benchmarks.actions_v1 import fixture
from compass import Compass
from compass.act_runner import without_examples
from tests.test_compass_keep_facts import OPEN, Notes

pytestmark = pytest.mark.filterwarnings("ignore")
STATIONS = {"K": [("Keith", "82081"), ("Kendal", "11007")], "M": [("Maghull", "37113"), ("Morpeth", "12132")], "W": [("Ware", "51111"), ("Ware", "62222")], "A": [("Alnwick", "12116")]}
DIED = {"Steiner": "1 April 1863", "Euler": "18 September 1783"}


class Router(Notes):
    values: tuple[str, ...] = ()
    routed = 0

    def __call__(self, **kw):
        if kw.get("tag") == "act_route":
            self.routed += 1
            return {"json": {"use": {"route": "1", "same": True, "values": list(self.values)}}, "text": "", "usd": 0.001, "attempts": 1}
        reply = super().__call__(**kw)
        return {**reply, "json": {**reply["json"], "proven": True}} if kw.get("tag") == "act_read" else reply


@pytest.fixture
def start(tmp_path, monkeypatch):
    add = lambda path, body: monkeypatch.setitem(fixture.EXTRA_PAGES, path, (path, body))  # noqa: E731
    add("/codes", "<h1>Station codes</h1><p>" + " ".join(f"<a href=/codes/{x.lower()}>{x}</a>" for x in "ABCDEKMW") + "</p>")
    for x in "ABCDEKMW":
        add(f"/codes/{x.lower()}", f"<h1>Codes: {x}</h1><table><tr><th>Station</th><th>Code</th></tr>" + "".join(f"<tr><td>{n}</td><td>{c}</td></tr>" for n, c in STATIONS.get(x, [])) + "</table>")
    add("/people", "<h1>People</h1>" + "".join(f"<p><a href=/people/{n.lower()}>{n}</a></p>" for n in DIED))
    for n, day in DIED.items():
        add(f"/people/{n.lower()}", f"<h1>{n}</h1><p>Died: {day}</p><p>Born: 2 May 1700</p>")
    rows = {"Graphics": [("PNG", "2004"), ("SVG", "2003")], "DOM": [("Events", "2003"), ("Core", "2001")]}
    pick = "".join(f"<p hidden class={t}><a href=/std/{n.lower()}>{n}</a> <span>{y} - <a href=/std/{n.lower()}>history</a></span></p>" for t, x in rows.items() for n, y in x)
    add("/std", "<h1>Standards</h1><label for=t>Tag</label> <select id=t onchange=\"document.querySelectorAll('p').forEach(p => p.hidden = p.className !== this.value)\"><option>-</option>"
        + "".join(f"<option>{t}</option>" for t in rows) + "</select>" + pick)
    for n, who in (("PNG", "Ann"), ("SVG", "Bob"), ("Events", "Cleo"), ("Core", "Dan")):
        add(f"/std/{n.lower()}", f"<h1>History</h1><p>Editor: {who}</p>")
    fx = fixture.ShopFixture()
    actor = Router([])
    eng = Compass(db_path=tmp_path / "c.sqlite", complete=actor, model=OPEN)
    yield actor, lambda task, path: eng.act(task, f"{fx.url}{path}", fallback=False)
    eng.close()
    fx.close()


def _codes(start):
    actor, go = start
    actor.turns += [{"steps": [("click", ("link", "K"), "")], "params": {"station": "Kendal"}}, {"done": True, "answer": "11007", "evidence": "Kendal 11007"}]
    r = go("give the code of the station Kendal", "/codes")
    assert r.answer == "11007" and r.learned, (r.reason, r.metadata)
    return actor, lambda name: go(f"give the code of the station {name}", "/codes")


def test_the_letter_of_an_index_follows_the_name(start):
    _, go = _codes(start)
    r = go("Morpeth")
    assert (r.answer, r.model_calls) == ("12132", 0), (r.reason, r.metadata)


@pytest.mark.parametrize("name", ["Alnmouth", "Ware", "Zennor"])  # not on its letter's page, there twice, no such letter
def test_a_name_that_its_letter_does_not_settle_is_not_answered_from_the_route(start, name):
    actor, go = _codes(start)
    actor.turns += [{"impossible": "not here"}] * 5
    r = go(name)
    assert r.answer is None and r.model_calls, (r.answer, r.metadata)


def test_an_example_of_the_form_is_no_condition(start):
    actor, go = start
    actor.turns += [{"steps": [("click", ("link", "Steiner"), "")], "params": {"person": "Steiner"}}, {"done": True, "answer": "1 April 1863", "evidence": "Died: 1 April 1863"}]
    assert go("when did Steiner die? Give the date as day, month and year (for example, 15 April 1707).", "/people").learned
    actor.values = ("Euler",)
    actor.turns += [{"read": {"answer": "18 September 1783", "evidence": "Died: 18 September 1783"}}]
    r = go("death date of Euler (Day Month Year)", "/people")
    assert r.answer == "18 September 1783" and r.source != "action_cold", (r.reason, r.metadata)


def test_a_date_that_the_task_asks_about_stays_a_condition(start):
    actor, go = start
    actor.turns += [{"steps": [("click", ("link", "Steiner"), "")], "params": {"person": "Steiner"}}, {"done": True, "answer": "1 April 1863", "evidence": "Died: 1 April 1863"}]
    assert go("as of 3 May 2024, when did Steiner die?", "/people").learned
    actor.values = ("Euler",)
    actor.turns += [{"impossible": "x"}] * 5
    r = go("as of 9 June 2025, when did Euler die?", "/people")
    assert r.answer is None, r.metadata


@pytest.mark.parametrize("task, left", [("the date (for example, 15 April 1707).", "the date  ."), ("the day (e.g. 3 May 2024)", "the day  "), ("its id (format like urls.W001)", "its id  "),
                                        ("as of 3 May 2024 (UTC)", "as of 3 May 2024 (UTC)"), ("reforms (formerly 1998)", "reforms (formerly 1998)"), ("for example 3 May", "for example 3 May")])
def test_what_is_an_example(task, left):
    assert without_examples(task) == left


def test_the_winner_of_another_list_is_looked_for_anew(start):
    """Each entry has a link "history", and the task says that word: it did not count as one picked from a list."""
    actor, go = start
    ask = "choose the tag {}, open the history of the oldest standard and give its editor"
    hist = lambda y: {"steps": [("click", ("link", "history", f"{y} - history"), "")]}  # noqa: E731
    actor.turns += [{"steps": [("choose", ("combobox", "Tag"), "Graphics")], "params": {"tag": "Graphics"}}, hist("2003"), {"done": True, "answer": "Bob", "evidence": "Editor: Bob"}]
    r = go(ask.format("Graphics"), "/std")
    assert r.answer == "Bob" and r.learned, (r.reason, r.metadata)
    assert go(ask.format("Graphics"), "/std").model_calls == 0
    actor.turns += [hist("2001"), {"done": True, "answer": "Dan", "evidence": "Editor: Dan"}]
    r = go(ask.format("DOM"), "/std")
    assert r.answer == "Dan", (r.answer, r.source, r.metadata)
