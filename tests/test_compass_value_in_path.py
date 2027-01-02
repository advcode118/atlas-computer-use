"""A saved link that the task did not choose must still open the page of the value asked for."""
from __future__ import annotations

import pytest

from benchmarks.actions_v1 import fixture
from compass.actions import check_after
from tests.test_compass_keep_facts import _eng, _go, site  # noqa: F401

pytestmark = pytest.mark.filterwarnings("ignore")


def test_a_link_to_one_problem_does_not_answer_for_another(tmp_path, site, monkeypatch):  # noqa: F811
    for n, (title, level) in {96: ("Su Doku", 2), 97: ("Large Prime", 3), 215: ("Crack-free Walls", 5)}.items():
        monkeypatch.setitem(fixture.EXTRA_PAGES, f"/problem={n}", (title, f"<h1>{title}</h1><p>Difficulty: Level {level}</p>"))
    monkeypatch.setitem(fixture.EXTRA_PAGES, "/archives", ("Archives", "<h1>Archives</h1><table>" + "".join(
        f"<tr><td>{n}</td><td><a href='/problem={n}'>{t}</a></td></tr>" for n, t in ((96, "Su Doku"), (97, "Large Prime"))) + "</table>"))
    eng, _ = _eng(tmp_path, [
        {"steps": [("click", ("link", "Su Doku"), "")], "params": {"problem": "96"}},
        {"done": True, "answer": "Level 2", "evidence": "Difficulty: Level 2", "params": {"problem": "96"}},
        *[{"impossible": "not in this list"}] * 3])
    first = _go(eng, site, "what is the difficulty of problem 96?", "/archives")
    assert first.answer == "Level 2", first.reason
    near = _go(eng, site, "what is the difficulty of problem 97?", "/archives")
    assert (near.answer, near.model_calls) == ("Level 3", 0), (near.answer, near.reason)
    other = _go(eng, site, "what is the difficulty of problem 215?", "/archives")
    assert not other.ok and other.answer != "Level 2", other.answer
    eng.close()


@pytest.mark.parametrize("to, other", [("/problem={n}", "/problem=96"), ("/show?id={n}", "/show?id=96")])
def test_a_link_followed_before_does_not_excuse_it(to, other):
    step = {"verb": "click", "target": {"role": "link", "name": "Su Doku", "near": ""}, "before": "/set/4", "after": {"url": to}}
    assert check_after(step, "https://a.example" + to.replace("{n}", "215"), "", {"n": "215"}, True)
    assert not check_after(step, "https://a.example" + other, "", {"n": "215"}, True)
    chosen = step | {"target": {"role": "link", "name": "{name}", "near": ""}}  # the task picked the link: its page has its own number
    assert check_after(chosen, "https://a.example" + other, "", {"n": "215", "name": "Su Doku"}, True)
    placed = step | {"after": {"url": "/found?q={n}&id=19"}}  # what was chosen before has a number of its own
    assert check_after(placed, "https://a.example/found?q=215&id=27", "", {"n": "215"}, True) and not check_after(placed, "https://a.example/found?q=96&id=27", "", {"n": "215"}, True)
