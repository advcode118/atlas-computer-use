"""A sum of one number out of each of two noted sizes: "98 x 28 mm" and "100 x 90 mm", the longer sides together."""
from __future__ import annotations

import pytest

from benchmarks.actions_v1 import fixture
from tests.test_compass_keep_facts import _eng, _go, site  # noqa: F401

pytestmark = pytest.mark.filterwarnings("ignore")
ISO, STM = '(98 x 28)mm ~ (3.8 x 1)"', '(100 x 90)mm ~ (3.9 x 3.5)"'
SAY = "how many mm are the longer sides of the boards ISO and P405 together?"


@pytest.fixture
def boards(monkeypatch):
    for name, line in (("ISO", f"PCB dimensions: {ISO}"), ("P405", f"Dimensions: {STM}")):
        monkeypatch.setitem(fixture.EXTRA_PAGES, f"/b/{name}", (name, f"<h1>{name}</h1><p>A board of the year 2014</p><p>{line}</p><a href=/boards>All boards</a>"))
    monkeypatch.setitem(fixture.EXTRA_PAGES, "/boards", ("Boards", "<h1>All boards</h1><a href=/b/ISO>ISO</a> <a href=/b/P405>P405</a>"))


def _turns(*ends, first="(98 x 28)mm", second="(100 x 90)mm"):
    link = lambda n: ("click", ("link", n), "")  # noqa: E731
    last = [{**e, "keep": [f"P405 = {second}"]} if n == 0 else e for n, e in enumerate(ends)]
    return [{"steps": [link("ISO")]}, {"steps": [link("All boards")], "keep": [f"ISO = {first}"]}, {"steps": [link("P405")]}, *last]


def _says(answer, evidence=f"Dimensions: {STM}"):
    return {"done": True, "answer": answer, "evidence": evidence}


def _sum(of, worked="198", how="total"):
    return {"done": True, "worked": worked, "how": how, "of": of, "evidence": ""}


@pytest.mark.parametrize("ends", [
    [_says("198")],                                                            # with the line of one of them
    [_says("198", f"PCB dimensions: {ISO}\nDimensions: {STM}")],               # with both lines
    [_says("198", "")],
    [_sum(["(98 x 28)mm", "(100 x 90)mm"]), _sum(["98", "100"])],              # asked for the single numbers, it gives them and no lines
], ids=["one line", "both lines", "no line", "single numbers"])
def test_the_longer_sides_of_two_boards(tmp_path, site, boards, ends):  # noqa: F811
    eng, actor = _eng(tmp_path, _turns(*ends))
    r = _go(eng, site, SAY, "/boards")
    eng.close()
    assert r.answer == "198" and not r.learned, r.reason
    assert "the total of 98 and 100" in actor.claim and "98 x 28" in actor.claim, "a second look sees what was added up"


@pytest.mark.parametrize("ends", [
    [_says("199")],                                     # does not add up
    [_says("108")],                                     # the 8 of 98
    [_says("101.9")],                                   # inches, which were not noted
    [_says("503")],                                     # the 405 of "P405" and 98
    [_says("2112")],                                    # a number of the page that was never noted
    [_sum(["98", "90"], "188"), _sum(["98", "90"], "188")],  # both are noted, but nobody asked to take the sizes apart
    [_says("198", "Dimensions: (100 x 98)mm")],         # a line that is on no page
], ids=["wrong sum", "a piece", "inches", "a model number", "never noted", "not asked", "no such line"])
def test_what_does_not_stand_in_both_sizes_is_no_sum(tmp_path, site, boards, ends):  # noqa: F811
    eng, _ = _eng(tmp_path, _turns(*ends, *ends[-1:] * 5))
    r = _go(eng, site, SAY, "/boards")
    eng.close()
    assert r.answer is None, r.answer


def test_two_ways_to_the_same_sum_settle_nothing(tmp_path, site, boards, monkeypatch):  # noqa: F811
    for name, line in (("ISO", "10 x 20"), ("P405", "20 x 30")):
        monkeypatch.setitem(fixture.EXTRA_PAGES, f"/b/{name}", (name, f"<h1>{name}</h1><p>{line}</p><a href=/boards>All boards</a>"))
    eng, actor = _eng(tmp_path, _turns(*[_says("40", "")] * 6, first="10 x 20", second="20 x 30"))
    r = _go(eng, site, SAY, "/boards")
    eng.close()
    assert r.answer is None and "10 x 20" in actor.seen[-1] and "20 x 30" in actor.seen[-1]


