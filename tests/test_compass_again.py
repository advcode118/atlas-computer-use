"""The same task again, word for word, where no route could be saved: no model while every page says the same, the model once one letter differs."""
from __future__ import annotations

import json

import pytest

from benchmarks.actions_v1 import fixture
from tests.test_compass_actions import Actor, _eng
from tests.test_compass_compared_answers import _go, branches  # noqa: F401

pytestmark = pytest.mark.filterwarnings("ignore")
SAY = "What is the smaller stock, Bristol's or Oxford's?"
CLICK = lambda name, role="link": ("click", (role, name), "")  # noqa: E731


def _smaller(answer="7", last="Oxford"):
    return [{"steps": [CLICK("Bristol")], "params": {"first": "Bristol", "second": "Oxford"}}, {"steps": [CLICK("All branches")]},
            {"steps": [CLICK(last)]}, {"done": True, "answer": answer, "evidence": f"Stock: {answer}"}]


def _saved(eng) -> list[str]:
    return [r["body_json"] for r in eng.store._conn.execute("SELECT body_json FROM action_again").fetchall()]


def test_a_comparison_is_repeated_without_a_model_while_its_pages_stay(tmp_path, branches):  # noqa: F811
    eng = _eng(tmp_path, Actor(_smaller()))
    first = _go(eng, branches, SAY)
    assert first.answer == "7" and not first.learned
    for _ in range(2):
        r = _go(eng, branches, SAY)
        assert (r.status, r.answer, r.model_calls, r.source, r.reused) == ("verified", "7", 0, "action_exact_replay", True), r.metadata
        assert "Stock: 7" in r.evidence[0].snippet
    saved, = _saved(eng)
    assert "stock" not in saved and "Oxford's" not in saved and '"7"' not in saved  # neither the answer nor the task
    eng.close()


@pytest.mark.parametrize("town, stock, smaller", [("Bristol", 3, "Bristol"), ("Oxford", 27, "Bristol"), ("Oxford", 8, "Oxford")])
def test_one_changed_page_and_the_model_looks_again(tmp_path, branches, town, stock, smaller):  # noqa: F811
    eng = _eng(tmp_path, actor := Actor(_smaller()))
    assert _go(eng, branches, SAY).answer == "7"
    branches.stock[town] = stock
    branches.rebuild()
    now = str(branches.stock[smaller])
    other = "Oxford" if smaller == "Bristol" else "Bristol"
    actor.turns = [{"steps": [CLICK(other)], "params": {"first": "Bristol", "second": "Oxford"}}, {"steps": [CLICK("All branches")]}, {"steps": [CLICK(smaller)]},
                           {"done": True, "answer": now, "evidence": f"Stock: {now}"}]
    r = _go(eng, branches, SAY)
    assert r.answer == now and r.model_calls == 4 and r.metadata["replay_failed"]["why"] == "page_changed", r.metadata
    assert _go(eng, branches, SAY).model_calls == 0  # saved anew
    eng.close()


def test_a_total_is_worked_out_again_from_the_pages(tmp_path, branches):  # noqa: F811
    """Leeds was looked at too, so no route is saved."""
    say = "How many do Bristol and Oxford have in stock together?"
    eng = _eng(tmp_path, Actor([
        {"steps": [CLICK("Bristol")]}, {"steps": [("keep", None, "stock of Bristol = 12"), CLICK("All branches")]}, {"steps": [CLICK("Leeds")]},
        {"steps": [("keep", None, "stock of Leeds = 5"), CLICK("All branches")]}, {"steps": [CLICK("Oxford")]},
        {"done": True, "worked": "19", "how": "total", "of": ["12", "7"], "evidence": "Stock: 12\nStock: 7"}]))
    first = _go(eng, branches, say)
    assert first.answer == "19" and not first.learned, first.reason
    r = _go(eng, branches, say)
    assert r.answer == "19" and r.model_calls == 0, r.metadata
    eng.close()


@pytest.mark.parametrize("say", ["What is the smaller stock today, Bristol's or Oxford's?", "What is the smaller stock since Monday, Bristol's or Oxford's?"])
def test_a_task_that_depends_on_the_day_is_not_kept(tmp_path, branches, say):  # noqa: F811
    eng = _eng(tmp_path, Actor(_smaller()))
    assert _go(eng, branches, say).answer == "7" and not _saved(eng)
    eng.close()


def test_an_answer_that_no_page_shows_is_not_kept(tmp_path, branches):  # noqa: F811
    eng = _eng(tmp_path, Actor([*_smaller()[:3], {"done": True, "answer": "Oxford's stock", "evidence": "Stock: 7"}, {"impossible": "x"}, {"impossible": "x"}]))
    r = _go(eng, branches, SAY)
    assert not r.ok or not _saved(eng) or "Oxford's stock" in json.dumps(fixture.EXTRA_PAGES)
    eng.close()


def test_nothing_is_kept_once_something_was_sent(tmp_path, branches, monkeypatch):  # noqa: F811
    monkeypatch.setitem(fixture.EXTRA_PAGES, "/b/bristol", ("Bristol", "<h1>Bristol</h1><p>Stock: 12</p><button onclick=\"fetch('/p',{method:'POST',body:'x'})\">Hold one</button><a href=/branches>All branches</a>"))
    turns = _smaller()
    turns[1]["steps"].insert(0, CLICK("Hold one", "button"))
    eng = _eng(tmp_path, Actor(turns))
    assert _go(eng, branches, SAY).answer == "7" and len(branches.writes) == 1 and not _saved(eng)
    eng.close()


def test_pages_that_never_stay_the_same_are_given_up_and_a_site_is_forgotten(tmp_path, branches):  # noqa: F811
    eng = _eng(tmp_path, Actor(_smaller()))
    _go(eng, branches, SAY)
    (key, site), = eng.store._conn.execute("SELECT goal_key, site FROM action_again").fetchall()
    for _ in range(3):
        assert eng.store.load_again(key)
        eng.store.mark_again(key, False)
    assert not eng.store.load_again(key)
    assert eng.store.forget(site=site) >= 1 and not _saved(eng)
    eng.close()
