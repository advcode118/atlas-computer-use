"""A link for a new tab that the mouse cannot reach is opened by its address, as any other link is."""
from __future__ import annotations

import pytest

from benchmarks.actions_v1 import fixture
from tests.test_compass_keep_facts import _eng, _go, site  # noqa: F401

MOVES = "<style>@keyframes m{to{transform:translateX(40px)}} .m{display:inline-block;animation:m .2s infinite alternate}</style>"  # never at rest: no click lands on it
pytestmark = pytest.mark.filterwarnings("ignore")


@pytest.mark.parametrize("target", ["", " target=_blank"], ids=["this tab", "a new tab"])
@pytest.mark.parametrize("place", ["", "m"], ids=["in reach", "out of reach"])
def test_a_link_is_followed_wherever_it_stands(tmp_path, site, monkeypatch, target, place):  # noqa: F811
    monkeypatch.setitem(fixture.EXTRA_PAGES, "/hits", ("Hits", f"{MOVES}<h1>Hits</h1><a href=/hit{target} class='{place}'>Mystic Crucifixion</a>"))
    monkeypatch.setitem(fixture.EXTRA_PAGES, "/hit", ("Hit", "<h1>Mystic Crucifixion</h1><p>Height: 72.4 cm</p>"))
    turns = [{"steps": [("click", ("link", "Mystic Crucifixion"), "")]}, {"done": True, "answer": "72.4 cm", "evidence": "Height: 72.4 cm"}]
    eng, actor = _eng(tmp_path, [*turns, {"impossible": "x"}, {"impossible": "x"}])
    for _ in range(2):  # the saved way goes there too
        r = _go(eng, site, "how high is the Mystic Crucifixion?", "/hits")
        assert r.answer == "72.4 cm", (r.reason, actor.seen[-1][:500])
    assert r.model_calls == 0
    eng.close()


def test_a_link_out_of_reach_to_a_place_on_the_page_is_not_opened_anew(tmp_path, site, monkeypatch):  # noqa: F811
    monkeypatch.setitem(fixture.EXTRA_PAGES, "/hits", ("Hits", f"{MOVES}<h1>Hits</h1><a href='#more' target=_blank class=m>More</a><p id=more>Height: 72.4 cm</p>"))
    eng, actor = _eng(tmp_path, [{"steps": [("click", ("link", "More"), "")]}, {"impossible": "x"}, {"impossible": "x"}])
    _go(eng, site, "how high is it?", "/hits")
    assert "FAILED" in actor.seen[1]
    eng.close()
