"""Facts an open model notes beside its turns, answers taken from the wrong column, and a page that crashes."""
from __future__ import annotations

import pytest

from benchmarks.actions_v1 import fixture
from compass import Compass, choose
from compass.act_runner import OPEN_TURNS, ActionRunner
from tests.test_compass_actions import Actor

pytestmark = pytest.mark.filterwarnings("ignore")
OPEN = "deepseek-ai/DeepSeek-V4.1-Flash-1214"
BORN = {"Marie": ("1867", "Physics 1903"), "Irene": ("1897", "Chemistry 1935"), "Niels": ("1885", "Physics 1922"), "Aage": ("1922", "Physics 1975")}
TABLE = """<h1>Results 2019</h1><table><tr><th>Date</th><th>Name</th><th>Part.</th><th>Str.</th><th>Final</th></tr>
<tr><td>6 May</td><td>Rome</td><td>28.3%</td><td>1372</td><td>Nadal</td></tr><tr><td>13 May</td><td>Paris</td><td>61.0%</td><td>2411</td><td>Thiem</td></tr></table>"""


class Notes(Actor):
    """An ``Actor`` whose turns may also carry ``keep``."""

    def __call__(self, **kw):
        keep = self.turns[0].get("keep", []) if self.turns and kw.get("tag") not in ("act_read", "act_route") else []
        reply = super().__call__(**kw)
        if "then" in (reply["json"] or {}):
            reply["json"]["keep"] = keep
        return reply


@pytest.fixture
def site(monkeypatch):
    for name, (year, prize) in BORN.items():
        monkeypatch.setitem(fixture.EXTRA_PAGES, f"/w/{name.lower()}", (name, f"<h1>{name}</h1><p>Born: {year}</p><p>Prize: {prize}</p><a href=/people>All people</a>"))
    monkeypatch.setitem(fixture.EXTRA_PAGES, "/people", ("People", "<h1>All people</h1>" + " ".join(f"<a href=/w/{n.lower()}>{n}</a>" for n in BORN)))
    monkeypatch.setitem(fixture.EXTRA_PAGES, "/results", ("Results", TABLE))
    fx = fixture.ShopFixture()
    yield fx
    fx.close()


def _eng(tmp_path, turns, model=OPEN):
    return Compass(db_path=tmp_path / "c.sqlite", complete=(actor := Notes(turns)), model=model), actor


def _go(eng, site, say, path="/people"):
    return eng.act(f"On {site.url}{path} {say}", f"{site.url}{path}", commit_approved=True, fallback=False)


def _both(a, b, end):
    return [{"steps": [("click", ("link", a), "")], "params": {"first": a, "second": b}},
            {"steps": [("click", ("link", "All people"), "")], "keep": [f"birth year of {a} = {BORN[a][0]}", f"prize of {a} = {BORN[a][1]}", f"height of {a} = 1.60 m"]},
            {"steps": [("click", ("link", b), "")]}, end]


def test_noted_facts_are_shown_again_and_read_afresh_on_a_repeat(tmp_path, site):
    eng, actor = _eng(tmp_path, _both("Marie", "Irene", {"done": True, "table": {"names": ["name", "born"], "rows": [["Marie", "1867"], ["Irene", "1897"]]}}))
    for a, b, calls in (("Marie", "Irene", 4), ("Marie", "Irene", 0), ("Niels", "Aage", 0)):
        r = _go(eng, site, f"list the birth years of {a} and {b}")
        assert (r.answer, r.model_calls) == (f"{a}, {BORN[a][0]}\n{b}, {BORN[b][0]}", calls), r.metadata
    assert "- birth year of Marie = 1867" in actor.seen[-1] and "1.60 m" not in actor.seen[-1].split("NOTED ON THE WAY")[1]  # that is on no page
    eng.close()
    assert b"prize of" not in (tmp_path / "c.sqlite").read_bytes()  # what the answer is not made of is no part of the route


def test_an_answer_noted_on_an_earlier_page_counts_and_is_read_there_again(tmp_path, site):
    turns = _both("Marie", "Irene", {"done": True, "answer": "1867", "evidence": "birth year of Marie = 1867"})
    eng, _ = _eng(tmp_path, turns)
    for calls in (4, 0):
        r = _go(eng, site, "of Marie and Irene, take the one who was born first; what is the birth year?")
        assert (r.answer, r.model_calls) == ("1867", calls), r.metadata
    eng.close()


def test_the_name_counts_when_the_number_is_of_another_element(tmp_path, site):
    eng, actor = _eng(tmp_path, [{"steps": [("click", ("link", "Marie"), "Niels")], "expect": "Born: 1885", "answer": "1885"}])
    assert _go(eng, site, "when was Niels born?").answer == "1885" and actor.calls == 1
    eng.close()


def test_a_button_that_is_nowhere_is_not_needed(tmp_path, site):
    eng, actor = _eng(tmp_path, [{"steps": [("click", None, "Accept all cookies")]}, {"steps": [("click", ("link", "Niels"), "")], "expect": "Born: 1885", "answer": "1885"}])
    assert _go(eng, site, "when was Niels born?").answer == "1885" and "nothing on the page says that, so it is not needed" in actor.seen[1]
    eng.close()


