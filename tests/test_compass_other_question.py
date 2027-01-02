"""A route saved for another question may end on the page of another thing: what an open model reads there gets a second look."""
from __future__ import annotations

import pytest

from benchmarks.actions_v1 import fixture
from compass import Compass
from tests.test_compass_keep_facts import OPEN, Notes

pytestmark = pytest.mark.filterwarnings("ignore")
SEATS = {"Oldport": ("Reds", "42", "15,560"), "Newford": ("Blues", "54", "8,510")}
FAULT = "Oldport was won by the Reds, not the Blues."
READ = {"read": {"answer": "15,560", "evidence": "Majority in 2017: 15,560"}}


class Router(Notes):
    same = False

    def __call__(self, **kw):
        if kw.get("tag") == "act_route":
            return {"json": {"use": {"route": "1", "same": self.same, "values": ["2017"]}}, "text": "", "usd": 0.001, "attempts": 1}
        reply = super().__call__(**kw)
        return {**reply, "json": {**reply["json"], "proven": True}} if kw.get("tag") == "act_read" else reply


@pytest.fixture
def learned(tmp_path, monkeypatch):
    monkeypatch.setitem(fixture.EXTRA_PAGES, "/seats", ("Seats", "<h1>Narrowest wins of 2010</h1>" + "".join(f"<p><a href='/seats/{n.lower()}'>{n}</a> {who} {by}</p>" for n, (who, by, _) in SEATS.items())))
    for n, (who, _, then) in SEATS.items():
        monkeypatch.setitem(fixture.EXTRA_PAGES, f"/seats/{n.lower()}", (n, f"<h1>{n}</h1><a href='/seats/{n.lower()}/2017'>Year 2017</a> <a href='/seats'>All seats</a>"))
        monkeypatch.setitem(fixture.EXTRA_PAGES, f"/seats/{n.lower()}/2017", (n, f"<h1>{n}</h1><p>Votes in 2017: 34,464</p><p>Majority in 2017: {then}</p><a href='/seats'>All seats</a>"))
    fx = fixture.ShopFixture()
    actor = Router([{"steps": [("click", ("link", "Oldport"), "")], "params": {"year": "2017"}}, {"steps": [("click", ("link", "Year 2017"), "")]},
                    {"done": True, "answer": "34,464", "evidence": "Votes in 2017: 34,464"}])
    eng = Compass(db_path=tmp_path / "c.sqlite", complete=actor, model=OPEN)
    r = eng.act("find the seat the Reds won most narrowly in 2010; how many votes did its winner get in 2017?", f"{fx.url}/seats", fallback=False)
    assert r.answer == "34,464" and r.learned, (r.reason, r.metadata)
    actor.checked = 0
    yield eng, actor, lambda ask: eng.act(ask, f"{fx.url}/seats", fallback=False)
    eng.close()
    fx.close()


ASK = "what was the Blues' narrowest seat of 2010, and how big was the majority there in 2017?"


def test_the_page_of_another_thing_gives_no_answer(learned):
    _, actor, go = learned
    actor.faults = (FAULT,)
    actor.turns += [READ, {"steps": [("click", ("link", "Newford"), "")], "params": {"year": "2017"}}, {"steps": [("click", ("link", "Year 2017"), "")]},
                    {"done": True, "answer": "8,510", "evidence": "Majority in 2017: 8,510"}]
    for calls in (False, True):  # it starts over, so that its own way is the one that is saved
        r = go(ASK)
        assert r.answer == "8,510" and (r.model_calls == 0) is calls, (r.reason, r.metadata)
    assert "Oldport" not in actor.seen[-1].partition("DONE SO FAR")[2].partition("URL:")[0]


def test_a_right_reading_costs_one_look_and_is_then_known(learned):
    _, actor, go = learned
    actor.turns += [READ]
    r = go("how big was the majority in 2017 in the seat the Reds won most narrowly in 2010?")
    assert r.answer == "15,560" and actor.checked == 1, (r.reason, r.metadata)
    assert 'saved for another task: "find the seat the Reds won' in actor.claim  # else it takes the seat for the one this task means
    r = go("how big was the majority in 2017 in the seat the Reds won most narrowly in 2010?")
    assert (r.answer, r.model_calls, actor.checked) == ("15,560", 0, 1), r.metadata


def test_the_same_question_in_other_words_is_read_as_before(learned):
    _, actor, go = learned
    actor.same = True
    actor.turns += [{"read": {"answer": "34,464", "evidence": "Votes in 2017: 34,464"}}]
    r = go("votes of the 2017 winner in the seat that the Reds held by the least in 2010?")
    assert r.answer == "34,464" and actor.checked == 1, (r.reason, r.metadata)  # only since "the least" asks for one of a ranking
    assert "saved for another task" not in actor.claim
