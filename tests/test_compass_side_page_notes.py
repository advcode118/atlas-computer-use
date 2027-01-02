"""Facts of a page that was only looked into (`peek`) are noted like any, and a guessed address that is no page is said to be none."""
from __future__ import annotations

import pytest

from benchmarks.actions_v1 import fixture
from tests.test_compass_keep_facts import _eng, _go, site  # noqa: F401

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


def test_a_run_sent_back_to_a_page_it_has_seen_is_not_stuck(tmp_path, site):  # noqa: F811
    """It looked at both pages again to be sure, gave the right answer on the wrong one, and was told to go where it noted it."""
    to = lambda n: {"steps": [("goto", None, f"{site.url}/w/{n.lower()}")]}  # noqa: E731
    end = {"done": True, "answer": "1867", "evidence": "Born: 1867"}
    eng, actor = _eng(tmp_path, [to("Marie"), {**to("Irene"), "keep": ["birth year of Marie = 1867"]}, to("Marie"), to("Irene"), end, to("Marie"), end])
    r = _go(eng, site, "who of Marie and Irene was born first, and when? Give the year.")
    assert r.answer == "1867" and "what you noted on another page" in actor.seen[5], (r.reason, len(actor.seen))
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


def test_every_fact_of_a_long_list_is_noted_and_shown_again(tmp_path, site, monkeypatch):  # noqa: F811
    """Six a turn were taken and twenty shown: of thirteen bills with two dates each, the rest was lost without a word."""
    facts = [f"{what} of bill {n} = {n}-{i}" for n in range(101, 114) for i, what in enumerate(("first reading", "royal assent"), 1)]
    monkeypatch.setitem(fixture.EXTRA_PAGES, "/acts", ("Acts", "<h1>Acts</h1><a href=/people>People</a>" + "".join(f"<p>Bill {n}: {n}-1, {n}-2</p>" for n in range(101, 114))))
    eng, actor = _eng(tmp_path, [{"steps": [("click", ("link", "People"), "")], "keep": facts}, {"impossible": "x"}, {"impossible": "x"}])
    _go(eng, site, "which bill took longest?", "/acts")
    got, left = _noted(actor.seen[1])
    assert [x for x in facts if x not in got] == [] and not left
    eng.close()


def test_a_day_noted_in_figures_is_the_one_that_the_page_has_in_words(tmp_path, site, monkeypatch):  # noqa: F811
    _bills(monkeypatch)
    end = {"done": True, "worked": "245", "how": "difference", "of": ["2008-06-18", "2007-10-17"], "evidence": ""}
    keep = ["S-207 first reading = 2007-10-17", "S-207 royal assent = 2008-06-18", "S-207 second reading = 2007-10-18"]
    eng, actor = _eng(tmp_path, [{"steps": [("click", ("link", "S-207"), "")]}, {"steps": [("goto", None, f"{site.url}/bills")], "keep": keep}, end, {"impossible": "x"}, {"impossible": "x"}])
    r = _go(eng, site, "how many days did S-207 take?", "/bills")
    got, left = _noted(actor.seen[2])
    assert r.answer == "245" and "- S-207 royal assent = 18 June 2008" in got and "second reading" not in got and "2007-10-18" in left, (r.reason, got, left)
    eng.close()
