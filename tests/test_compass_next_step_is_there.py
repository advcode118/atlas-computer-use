"""What a step showed may be a list for the value typed first (Rembrandt's paintings came in while "Filters" was opened). For another value the
route goes on when the page brings what its next step needs, and only then. Its answer is then read by the model: the page may be about something else."""
from __future__ import annotations

import pytest

from benchmarks.actions_v1 import fixture
from compass.actions import listed_for_another
from tests.test_compass_actions import Actor, _eng, shop  # noqa: F401

pytestmark = pytest.mark.filterwarnings("ignore")
TASK = "On {u}/art search for {who}, open the filters and tell me how many paintings there are"


@pytest.fixture
def art(monkeypatch):
    monkeypatch.setitem(fixture.EXTRA_PAGES, "/art", ("Art", """<label>Search <input id=q></label> <button onclick="show()">Filters</button><div id=out></div><p id=n></p><script>
      const works = {Rembrandt: ['Saint Jerome beside a Pollard Willow', 'Self-Portrait Leaning on a Stone Sill', 'The Three Trees in a Storm'],
        Canaletto: ['The Portico with the Lantern', 'View of a Town on a River Bank', 'Imaginary View of Padua']};
      function show() { const who = document.getElementById('q').value, its = works[who]; document.getElementById('out').innerHTML = its
        ? its.map(x => '<p>' + x + '</p>').join('') + '<button onclick="document.getElementById(\\'n\\').textContent = \\'Paintings found: ' + (who === 'Rembrandt' ? 14 : 9) + '\\'">Paintings</button>'
        : '<p>Nothing was found for that name</p>'; }</script>"""))


def _learned(tmp_path, shop, more):  # noqa: F811
    eng = _eng(tmp_path, Actor([
        {"steps": [("fill", ("textbox", "Search"), "Rembrandt")]}, {"steps": [("click", ("button", "Filters"), "")]}, {"steps": [("click", ("button", "Paintings"), "")]},
        {"done": True, "answer": "14", "evidence": "Paintings found: 14", "params": {"artist": "Rembrandt"}}, *more]))
    r = eng.act(TASK.format(u=shop.url, who="Rembrandt"), f"{shop.url}/art", fallback=False)
    assert r.ok and r.learned, r.reason
    return eng


def test_another_name_goes_on_although_its_list_is_another(tmp_path, shop, art):  # noqa: F811
    eng = _learned(tmp_path, shop, [{"read": {"answer": "9", "evidence": "Paintings found: 9"}}])
    r = eng.act(TASK.format(u=shop.url, who="Canaletto"), f"{shop.url}/art", fallback=False)
    assert r.ok and r.answer == "9" and r.model_calls == 1, (r.reason, r.metadata.get("trace"))  # the steps by themselves, and one look at the result
    eng.close()


@pytest.mark.parametrize("says", ["Favourites of our visitors", "Could not find Vermeer, here are our favourites"])
def test_favourites_instead_are_never_the_answer_without_the_model(tmp_path, shop, monkeypatch, says):  # noqa: F811
    monkeypatch.setitem(fixture.EXTRA_PAGES, "/art", ("Art", """<label>Search <input id=q></label> <button onclick="show()">Filters</button><div id=out></div><p id=n></p><script>
      function show() { const own = document.getElementById('q').value === 'Rembrandt';
        document.getElementById('out').innerHTML = (own ? ['Saint Jerome beside a Pollard Willow', 'Self-Portrait Leaning on a Stone Sill', 'The Three Trees in a Storm'] : ['SAYS', 'Mona Lisa'])
        .map(x => '<p>' + x + '</p>').join('') + '<button onclick="document.getElementById(\\'n\\').textContent = \\'Paintings found: ' + (own ? 14 : 40) + '\\'">Paintings</button>'; }</script>""".replace("SAYS", says)))
    eng = _learned(tmp_path, shop, [{"impossible": "no such artist"}] * 3)
    r = eng.act(TASK.format(u=shop.url, who="Vermeer"), f"{shop.url}/art", fallback=False)
    assert not r.ok and r.model_calls > 0, r.answer
    eng.close()


