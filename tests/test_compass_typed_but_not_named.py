"""What was typed as the task says it is a value of the task, also when the model named only the others, or typed only the main part of a title:
a route that keeps it searches for the first painting whatever is asked."""
from __future__ import annotations

import pytest

from benchmarks.actions_v1 import fixture
from compass.actions import fill_in, part_of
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


def test_the_main_part_of_a_title_is_that_part_of_the_next_one(tmp_path, shop, gallery):  # noqa: F811
    eng = _eng(tmp_path, Actor([
        {"steps": [("fill", ("textbox", "Title"), "The Lady with the Veil"), ("click", ("button", "Search"), "")]},
        {"done": True, "answer": "54", "evidence": "Width: 54 cm", "params": {"title": "The Lady with the Veil. The Wife of the Painter"}}]))
    assert _after(eng, shop, "The Lady with the Veil. The Wife of the Painter", "Roslin").learned
    r = _after(eng, shop, "Breakfast under the Birch. From a Home", "Roslin")
    assert r.ok and r.answer == "43" and r.model_calls == 0, (r.reason, r.metadata.get("trace"))
    eng.close()


def test_which_part_of_a_title():
    assert part_of("Dune", {"book": "Dune: Messiah"}) == "{book:first}"
    assert part_of("The Two Towers", {"book": "The Two Towers: Part Two"}) == "{book:title}"
    assert part_of("The Two", {"book": "The Two Towers: Part Two"}) == ""
    for title, main in (("Paris Street, Rainy Day", "Paris Street"), ("Mr. Bean's Holiday", "Mr. Bean's Holiday"), ("Plain Words", "Plain Words"), ("A Home (26 watercolours)", "A Home")):
        assert fill_in("{t:title}", {"t": title}) == main
