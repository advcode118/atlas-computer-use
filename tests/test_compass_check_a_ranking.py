"""What the small call reads after a saved route gets a second look when the task asks for one of a ranking: it named the highest where the second highest was asked for."""
from __future__ import annotations

import pytest

from benchmarks.actions_v1 import fixture
from compass import Compass
from compass.act_runner import A_PICK
from tests.test_compass_keep_facts import OPEN, Notes

pytestmark = pytest.mark.filterwarnings("ignore")
PAGE = """<h1>Hills</h1><label for=r>Region</label> <select id=r onchange="t.innerHTML = H[this.value].map(h => '<tr><td>' + h[0] + '</td><td>' + h[1] + ' m</td></tr>').join('')">
<option>All</option><option>North</option><option>South</option></select><table><tbody id=t></tbody></table>
<script>const H = {All: [], North: [['Aldow', 310], ['Brant', 905], ['Corrie', 640]], South: [['Dunmore', 720], ['Esk Fell', 410], ['Fairlie', 815]]}</script>"""
FAULT = "Fairlie is the highest; the second highest is Dunmore."
FIRST, SECOND = {"answer": "Fairlie", "evidence": "Fairlie 815 m"}, {"answer": "Dunmore", "evidence": "Dunmore 720 m"}


class Reader(Notes):
    def __call__(self, **kw):
        if kw.get("tag") == "act_route":
            return {"json": {"use": {"route": "1", "same": True, "values": ["South"]}}, "text": "", "usd": 0.001, "attempts": 1}
        reply = super().__call__(**kw)
        return {**reply, "json": {**reply["json"], "proven": True}} if kw.get("tag") == "act_read" else reply


@pytest.fixture
def hills(tmp_path, monkeypatch, request):
    monkeypatch.setitem(fixture.EXTRA_PAGES, "/hills", ("Hills", PAGE))
    fx = fixture.ShopFixture()
    actor = Reader([{"steps": [("choose", ("combobox", "Region"), "North")], "params": {"region": "North"}}, {"done": True, "answer": "Corrie", "evidence": "Corrie 640 m"}])
    eng = Compass(db_path=tmp_path / "c.sqlite", complete=actor, model=getattr(request, "param", OPEN))
    r = eng.act("choose the region North and give the second highest hill", f"{fx.url}/hills", fallback=False)
    assert r.answer == "Corrie" and r.learned, (r.reason, r.metadata)
    actor.checked = 0
    yield actor, lambda ask: eng.act(ask, f"{fx.url}/hills", fallback=False)
    eng.close()
    fx.close()


ASK = "which hill of the South region is the second highest?"


def test_a_misread_ranking_is_read_again_on_the_same_page(hills):
    actor, go = hills
    actor.faults = (FAULT,)
    actor.turns += [{"read": FIRST}, {"done": True, **SECOND}]
    r = go(ASK)
    assert r.answer == "Dunmore" and actor.checked == 2, (r.reason, r.metadata)
    assert FAULT in actor.seen[-1] and len([s for s in r.metadata["trace"]["steps"] if s["verb"] == "choose"]) == 1  # nothing was done anew


def test_a_ranking_read_right_costs_one_look(hills):
    actor, go = hills
    actor.turns += [{"read": SECOND}]
    r = go(ASK)
    assert r.answer == "Dunmore" and actor.checked == 1, (r.reason, r.metadata)


def test_a_ranking_that_stays_in_doubt_gives_no_answer(hills):
    actor, go = hills
    actor.faults = (FAULT,) * 9
    actor.turns += [{"read": FIRST}] + [{"done": True, **FIRST}] * 8
    r = go(ASK)
    assert r.answer is None and not r.ok, r.metadata


def test_a_plain_value_is_read_without_a_second_look(hills):
    actor, go = hills
    actor.turns += [{"read": {"answer": "410 m", "evidence": "Esk Fell 410 m"}}]
    r = go("how high is Esk Fell in the South region?")
    assert r.answer == "410 m" and not actor.checked, (r.reason, r.metadata)


@pytest.mark.parametrize("hills", ["gpt-6.2-sol"], indirect=True)
def test_other_models_get_no_second_look(hills):
    actor, go = hills
    actor.turns += [{"read": SECOND}]
    assert go(ASK).answer == "Dunmore" and not actor.checked


@pytest.mark.parametrize("task, ranked", [("the second-highest Latitude", True), ("2nd earliest date", True), ("the oldest one", True), ("the third most visited", True),
                                          ("the interest rate", False), ("the length of the ship", False)])
def test_which_tasks_ask_for_one_of_a_ranking(task, ranked):
    assert bool(A_PICK.search(task)) is ranked
