"""The second look is told when "the latest" was picked from a list whose next part nobody opened: the page with the answer says nothing of that."""
from __future__ import annotations

import pytest

from benchmarks.actions_v1 import fixture
from tests.test_compass_keep_facts import _eng, _go, site  # noqa: F401

pytestmark = pytest.mark.filterwarnings("ignore")
TOLD = 'the control "Next 10" was not opened'
CLICK = lambda name: {"steps": [("click", ("link", name), "")]}  # noqa: E731


@pytest.fixture
def pieces(monkeypatch):
    for n, year in (("Rag", 2014), ("Cane", 2015)):
        monkeypatch.setitem(fixture.EXTRA_PAGES, f"/p/{n.lower()}", (n, f"<h1>{n}</h1><p>Revised: {year}</p><p>Typeset with: 2.{year}</p>"))
    monkeypatch.setitem(fixture.EXTRA_PAGES, "/list", ("Pieces", "<h1>Pieces</h1><p>Rag, revised 2014</p><a href=/p/rag>Rag</a> <a href=/list2>Next 10</a>"))
    monkeypatch.setitem(fixture.EXTRA_PAGES, "/list2", ("Pieces", "<h1>Pieces</h1><p>Cane, revised 2015</p><a href=/p/cane>Cane</a> <a href=/p/rag>Rag</a> <a href=/list>Previous 10</a>"))


@pytest.mark.parametrize("say, way, answer, told", [
    ("which version typeset the latest revised piece?", ["Rag"], "2.2014", True),
    ("which version typeset the latest revised piece?", ["Next 10", "Cane"], "2.2015", False),
    ("which version typeset the piece Rag?", ["Rag"], "2.2014", False),
], ids=["half of the list", "all of it", "nothing to pick"])
def test_the_second_look_is_told_of_a_list_that_went_on(tmp_path, site, pieces, say, way, answer, told):  # noqa: F811
    eng, actor = _eng(tmp_path, [*map(CLICK, way), {"done": True, "answer": answer, "evidence": f"Typeset with: {answer}"}])
    r = _go(eng, site, say, "/list")
    assert r.answer == answer and (TOLD in actor.claim) == told, (r.reason, actor.claim[:900])
    eng.close()


def test_a_list_it_only_passed_by_is_not_named(tmp_path, site, pieces, monkeypatch):  # noqa: F811
    monkeypatch.setitem(fixture.EXTRA_PAGES, "/start", ("Start", "<h1>Start</h1><a href=/all>In order of revision</a> <a href=/list>Next 10</a>"))
    monkeypatch.setitem(fixture.EXTRA_PAGES, "/all", ("All", "<h1>All</h1><p>Cane, revised 2015</p><p>Rag, revised 2014</p><a href=/p/cane>Cane</a>"))
    eng, actor = _eng(tmp_path, [CLICK("In order of revision"), CLICK("Cane"), {"done": True, "answer": "2.2015", "evidence": "Typeset with: 2.2015"}])
    r = _go(eng, site, "which version typeset the latest revised piece?", "/start")
    assert r.answer == "2.2015" and TOLD not in actor.claim, r.reason
    eng.close()
