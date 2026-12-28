"""A site that is down or takes no more requests: said plainly, without a model, and not held against the saved route."""
from __future__ import annotations

import pytest

from benchmarks.actions_v1 import fixture
from compass.act_agent import AgentActions
from tests.test_compass_actions import Actor, _eng
from tests.test_compass_agent_finds import at
from tests.test_compass_several import page, shop  # noqa: F401

pytestmark = pytest.mark.filterwarnings("ignore")

STEPS = [{"steps": [("click", ("link", "Opening hours"), "")]}, {"done": True, "answer": "9 to 5", "evidence": "Open 9 to 5"}]


@pytest.fixture
def trouble(monkeypatch):
    return lambda path, *codes: monkeypatch.setitem(fixture.TROUBLE, path, list(codes))


@pytest.fixture
def saved(tmp_path, shop, page):  # noqa: F811
    page("/lib", "<h1>Library</h1><a href='/lib-hours'>Opening hours</a>")
    page("/lib-hours", "<h1>Hours</h1><p>Open 9 to 5</p>")
    actor = Actor(list(STEPS))
    eng = _eng(tmp_path, actor)
    go = lambda **kw: eng.act(f"On {shop.url}/lib tell me the opening hours", f"{shop.url}/lib", fallback=False, **kw)  # noqa: E731
    assert go().answer == "9 to 5"
    eng.wait_learning(30)  # what is learned after the answer opens a page too: it is not to meet the trouble in place of the run
    return eng, actor, go


@pytest.mark.parametrize("path, codes, says", [
    ("/lib-hours", [503], "out of order"),
    ("/lib-hours", [429], "takes no more requests"),
    ("/lib", [429], "takes no more requests"),
    ("/lib", [502, 502], "out of order"),
])
def test_trouble_is_named_for_free_and_the_route_stays_good(saved, trouble, path, codes, says):
    eng, actor, go = saved
    asked = actor.calls
    for _ in range(2):
        trouble(path, *codes)
        r = go()
        assert r.status == "unsure" and says in r.reason, r.reason
    assert actor.calls == asked  # nobody was paid to look at an error page
    assert [x[0] for x in eng.store._conn.execute("SELECT failures FROM action_skills")] == [0]
    assert go().answer == "9 to 5" and actor.calls == asked


def test_an_error_that_is_gone_a_moment_later_does_not_show(saved, trouble):
    _eng, actor, go = saved
    asked = actor.calls
    trouble("/lib", 503)
    assert go().answer == "9 to 5" and actor.calls == asked


def test_an_agent_is_told(tmp_path, shop, page, trouble):  # noqa: F811
    page("/lib", "<h1>Library</h1><a href='/lib-hours'>Opening hours</a>")
    trouble("/lib-hours", 429)
    a = AgentActions(_eng(tmp_path, Actor([])))
    s = a.start(f"On {shop.url}/lib tell me the opening hours", f"{shop.url}/lib")
    r = a.step(s["session_id"], [{"verb": "click", "el": at(s, "Opening hours"), "value": ""}])
    assert "takes no more requests" in r["note"], r


def test_a_page_that_works_although_it_answers_with_an_error_is_used():
    from compass.actions import turned_away
    full = {"text": "Bus times " * 300, "els": [{}] * 40, "url": "https://bus.example/"}
    assert turned_away(full, 500) == "" and turned_away({"text": "Not found", "els": [], "url": "https://x.example/"}, 404) == ""