def test_what_is_still_looked_up_is_waited_for(tmp_path, shop, monkeypatch):  # noqa: F811
    monkeypatch.setitem(fixture.EXTRA_PAGES, "/art", ("Art", """<label>Search <input id=q></label> <button onclick="show()">Filters</button><div id=f></div><div id=out></div><p id=n></p><script>
      let found = 14; const works = {Rembrandt: ['Saint Jerome beside a Pollard Willow', 'Self-Portrait Leaning on a Stone Sill', 'The Three Trees in a Storm'], Canaletto: ['The Portico with the Lantern']};
      const button = () => { document.getElementById('f').innerHTML = '<button onclick="document.getElementById(\\'n\\').textContent = \\'Paintings found: ' + found + '\\'">Paintings</button>'; };
      function show() { const who = document.getElementById('q').value; button();
        setTimeout(() => { found = who === 'Rembrandt' ? 14 : 9; button(); document.getElementById('out').innerHTML = works[who].map(x => '<p>' + x + '</p>').join(''); }, who === 'Rembrandt' ? 50 : 600); }</script>"""))
    eng = _learned(tmp_path, shop, [{"read": {"answer": "9", "evidence": "Paintings found: 9"}}])
    r = eng.act(TASK.format(u=shop.url, who="Canaletto"), f"{shop.url}/art", fallback=False)
    assert r.ok and r.answer == "9" and r.model_calls == 1, (r.answer, r.metadata.get("trace"))
    eng.close()


def test_a_change_that_does_not_bring_the_next_step_is_no_success(tmp_path, shop, art):  # noqa: F811
    eng = _learned(tmp_path, shop, [{"impossible": "no such artist"}] * 3)
    r = eng.act(TASK.format(u=shop.url, who="Nobody"), f"{shop.url}/art", fallback=False)
    assert not r.ok and r.model_calls > 0, r.answer
    eng.close()


def _steps(**more):
    return [{"verb": "fill", "value": "{artist}", "target": {"name": "Search"}}, {"verb": "click", "value": "", "target": {"name": "Filters"}, "after": {"appear": ["The Three Trees"]}},
            {"verb": "click", "value": "", "target": {"name": "Paintings"}, **more}]


def test_only_where_the_list_may_be_about_the_first_value():
    assert listed_for_another(_steps(), 1)
    assert not listed_for_another(_steps(sends=True), 1)  # never on the way to something that is sent
    assert not listed_for_another([{**_steps()[0], "verb": "click"}, *_steps()[1:]], 1)  # nothing was typed
    assert not listed_for_another(_steps()[:2], 1)  # no next step to tell
    for after in ({"url": "/results"}, {"gone": ["The Three Trees"]}):
        assert not listed_for_another([_steps()[0], {**_steps()[1], "after": after}, _steps()[2]], 1)


def test_where_the_list_named_the_value_the_new_one_has_to_be_named(tmp_path, shop, monkeypatch):  # noqa: F811
    monkeypatch.setitem(fixture.EXTRA_PAGES, "/art", ("Art", """<label>Search <input id=q></label> <button onclick="show()">Filters</button><div id=out></div><p id=n></p><script>
      const works = {Rembrandt: ['Saint Jerome beside a Willow, by Rembrandt', 'Self-Portrait at a Sill, by Rembrandt', 'The Three Trees in a Storm, by Rembrandt', 'Landscape with a Canal'], Cezanne: ['The Bathers at Rest, by C\\u00e9zanne', 'Still Life'], Botticelli: ['The Kitchen Maid, by someone else', 'Still Life']};
      function show() { document.getElementById('out').innerHTML = works[document.getElementById('q').value].map(x => '<p>' + x + '</p>').join('')
        + '<button onclick="document.getElementById(\\'n\\').textContent = \\'Paintings found: ' + (document.getElementById('q').value === 'Rembrandt' ? 14 : 9) + '\\'">Paintings</button>'; }</script>"""))
    eng = _learned(tmp_path, shop, [{"impossible": "no such artist"}] * 3)
    how = []
    for who in ("Cezanne", "Botticelli"):  # the page writes Cézanne
        r = eng.act(TASK.format(u=shop.url, who=who), f"{shop.url}/art", fallback=False)
        how.append([s["check"] for s in r.metadata["trace"]["steps"]][:3])
    assert how == [["passed", "passed", "passed"], ["passed", "no_change"]]
    eng.close()
