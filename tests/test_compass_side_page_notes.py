"""Facts of a page that was only looked into (`peek`) are noted like any, and a guessed address that is no page is said to be none."""
from __future__ import annotations

import pytest

from benchmarks.actions_v1 import fixture
from tests.test_compass_keep_facts import BORN, _eng, _go, site  # noqa: F401

pytestmark = pytest.mark.filterwarnings("ignore")
DAYS = {"S-203": ("17 October 2007", "17 April 2008"), "S-207": ("17 October 2007", "18 June 2008")}


def _bills(monkeypatch):
    for n, (first, last) in DAYS.items():
        monkeypatch.setitem(fixture.EXTRA_PAGES, f"/{n.lower()}", (n, f"<h1>Bill {n}</h1><p>First reading {first}</p><p>Royal assent {last}</p>"))
    monkeypatch.setitem(fixture.EXTRA_PAGES, "/bills", ("Bills", "<h1>Bills</h1>" + "".join(f"<p><a href=/{n.lower()}>{n}</a></p>" for n in DAYS)))
    return {"steps": [("peek", None, ("link", n)) for n in DAYS]}


def _noted(prompt):
    return prompt.partition("NOTED ON THE WAY")[2].partition("\n\n")[0], prompt.partition("\nNOT NOTED")[2].partition("\n\n")[0]


def test_facts_of_side_pages_are_noted_each_from_the_page_it_names(tmp_path, site, monkeypatch):  # noqa: F811
    keep = ["S-203 first reading = 17 October 2007", "S-207 royal assent = 18 June 2008", "S-203 royal assent = 18 June 2008", "the later assent = 18 June 2008",
            "a first reading = 17 October 2007", "S-207 days = 245"]
    eng, actor = _eng(tmp_path, [_bills(monkeypatch), {"steps": [("click", ("link", "S-203"), "")], "keep": keep}, {"impossible": "x"}, {"impossible": "x"}])
    _go(eng, site, "how many days did S-207 take?", "/bills")
    got, left = _noted(actor.seen[2])
    # S-203 has no 18 June, and which of two pages "a first reading" is of, nobody can tell
    assert [x in got for x in keep] == [True, True, False, True, False, False], got
    assert [x in left for x in keep] == [False, False, True, False, True, True], left
    eng.close()


def test_a_sum_of_facts_from_side_pages_is_right_again_later(tmp_path, site, monkeypatch):  # noqa: F811
    end = {"done": True, "worked": "245", "how": "difference", "of": ["18 June 2008", "17 October 2007"], "evidence": ""}
    keep = ["S-207 first reading = 17 October 2007", "S-207 royal assent = 18 June 2008"]
    eng, actor = _eng(tmp_path, [_bills(monkeypatch), {**end, "keep": keep}, *[{"impossible": "x"}] * 3])
    first = _go(eng, site, "how many days did S-207 take?", "/bills")
    assert (first.answer, first.learned) == ("245", False), (first.reason, actor.seen[-1][-900:])
    monkeypatch.setitem(fixture.EXTRA_PAGES, "/s-207", ("S-207", "<h1>Bill S-207</h1><p>First reading 17 October 2007</p><p>Royal assent 19 June 2008</p>"))
    assert _go(eng, site, "how many days did S-207 take?", "/bills").answer != "245"  # the page says otherwise now
    eng.close()


def test_an_address_that_is_no_page_is_said_to_be_none(tmp_path, site, monkeypatch):  # noqa: F811
    _bills(monkeypatch)
    eng, actor = _eng(tmp_path, [{"steps": [("goto", None, f"{site.url}/s-999")]}, {"steps": [("goto", None, f"{site.url}/s-203")]}, {"impossible": "x"}, {"impossible": "x"}])
    _go(eng, site, "how many days did S-207 take?", "/bills")
    did = [x for x in actor.seen[2].split("\n") if x.startswith("- goto")]
    assert ["no such page (404)" in x for x in did] == [True, False], did
    eng.close()


def _walk(names, end):
    """To each page and back to the list, each birth year noted there."""
    turns = [{"steps": [("click", ("link", names[0]), "")]}]
    for a, b in zip(names, names[1:]):
        turns += [{"steps": [("click", ("link", "All people"), "")], "keep": [f"birth year of {a} = {BORN[a][0]}"]}, {"steps": [("click", ("link", b), "")]}]
    return [*turns, end, {"impossible": "x"}, {"impossible": "x"}]


def test_an_answer_noted_on_another_page_is_checked_there_at_once(tmp_path, site):  # noqa: F811
    """It is right, and its page and line are known: no turn is spent on going back, and no run ends as stuck on the way."""
    end = {"done": True, "answer": "1867", "evidence": "Born: 1867", "params": {"who": "Marie"}}
    eng, actor = _eng(tmp_path, _walk(["Marie", "Irene"], end))
    r = _go(eng, site, "who of Marie and Irene was born first, and when? Give the year.")
    assert (r.answer, len(actor.seen), r.learned) == ("1867", 4, False), (r.reason, actor.seen[-1][-700:])
    assert r.evidence[0].url.endswith("/marie") and actor.checked, r.evidence
    eng.close()


def test_a_noted_answer_that_its_page_no_longer_says_is_not_taken(tmp_path, site, monkeypatch):  # noqa: F811
    end = {"done": True, "answer": "1867", "evidence": "Born: 1867", "params": {"who": "Marie"}}
    turns = _walk(["Marie", "Irene"], end)
    eng, actor = _eng(tmp_path, turns)
    real = actor.__class__.__call__

    def call(self, **kw):  # the page changes just before the answer is given
        if len(self.turns) == 3:
            monkeypatch.setitem(fixture.EXTRA_PAGES, "/w/marie", ("Marie", "<h1>Marie</h1><p>Born: 1868</p>"))
        return real(self, **kw)
    monkeypatch.setattr(actor.__class__, "__call__", call)
    r = _go(eng, site, "who of Marie and Irene was born first, and when? Give the year.")
    assert r.answer != "1867" and not r.ok, r.answer
    eng.close()


def test_several_facts_in_one_note_are_taken_one_by_one(tmp_path, site, monkeypatch):  # noqa: F811
    """ "Stage 7: Turra - Vella, 28 km, 9 h 15 min, ends Vella" stands nowhere as a whole. Its parts do, and what the model added does not."""
    monkeypatch.setitem(fixture.EXTRA_PAGES, "/stage-7", ("Stage 7", "<h1>Stage 7: Turra - Vella</h1><p>Length: 28 km</p><p>Time: 9 h 15 min</p><p>12 huts</p><p>May 2027</p><a href=/people>On</a>"))
    keep = ["longest stage = Stage 7: Turra - Vella, 28 km, 9 h 15 min, ends Vella", "the other = 31 km, 7 h 25 min", "counted = 12, 7", "day = Monday, May 3, 2027"]
    eng, actor = _eng(tmp_path, [{"steps": [("click", ("link", "On"), "")], "keep": keep}, {"impossible": "x"}, {"impossible": "x"}])
    _go(eng, site, "how long is the stage?", "/stage-7")
    got, left = _noted(actor.seen[1])
    assert [x.partition(" (")[0] for x in got.split("\n") if x.startswith("- ")] == [f"- longest stage = {x}" for x in ("Stage 7: Turra - Vella", "28 km", "9 h 15 min")], got
    assert all(x in left for x in keep[1:]) and keep[0] not in left, left
    eng.close()
