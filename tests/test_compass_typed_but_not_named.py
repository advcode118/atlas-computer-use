"""What was typed as the task says it is a value of the task, also when the model named only the others:
a route that keeps it searches for the first painting whatever is asked."""
from __future__ import annotations

import pytest

from benchmarks.actions_v1 import fixture
from tests.test_compass_actions import Actor, _eng, shop  # noqa: F401

pytestmark = pytest.mark.filterwarnings("ignore")
TASK = 'On {u}/gallery, how wide is the painting "{title}" by {who}, in cm?'


@pytest.fixture
def gallery(monkeypatch):
    monkeypatch.setitem(fixture.EXTRA_PAGES, "/gallery", ("Gallery", """<form action=/gallery><label>Author <input name=author></label> <label>Title <input name=title></label>
      <button>Search</button></form><div id=out></div><script>
      const all = [['Caravaggio', 'Judith Beheading Holofernes', 195], ['Caillebotte', 'Boulevard in the rain', 276], ['Roslin', 'The Lady with the Veil. The Wife of the Painter', 54],
        ['Roslin', 'Breakfast under the Birch. From a Home', 43]];
      const q = new URLSearchParams(location.search), who = (q.get('author') || '').toLowerCase(), what = (q.get('title') || '').toLowerCase();
      if (who || what) document.getElementById('out').innerHTML = all.filter(x => (!who || x[0].toLowerCase() === who) && x[1].toLowerCase().split('.')[0].includes(what))
        .map(x => '<h1>' + x[1] + '</h1><p>Width: ' + x[2] + ' cm</p>').join('') || '<p>No pictures found</p>';</script>"""))


def _after(eng, shop, title, who):  # noqa: F811
    return eng.act(TASK.format(u=shop.url, title=title, who=who), f"{shop.url}/gallery", fallback=False)


def test_the_author_the_model_did_not_name_is_typed_anew(tmp_path, shop, gallery):  # noqa: F811
    eng = _eng(tmp_path, Actor([
        {"steps": [("fill", ("textbox", "Author"), "CARAVAGGIO"), ("fill", ("textbox", "Title"), "Judith Beheading Holofernes"), ("click", ("button", "Search"), "")]},
        {"done": True, "answer": "195", "evidence": "Width: 195 cm", "params": {"title": "Judith Beheading Holofernes"}}]))
    assert _after(eng, shop, "Judith Beheading Holofernes", "Caravaggio").learned
    r = _after(eng, shop, "Boulevard in the rain", "Caillebotte")
    assert r.ok and r.answer == "276" and r.model_calls == 0, (r.reason, r.metadata.get("trace"))
    eng.close()


def test_a_word_of_the_address_is_not_what_was_typed(tmp_path, shop, monkeypatch):  # noqa: F811
    """ "CAR" was typed, and "/cars" has those letters too: a repeat typed "car", which that page reads as something else."""
    monkeypatch.setitem(fixture.EXTRA_PAGES, "/cars", ("Cars", "<h1>Cars</h1><form action=/cars><label>Kind <input name=q></label><button>Search</button></form><p id=o></p><script>"
                        "const q=new URLSearchParams(location.search).get('q');if(q)o.textContent='Price: '+(q==='CAR'?100:200)</script>"))
    eng = _eng(tmp_path, Actor([{"steps": [("fill", ("textbox", "Kind"), "CAR"), ("click", ("button", "Search"), "")]},
                                {"done": True, "answer": "100", "evidence": "Price: 100", "params": {"maker": "Ford"}}]))
    for _ in range(2):
        r = eng.act(f"On {shop.url}/cars find the price of the CAR by Ford", f"{shop.url}/cars", fallback=False)
        assert r.ok and r.answer == "100", (r.answer, r.reason)
    eng.close()


def test_a_word_of_the_question_is_no_value(tmp_path, shop, gallery, monkeypatch):  # noqa: F811
    """"wide" was typed into a box as well. Asked how tall the next one is, a route with a gap there gave its width."""
    eng = _eng(tmp_path, Actor([
        {"steps": [("fill", ("textbox", "Title"), "wide"), ("fill", ("textbox", "Title"), "Judith Beheading Holofernes"), ("fill", ("textbox", "Author"), "Caravaggio"), ("click", ("button", "Search"), "")]},
        {"done": True, "answer": "195", "evidence": "Width: 195 cm", "params": {"title": "Judith Beheading Holofernes", "author": "Caravaggio"}}, {"impossible": "x"}]))
    assert _after(eng, shop, "Judith Beheading Holofernes", "Caravaggio").ok
    r = eng.act(TASK.format(u=shop.url, title="Boulevard in the rain", who="Caillebotte").replace("wide", "tall"), f"{shop.url}/gallery", fallback=False)
    assert r.answer is None, r.metadata.get("trace")
    eng.close()
