"""Having read a list to its end, a run goes back to the page with the entry it chose: that is no going in circles. To and fro between two pages is."""
from __future__ import annotations

import pytest

from benchmarks.actions_v1 import fixture
from tests.test_compass_keep_facts import _eng, _go, site  # noqa: F401

pytestmark = pytest.mark.filterwarnings("ignore")


@pytest.fixture
def pieces(monkeypatch):
    monkeypatch.setitem(fixture.EXTRA_PAGES, "/list", ("Pieces", "<h1>Pieces</h1><p>Rag, 1902, revised 2016</p><a href=/rag>Rag</a> <a href=/list2>Next 10</a>"))
    monkeypatch.setitem(fixture.EXTRA_PAGES, "/list2", ("Pieces", "<h1>Pieces</h1><p>Cane, 1908, revised 2015</p>"))
    monkeypatch.setitem(fixture.EXTRA_PAGES, "/rag", ("Rag", "<h1>Rag</h1><p>Maintainer: Chris</p>"))


DOWN, NEXT, TO = {"steps": [("scroll", None, "down")]}, {"steps": [("click", ("link", "Next 10"), "")]}, lambda at: {"steps": [("goto", None, at)]}


def test_the_way_back_to_the_entry_it_chose_is_no_circle(tmp_path, site, pieces):  # noqa: F811
    eng, _ = _eng(tmp_path, [NEXT, DOWN, DOWN, TO(f"{site.url}/list"), {"steps": [("click", ("link", "Rag"), "")]}, {"done": True, "answer": "Chris", "evidence": "Maintainer: Chris"}])
    r = _go(eng, site, "who maintains the 1902 piece that was revised last?", "/list")
    assert r.answer == "Chris", r.reason
    eng.close()


def test_to_and_fro_between_two_pages_ends(tmp_path, site, pieces):  # noqa: F811
    eng, actor = _eng(tmp_path, [NEXT, *[TO(f"{site.url}/list"), TO(f"{site.url}/list2")] * 6])
    r = _go(eng, site, "who maintains the 1902 piece that was revised last?", "/list")
    assert not r.ok and "stuck" in r.reason and len(actor.seen) <= 7, (r.reason, len(actor.seen))
    eng.close()