def test_a_difference_of_noted_years_in_the_other_order(tmp_path, site):
    end = {"done": True, "worked": "30", "how": "difference", "of": ["1867", "1897"], "evidence": "Born: 1867\nBorn: 1897"}
    eng, _ = _eng(tmp_path, _both("Marie", "Irene", end))
    for a, b, want, calls in (("Marie", "Irene", "30", 4), ("Marie", "Irene", "30", 0), ("Niels", "Aage", "37", 0)):
        r = _go(eng, site, f"how many years after {a} was {b} born?")
        assert (r.answer, r.model_calls) == (want, calls), r.metadata
    eng.close()


def test_sums_in_the_other_order_or_left_out():
    assert choose.work_out("difference", ["1924", "1927"]) == "3" and choose.work_out("total", ["4", "5"]) == "9"
    assert choose.work_out("difference", ["$4.00", "$9.00"]) == ""  # the money sign is the model's to give
    with pytest.raises(ValueError):
        choose.worked("difference", ["1924", "1927"], "4")


def test_an_open_model_that_gives_up_at_once_is_asked_once_more(tmp_path, site):
    eng, actor = _eng(tmp_path, [{"impossible": "no such thing"}, {"steps": [("click", ("link", "Marie"), "")], "expect": "Born: 1867", "answer": "1867"}])
    assert _go(eng, site, "when was Marie born?").answer == "1867" and "NOT SO FAST" in actor.seen[1]
    eng.close()
    (tmp_path / "b").mkdir()
    eng, actor = _eng(tmp_path / "b", [{"impossible": "no such thing"}, {"impossible": "no such thing"}], "gpt-6.2-sol")
    assert not _go(eng, site, "when was Marie born?").ok and actor.calls == 1
    assert ActionRunner(eng).max_turns * OPEN_TURNS == ActionRunner(Compass(db_path=tmp_path / "o.sqlite", complete=actor, model=OPEN)).max_turns
    eng.close()


def _cell(answer):
    return {"done": True, "answer": answer, "evidence": "6 May Rome 28.3% 1372 Nadal"}


@pytest.mark.parametrize("first", ["28.3%", "28.3"])
def test_an_answer_under_another_column_is_questioned_once(tmp_path, site, first):
    eng, actor = _eng(tmp_path, [_cell(first), _cell("1372")])
    r = _go(eng, site, "what was the strength (Str.) of the Rome tournament?", "/results")
    assert r.answer == "1372" and f"'{first}' stands under 'part.', and the task names 'str.', where this row has '1372'" in actor.seen[1]
    eng.close()


def test_an_answer_that_is_given_again_counts(tmp_path, site):
    eng, actor = _eng(tmp_path, [_cell("28.3%"), _cell("28.3%")])
    r = _go(eng, site, "what share of the top players, beside the Str. value, came to Rome?", "/results")
    assert r.answer == "28.3%" and actor.calls == 2
    eng.close()


@pytest.mark.parametrize("say, answer", [("what was the Str. of Rome?", "1372"), ("who won in Rome?", "Nadal"), ("on what date was Rome, and not its Final?", "6 May")])
def test_an_answer_under_its_own_column_or_none_that_is_named_is_taken(tmp_path, site, say, answer):
    eng, actor = _eng(tmp_path, [_cell(answer)])
    assert _go(eng, site, say, "/results").answer == answer and actor.calls == 1
    eng.close()


def test_a_page_that_crashes_gives_no_answer_and_no_error(tmp_path, site, monkeypatch):
    from compass.actions import Tab
    eng, _ = _eng(tmp_path, [_cell("1372")])

    def crash(*_a, **_k):
        raise RuntimeError("Page.evaluate: Target crashed ")
    monkeypatch.setattr(Tab, "other_column", crash)
    r = _go(eng, site, "what was the Str. of Rome?", "/results")
    assert r.status == "unsure" and "crashed" in r.reason and r.answer is None
    eng.close()


def test_a_cookie_notice_beside_its_grey_layer_is_answered(tmp_path, site, monkeypatch):
    wall = """<h1>Match</h1><button onclick="document.getElementById('o').textContent='Score 4-2'">Show score</button><p id=o></p>
<div id=sdk><div style="position:fixed;inset:0;background:#0008"></div><div role=region aria-label="Cookie banner" style="position:fixed;bottom:0;left:0;background:#fff">We use cookies.
<button onclick="document.getElementById('sdk').remove()">Accept All</button><button onclick="document.getElementById('sdk').remove()">Essential Only</button></div></div>"""
    monkeypatch.setitem(fixture.EXTRA_PAGES, "/match", ("Match", wall))
    eng, actor = _eng(tmp_path, [{"steps": [("click", None, "Show score")], "expect": "Score 4-2", "answer": "4-2"}])
    assert _go(eng, site, "press Show score and give the score", "/match").answer == "4-2" and actor.calls == 1
    eng.close()
