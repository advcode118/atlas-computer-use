"""The sum of two medal tables on two pages: the model had it right and Compass refused it, for a wrong name of the sum, for a note
with its line in brackets, or because two pairs of noted numbers add up to it."""
import pytest

from benchmarks.actions_v1 import fixture
from compass import choose
from compass.act_runner import ActionRunner
from tests.test_compass_keep_facts import _eng, _go, site  # noqa: F401

HEAD = "<table><tr><th>Rank<th>Country<th>Code<th class=Gold><th class=Silver><th class=Bronze><th>Total</tr>"


def _table(*rows):
    return HEAD + "".join("<tr>" + "".join(f"<td>{c}" for c in r.split("|")) + "</tr>" for r in rows) + "</table>"


RIO = _table("1|China|CHN|107|81|51|239", "2|United States|USA|14|44|39|97", "9|Italy|ITA|10|14|15|39", "11|Poland|POL|9|18|12|39", "35|Ireland|IRL|3|1|1|5")
SOCHI = _table("1|Russia|RUS|30|27|22|79", "4|Ukraine|UKR|6|9|12|27", "5|Austria|AUT|2|5|4|11")
ASK = "what is the sum of the second-highest Silver counts of Rio and Sochi?"
NEXT = {"steps": [("click", ("link", "Sochi"), "")], "keep": ["Rio silver USA = 44", "Rio silver ITA = 14", "Rio silver CHN = 81", "Rio silver POL = 18"]}
LINE = "4 Ukraine UKR 6 9 12 27"


@pytest.fixture
def games(monkeypatch):
    monkeypatch.setitem(fixture.EXTRA_PAGES, "/rio", ("Rio", f"<h1>Rio</h1>{RIO}<a href=/sochi>Sochi</a>"))
    monkeypatch.setitem(fixture.EXTRA_PAGES, "/sochi", ("Sochi", f"<h1>Sochi</h1>{SOCHI}"))


def _run(tmp_path, site, *turns):  # noqa: F811
    eng, actor = _eng(tmp_path, [NEXT, *turns, {"impossible": "x"}])
    r = _go(eng, site, ASK, "/rio")
    eng.close()
    return r, actor


def test_the_refusal_says_which_sum_it_is():
    with pytest.raises(ValueError, match='their total is: .*`how` must be "total"'):
        choose.worked("difference", ["39", "9"], "48")
    with pytest.raises(ValueError, match='their difference is: .*`how` must be "difference"'):
        choose.worked("total", ["39", "9"], "30")
    with pytest.raises(ValueError, match="is not 47$"):
        choose.worked("difference", ["39", "9"], "47")
    with pytest.raises(ValueError, match="give 43 first"):
        choose.worked("difference", ["35", "43"], "8")


def test_a_sum_under_the_wrong_name_is_told_and_then_taken(tmp_path, site, games):  # noqa: F811
    done = {"done": True, "worked": "53", "of": ["44", "9"], "evidence": "", "keep": ["Sochi silver UKR = 9"]}
    r, actor = _run(tmp_path, site, {**done, "how": "difference"}, {**done, "how": "total"})
    assert r.answer == "53" and 'their total is' in actor.seen[-1], r.reason


@pytest.mark.parametrize("note", ["Sochi second silver = 9 (UKR 6 9 12 27)", f"Sochi second silver = 9 (line: {LINE})"])
def test_a_note_with_its_line_in_brackets_is_taken(tmp_path, site, games, note):  # noqa: F811
    r, actor = _run(tmp_path, site, {"done": True, "answer": "53", "evidence": LINE, "keep": [note]})
    assert r.answer == "53" and actor.checked == 1 and not r.learned, r.reason


@pytest.mark.parametrize("note", ["9 (UKR 6 8 12 27)", "8 (UKR 6 9 12 27)", "9 (KR 6 9 12 27)", "9 (9)", "9 (6 9 12)", "UKR 9 (in all)"])
def test_a_line_that_the_page_does_not_have_proves_no_note(note):
    text = f"1 Russia RUS 30 27 22 79\n{LINE}\n5 Other OTH 6 9 12 30"
    assert ActionRunner._with_its_line(note, text) is None


def test_of_two_sums_the_one_with_the_quoted_line_is_meant(tmp_path, site, games):  # noqa: F811
    """44 + 9 and 14 + 39 are both 53."""
    extra = "Rio silver ITA in all = 39"
    last = {"done": True, "answer": "53", "keep": ["Sochi silver UKR = 9"]}
    turns = [{**NEXT, "keep": [*NEXT["keep"], extra]}]
    for evidence, ok in ((LINE, True), ("5 Austria AUT 2 5 4 11", False)):
        eng, actor = _eng(tmp_path / str(ok), [*turns, {**last, "evidence": evidence}, {"impossible": "x"}])
        r = _go(eng, site, ASK, "/rio")
        eng.close()
        assert (r.answer == "53", bool(actor.checked), r.learned) == (ok, ok, False), r.reason


def test_a_note_is_shown_with_the_line_of_its_own_name(tmp_path, site, games):  # noqa: F811
    notes = ["Rio silver USA = 44", "Rio silver ITA = 14", "Rio second silver = 39"]
    eng, actor = _eng(tmp_path, [{**NEXT, "keep": notes}, {"impossible": "x"}])
    _go(eng, site, ASK, "/rio")
    eng.close()
    seen = actor.seen[1]
    assert "ITA = 14 (the line there: 9 Italy ITA 10 14 15 39)" in seen  # not the line of the 14 gold medals of the USA
    assert "Rio second silver = 39 (in several lines there)" in seen, seen[-900:]