@pytest.mark.parametrize("first, second, wrong_sum", [
    ("98 mm", "10 cm", "108"),
    ("$10 million", "$500", "510"),
    ("1:30", "45 min", "75"),
    ("15%", "200", "215"),
], ids=["mm+cm", "million+plain", "hh:mm+min", "percent+count"])
def test_incompatible_units_or_scales_are_not_summed_by_stripping_units(tmp_path, site, monkeypatch, first, second, wrong_sum):  # noqa: F811
    """Single-number or duration facts rejected by choose.worked must not be summed by stripping units/scales/hours."""
    monkeypatch.setitem(fixture.EXTRA_PAGES, "/x/a", ("A", f"<h1>A</h1><p>Value: {first}</p><a href=/x>All</a>"))
    monkeypatch.setitem(fixture.EXTRA_PAGES, "/x/b", ("B", f"<h1>B</h1><p>Value: {second}</p><a href=/x>All</a>"))
    monkeypatch.setitem(fixture.EXTRA_PAGES, "/x", ("All", "<h1>All</h1><a href=/x/a>A</a> <a href=/x/b>B</a>"))
    link = lambda n: ("click", ("link", n), "")  # noqa: E731
    turns = [
        {"steps": [link("A")]},
        {"steps": [link("All")], "keep": [f"A = {first}"]},
        {"steps": [link("B")]},
        {"done": True, "answer": wrong_sum, "evidence": f"Value: {second}", "keep": [f"B = {second}"]},
        {"impossible": "x"},
        {"impossible": "x"},
    ]
    eng, _ = _eng(tmp_path, turns)
    try:
        r = _go(eng, site, "what is the total of A and B?", "/x")
    finally:
        eng.close()
    assert r.answer is None, f"accepted wrong unit-mismatched sum {wrong_sum!r} as {r.status!r} ({first!r} + {second!r})"


def test_two_different_pairs_with_same_numbers_are_not_unique(tmp_path, site, monkeypatch):  # noqa: F811
    """When two distinct pairs of noted facts yield the same (x, y) sum, dict key (x, y) collapses them and blames the wrong page."""
    for name, line in (("ISO", "PCB dimensions: (98 x 28)mm"), ("OLX", "PCB dimensions: (98 x 40)mm"), ("P405", "Dimensions: (100 x 90)mm")):
        monkeypatch.setitem(fixture.EXTRA_PAGES, f"/b/{name}", (name, f"<h1>{name}</h1><p>{line}</p><a href=/boards>All boards</a>"))
    monkeypatch.setitem(fixture.EXTRA_PAGES, "/boards", ("Boards", "<h1>All boards</h1><a href=/b/ISO>ISO</a> <a href=/b/OLX>OLX</a> <a href=/b/P405>P405</a>"))
    link = lambda n: ("click", ("link", n), "")  # noqa: E731
    turns = [
        {"steps": [link("ISO")]},
        {"steps": [link("All boards")], "keep": ["ISO = (98 x 28)mm"]},
        {"steps": [link("OLX")]},
        {"steps": [link("All boards")], "keep": ["OLX = (98 x 40)mm"]},
        {"steps": [link("P405")]},
        {"done": True, "answer": "198", "evidence": "Dimensions: (100 x 90)mm", "keep": ["P405 = (100 x 90)mm"]},
        {"impossible": "x"},
        {"impossible": "x"},
    ]
    eng, actor = _eng(tmp_path, turns)
    try:
        r = _go(eng, site, "how many mm are the longer sides of ISO and P405 together?", "/boards")
    finally:
        eng.close()
    assert r.answer is None, (
        f"accepted ambiguous sum {r.answer!r} despite two pairs (ISO+P405 and OLX+P405); "
        f"evidence urls={[e.url for e in r.evidence]}, second_look_noted_line={[x for x in actor.claim.splitlines() if "noted on" in x]}"
    )
