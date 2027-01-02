"""Of a long page the model sees the lines that speak of its task, also when a scroll brought a whole screen of others; and a tab that a link opened has nothing to go back to."""
from __future__ import annotations

import time

import pytest

from benchmarks.actions_v1 import fixture
from compass import Compass
from compass.actions import excerpt, task_words
from tests.test_compass_actions import Actor

pytestmark = pytest.mark.filterwarnings("ignore")
WORDS = task_words("system check id for URL namespace isn't unique warning (format like urls.W001)")
HEAD = "\n".join(f"Chapter {n}" for n in range(500))
SCREEN = ["Templates of the site and their settings", *(f"templates.E{n:03}: the option {n} of the engine is not a string and was given another name in the file of settings" for n in range(14)),
          "urls.W001: Your pattern uses an include with a route ending with a dollar sign", "urls.W002: Your pattern has a route beginning with a slash",
          "urls.W005: URL namespace <namespace> isn't unique. You may not be able to reverse all URLs in this namespace.",
          "admin.E001: The value of raw_id_fields must be a list or tuple and no other form of it"]
TAIL = [f"models.E{n:03}: the name of the form {n} is given twice" for n in range(3)] + [f"fields.W{n:03}: a field was removed in the version before {n}" for n in range(200)]


def _page(before=()):
    return "\n".join([HEAD, *before, *SCREEN, *TAIL])


@pytest.mark.parametrize("more", [2500, 4000])
def test_a_screen_too_long_to_show_is_shown_around_the_line_that_matters(more):
    others = [f"About {n}: a system check warning of a URL namespace that isn't unique, in this format, like urls.W001{n}, and where else to read of it" for n in range(40)]  # elsewhere, and with more of the task's words
    got = excerpt(_page(others), WORDS, len(HEAD), SCREEN, more)
    assert "urls.W005: URL namespace" in got and "admin.E001" in got and len(got) < len(HEAD) + more + 700


def test_a_screen_that_fits_is_shown_whole_and_one_without_such_a_line_from_its_top():
    assert all(x in excerpt(_page(), WORDS, len(HEAD), SCREEN[-4:], 2500) for x in SCREEN[-4:])
    got = excerpt(_page(), ["zebra"], len(HEAD), SCREEN, 2500)
    assert SCREEN[0] in got and SCREEN[1] in got and "urls.W005" not in got


@pytest.mark.parametrize("task, line, shown", [
    ("how many awards", "Award: 12", True), ("how many award", "Awards: 12", True), ("the matches played", "Match 7 was played", True), ("recording of 1971", "Record of the year", True),
    ("the namespace", "Name: 12", False), ("its format", "Form 12", False), ("the comparison", "Comp: 12", False)])
def test_the_beginning_of_a_word_is_another_word(task, line, shown):
    lines = [f"Filler {n} stands here" for n in range(300)]
    lines[200] = line
    assert (line in excerpt("\n".join(lines), task_words(task), 1000, more=400)) is shown


def test_a_tab_without_a_page_before_says_so_at_once(tmp_path, monkeypatch):
    monkeypatch.setitem(fixture.EXTRA_PAGES, "/list", ("List", "<h1>List</h1><a href=/map target=_blank>Map</a><p>Code: 4711</p>"))
    monkeypatch.setitem(fixture.EXTRA_PAGES, "/map", ("Map", "<h1>Map</h1>"))
    fx = fixture.ShopFixture()
    actor = Actor([{"steps": [("click", ("link", "Map"), "")]}, {"steps": [("back", None, "")]}, {"steps": [("switch_tab", None, "0")]}, {"done": True, "answer": "4711", "evidence": "Code: 4711"}])
    eng = Compass(db_path=tmp_path / "c.sqlite", complete=actor, model="gpt-6.2-sol")
    try:
        t0 = time.monotonic()
        r = eng.act("look at the map and then tell me the code of the list", f"{fx.url}/list", fallback=False)
        assert r.answer == "4711", (r.reason, r.metadata)
        assert "has no page before this one" in actor.seen[2] and "switch_tab" in actor.seen[2] and time.monotonic() - t0 < 12
        back = next(s for s in r.metadata["trace"]["steps"] if s["verb"] == "back")
        assert not back["ok"] and back["ms"] < 2000, back
    finally:
        eng.close()
        fx.close()
