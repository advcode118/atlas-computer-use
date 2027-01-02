"""What was noted on a page stays noted when its search box is used to look up the next thing, and a gap of two noted years is no piece of one of them."""
from __future__ import annotations

import pytest

from benchmarks.actions_v1 import fixture
from tests.test_compass_keep_facts import _eng, _go, site  # noqa: F401

pytestmark = pytest.mark.filterwarnings("ignore")
LENGTH = {"A028": 47, "B198": 21}
SEARCH = "<form id=f onsubmit=\"location='/camp/'+q.value;return false\"><label>Search<input id=q oninput=\"{live}\"></label><button>Go</button></form>"
LEADS = "const o=document.createElement('p');o.textContent='Suggestion: '+q.value;f.after(o)"  # the suggestions change the page, not what it says of the site
LIVE = "n.textContent='Length: '+(q.value==='B198'?21:47)"  # this box changes the page itself
GAP = {"done": True, "worked": "26", "how": "difference", "of": ["47", "21"], "evidence": ""}


def _camps(monkeypatch, live):
    for name, n in LENGTH.items():
        monkeypatch.setitem(fixture.EXTRA_PAGES, f"/camp/{name}", (name, f"<h1>Site {name}</h1>{SEARCH.format(live=live)}<p id=n>Length: {n}</p>"))


@pytest.mark.parametrize("live, kept", [(LEADS, True), (LIVE, False)], ids=["it only leads on", "it changes the page"])
@pytest.mark.parametrize("apart", [False, True], ids=["in one turn", "in two turns"])
def test_a_search_for_the_next_one_keeps_what_was_noted(tmp_path, site, monkeypatch, live, kept, apart):  # noqa: F811
    _camps(monkeypatch, live)
    fill, go = ("fill", ("textbox", "Search"), "B198"), ("click", ("button", "Go"), "")
    search = [{"steps": [fill], "keep": ["length = 47"]}, {"steps": [go]}] if apart else [{"steps": [fill, go], "keep": ["length = 47"]}]
    eng, actor = _eng(tmp_path, [*search, GAP, {"impossible": "x"}, {"impossible": "x"}])
    r = _go(eng, site, "how much longer is site A028 than site B198?", "/camp/A028")
    assert (r.answer == "26", "- length = 47" in actor.seen[len(search)]) == (kept, kept), (r.answer, r.reason)
    eng.close()


def test_a_value_changed_in_place_after_the_typing_is_not_kept(tmp_path, site, monkeypatch):  # noqa: F811
    monkeypatch.setitem(fixture.EXTRA_PAGES, "/cart5", ("Cart", "<h1>Cart</h1><label>Count<input id=c></label><button onclick=\"t.textContent='Total: '+5*c.value\">Update</button><p id=t>Total: 5</p><a href=/ship>Shipping</a>"))
    monkeypatch.setitem(fixture.EXTRA_PAGES, "/ship", ("Shipping", "<h1>Shipping</h1><p>Shipping: 3</p>"))
    eng, actor = _eng(tmp_path, [{"steps": [("fill", ("textbox", "Count"), "2"), ("click", ("button", "Update"), "")], "keep": ["total = 5"]}, {"steps": [("click", ("link", "Shipping"), "")]},
                                 {"done": True, "worked": "8", "how": "total", "of": ["5", "3"], "evidence": ""}, {"impossible": "x"}, {"impossible": "x"}])
    r = _go(eng, site, "what do total and shipping come to for 2?", "/cart5")
    assert not r.ok and "- total = 5" not in actor.seen[2], r.answer
    eng.close()


@pytest.mark.parametrize("answer, line, ok", [("1", "Born: 13 July 1934", True), ("2", "Born: 23 July 1934", False), ("1", "Prize: 1986", False)],
                         ids=["the gap of the two", "no gap of any two", "a line with neither"])
def test_the_gap_of_two_noted_years_is_no_part_of_a_number(tmp_path, site, monkeypatch, answer, line, ok):  # noqa: F811
    monkeypatch.setitem(fixture.EXTRA_PAGES, "/sen", ("Sen", "<h1>Sen</h1><p>Born: 3 November 1933</p><a href=/soyinka>Soyinka</a>"))
    monkeypatch.setitem(fixture.EXTRA_PAGES, "/soyinka", ("Soyinka", f"<h1>Soyinka</h1><p>{line}</p><p>Year of birth: 1934</p>"))
    eng, actor = _eng(tmp_path, [{"steps": [("click", ("link", "Soyinka"), "")], "keep": ["birth year of Sen = 1933"]},
                                 {"done": True, "answer": answer, "evidence": line, "keep": ["birth year of Soyinka = 1934"]}, {"impossible": "x"}, {"impossible": "x"}])
    r = _go(eng, site, "how many years lie between the births of Sen and Soyinka?", "/sen")
    assert r.ok == ok and not r.learned and actor.checked == ok, (r.answer, r.reason)  # the second look had its say
    eng.close()
