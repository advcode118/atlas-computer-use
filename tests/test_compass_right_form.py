"""Right answers of open models that were refused for their form, and runs that went to and fro between two pages."""
import pytest

from benchmarks.actions_v1 import fixture
from compass.act_runner import ActionRunner
from tests.test_compass_keep_facts import _both, _eng, _go, site  # noqa: F401

NUTS = "<h1>Nuts</h1><table><tr><th>Food<th>Fat<th>Energy<th>Selenium</tr><tr><td>Brazil nuts<td>67.8 g<td>702 kcal<td>225</tr><tr><td>Walnuts<td>65 g<td>690 kcal<td>5</tr></table>"
ROW = {"done": True, "answer": "Brazil nuts, 702 kcal", "evidence": "Brazil nuts 67.8 g 702 kcal 225"}


@pytest.mark.parametrize("faults, ok", [((), True), (("another food has more",) * 4, False)])
def test_several_facts_of_one_line_are_taken_after_a_second_look(tmp_path, site, monkeypatch, faults, ok):  # noqa: F811
    monkeypatch.setitem(fixture.EXTRA_PAGES, "/nuts", ("Nuts", NUTS))
    eng, actor = _eng(tmp_path, [ROW] * 4)
    actor.faults = faults
    r = _go(eng, site, "which nut has the most selenium, and how much energy has it?", "/nuts")
    assert (r.ok, r.answer) == ((True, ROW["answer"]) if ok else (False, None)) and (actor.checked == 1 if ok else "doubted" in r.reason), r.reason
    eng.close()


def test_a_fact_that_is_on_no_page_is_not_taken(tmp_path, site, monkeypatch):  # noqa: F811
    monkeypatch.setitem(fixture.EXTRA_PAGES, "/nuts", ("Nuts", NUTS))
    eng, actor = _eng(tmp_path, [{**ROW, "answer": "Brazil nuts, 720 kcal"}] * 2 + [{"impossible": "x"}])
    assert not _go(eng, site, "which nut has the most selenium, and how much energy has it?", "/nuts").ok and not actor.checked
    eng.close()


def _years(answer, more=()):
    return _both("Marie", "Irene", {"done": True, "answer": answer, "evidence": "Born: 1897", "keep": ["birth year of Irene = 1897", *more]})


@pytest.mark.parametrize("answer, ok", [("30", True), ("31", False)])
def test_a_difference_of_two_noted_facts_needs_no_other_form(tmp_path, site, answer, ok):  # noqa: F811
    eng, actor = _eng(tmp_path, [*_years(answer), {"impossible": "x"}])
    r = _go(eng, site, "how many years was Irene born after Marie?")
    assert r.ok == ok and not r.learned and bool(actor.checked) == ok and (not ok or r.answer == "30" and "the difference of 1897 and 1867" in actor.claim), r.reason
    eng.close()


def test_a_number_that_two_sums_give_is_not_guessed_at(tmp_path, site, monkeypatch):  # noqa: F811
    monkeypatch.setitem(fixture.EXTRA_PAGES, "/a", ("A", "<h1>A</h1><p>Low: 10</p><p>High: 20</p><p>Top: 30</p><a href=/b>Next</a>"))
    monkeypatch.setitem(fixture.EXTRA_PAGES, "/b", ("B", "<h1>B</h1><p>Nothing here</p>"))
    eng, actor = _eng(tmp_path, [{"steps": [("click", ("link", "Next"), "")], "keep": ["low = 10", "high = 20", "top = 30"]},
                                 {"done": True, "answer": "10", "evidence": "Nothing here"}, {"impossible": "x"}])
    assert not _go(eng, site, "how far apart are they?", "/a").ok and not actor.checked
    eng.close()


def test_pages_that_differ_in_the_query_keep_their_notes_and_the_remarks_are_shown(tmp_path, site, monkeypatch):  # noqa: F811
    monkeypatch.setitem(fixture.EXTRA_PAGES, "/light", ("Light", "<h1 id=c></h1><p id=d></p><script>const o=location.search.includes('Oslo');c.textContent=o?'Oslo':'Rome';d.textContent='Daylight: '+(o?'16:49':'14:07')</script>"))
    eng, actor = _eng(tmp_path, [{"steps": [("goto", None, f"{site.url}/light?c=Rome")], "keep": ["daylight in Oslo = 16:49"], "note": "Oslo has 16:49, now Rome"},
                                 {"done": True, "worked": "162", "how": "difference", "of": ["16:49", "14:07"], "evidence": "", "note": "done"}])
    r = _go(eng, site, "how many minutes longer is the daylight in Oslo than in Rome?", "/light?c=Oslo")
    assert r.answer == "162" and "- daylight in Oslo = 16:49" in actor.seen[1] and "- Oslo has 16:49, now Rome" in actor.seen[1] and "REMARKS" not in actor.seen[0] and "REMARKS" not in actor.claim, r.reason
    eng.close()


def test_the_second_look_sees_a_long_list_without_gaps(tmp_path, site, monkeypatch):  # noqa: F811
    rows = "".join(f"<tr><td>Bread number {i}<td>{900 if i == 300 else i % 90}</tr>" for i in range(500))
    monkeypatch.setitem(fixture.EXTRA_PAGES, "/bread", ("Bread", f"<h1>Bread</h1><table><tr><th>Food<th>Weight</tr>{rows}</table>"))
    eng, actor = _eng(tmp_path, [{"done": True, "answer": "89", "evidence": "Bread number 89 89"}])
    _go(eng, site, "what is the highest weight?", "/bread")
    assert "Bread number 300" not in actor.seen[0].replace("\t", " ") and "Bread number 300 900" in actor.claim.replace("\t", " ") and "further down)" not in actor.claim
    eng.close()


@pytest.mark.parametrize("said, text, facts", [
    ("50 ft", "Max Vehicle Length (ft.): 50", ["50"]), ("50 ft", "Site 50", []), ("50 ft", "Length (ft): 1,500", []), ("50 ft", "shift 50", []),
    ("50 ft", "Width (ft): 10, Weight (lbs): 50", []), ("50 in", "50 items in stock", []), ("50 ft", "Length (ft): 50.8", []),
    ("Stage 7: 28 km", "Stage 7\n15 km\nStage 8\n28 km", []), ("Solow, 1924", "Solow", []),
    ("12", "kidney failure due to hypertension (I12.0)", []), ("19", "N17-N19 Renal failure", []), ("12", "N17-N19: 12 codes", ["12"]), ("12", "Goals12", ["12"]), ("I12.0", "see (I12.0)", ["I12.0"])])
def test_what_of_a_note_stands_on_the_page(said, text, facts):
    assert [f for f, _ in ActionRunner._on_page(said, text)] == facts


def test_a_remark_about_the_page_in_front_is_not_shown_back(tmp_path, site, monkeypatch):  # noqa: F811
    monkeypatch.setitem(fixture.EXTRA_PAGES, "/long", ("Long", "<h1>Long</h1><button onclick=\"o.textContent='Done: 7'\">Go</button><p id=o></p>"))
    eng, actor = _eng(tmp_path, [{"steps": [("click", ("button", "Go"), "")], "note": "the panel is closed"}, {"done": True, "answer": "7", "evidence": "Done: 7"}])
    assert _go(eng, site, "press Go and give the number", "/long").answer == "7" and "the panel is closed" not in actor.seen[1]
    eng.close()


def test_lengths_noted_with_their_unit_make_a_sum(tmp_path, site, monkeypatch):  # noqa: F811
    for n, v in (("a", 50), ("b", 35)):
        monkeypatch.setitem(fixture.EXTRA_PAGES, f"/{n}", (n, f"<h1>Site {n}</h1><p>Max length (ft): {v}</p><a href=/b>Next</a>"))
    eng, _ = _eng(tmp_path, [{"steps": [("click", ("link", "Next"), "")], "keep": ["length of a = 50 ft"]},
                             {"done": True, "worked": "15", "how": "difference", "of": ["50 ft", "35"], "evidence": "", "keep": ["length of b = 35 ft"]}])
    r = _go(eng, site, "how many feet longer is a than b?", "/a")
    assert r.answer == "15", r.reason
    eng.close()


def test_a_note_about_a_code_the_page_does_not_show_is_not_taken(tmp_path, site, monkeypatch):  # noqa: F811
    """Seen live: "length of B177 = 30" noted on the page of another campground, and the difference was wrong and sure."""
    monkeypatch.setitem(fixture.EXTRA_PAGES, "/hill", ("Hill", "<h1>Hill camp</h1><p>Most sites take 30 feet</p><a href=/r>Site R063</a>"))
    monkeypatch.setitem(fixture.EXTRA_PAGES, "/r", ("R063", "<h1>Site R063</h1><p>Max length: 20</p>"))
    eng, actor = _eng(tmp_path, [{"steps": [("click", ("link", "Site R063"), "")], "keep": ["max length of B177 = 30"]},
                                 {"done": True, "worked": "10", "how": "difference", "of": ["30", "20"], "evidence": "", "keep": ["max length of R063 = 20"]}, {"impossible": "x"}])
    r = _go(eng, site, "by how much do the maximum lengths of B177 and R063 differ?", "/hill")
    assert not r.ok and "B177 = 30" not in actor.seen[1].split("NOT NOTED")[0], r.answer
    eng.close()


CITY = "<h1>Scores</h1><table><tr><th>City<th>Score</tr><tr><td>Rome, Italy<td>1372</tr></table>"


@pytest.mark.parametrize("page, answer, evidence, told", [
    (CITY, "Rome, Italy", "Rome, Italy 1372", "stands under"), (NUTS, "Brazil nuts, 690 kcal", ROW["evidence"], "not in the evidence"),
    ("<h1>Light</h1><p>Ushuaia: 56.8%</p>", "USH, 56", "Ushuaia: 56.8%", "not in the evidence"), ("<h1>Yes and</h1><p>No</p>", "Yes and No", "", "no evidence")])
def test_only_facts_of_the_line_given_are_taken_apart(tmp_path, site, monkeypatch, page, answer, evidence, told):  # noqa: F811
    monkeypatch.setitem(fixture.EXTRA_PAGES, "/p", ("P", page))
    eng, actor = _eng(tmp_path, [{"done": True, "answer": answer, "evidence": evidence}, {"impossible": "x"}])
    assert not _go(eng, site, "what is the score?", "/p").ok and told in actor.seen[1] and not actor.checked
    eng.close()


def test_a_sum_with_a_noted_fact_is_no_route(tmp_path, site, monkeypatch):  # noqa: F811
    """The noted 1867 stands on the last page too, as something else: a repeat would take it from there."""
    monkeypatch.setitem(fixture.EXTRA_PAGES, "/m", ("M", "<h1>Marie</h1><p>Born: 1867</p><a href=/i>Irene</a>"))
    monkeypatch.setitem(fixture.EXTRA_PAGES, "/i", ("I", "<h1>Irene</h1><p>Born: 1897</p><p>Marie citation: 1867</p>"))
    for done in ({"answer": "30"}, {"worked": "30", "how": "difference", "of": ["1897", "1867"]}):
        eng, _ = _eng(tmp_path / str(len(done)), [{"steps": [("click", ("link", "Irene"), "")], "keep": ["birth year of Marie = 1867"]},
                                                 {"done": True, "evidence": "Born: 1897", "keep": ["birth year of Irene = 1897"], **done}])
        r = _go(eng, site, "how many years was Irene born after Marie?", "/m")
        assert r.answer == "30" and not r.learned, r.reason
        eng.close()


def test_feet_are_not_taken_from_kilograms(tmp_path, site, monkeypatch):  # noqa: F811
    monkeypatch.setitem(fixture.EXTRA_PAGES, "/a", ("A", "<h1>A</h1><p>Max length (ft): 50</p><a href=/b>Next</a>"))
    monkeypatch.setitem(fixture.EXTRA_PAGES, "/b", ("B", "<h1>B</h1><p>Max weight (kg): 35</p>"))
    eng, actor = _eng(tmp_path, [{"steps": [("click", ("link", "Next"), "")], "keep": ["max of A = 50 ft"]},
                                 {"done": True, "answer": "15", "evidence": "", "keep": ["max of B = 35 kg"]}, {"impossible": "x"}])
    assert not _go(eng, site, "by how much do they differ?", "/a").ok and not actor.checked
    eng.close()


@pytest.mark.parametrize("looked_into", [False, True])
@pytest.mark.parametrize("answer, ok", [("245", True), ("244", False)])
def test_days_between_two_lines_of_a_bill(tmp_path, site, monkeypatch, looked_into, answer, ok):  # noqa: F811
    """Each page has the date of the first reading twice, and the line that is given is not the one that was noted."""
    days = {"203": ("Wednesday, October 17, 2007", "Thursday, April 17, 2008"), "207": ("Wednesday, October 17, 2007", "Wednesday, June 18, 2008")}
    monkeypatch.setitem(fixture.EXTRA_PAGES, "/bills", ("Bills", "<h1>Bills</h1>" + "".join(f"<p><a href=/b{n}>S-{n}</a></p>" for n in days)))
    for n, (first, last) in days.items():
        monkeypatch.setitem(fixture.EXTRA_PAGES, f"/b{n}", (f"S-{n}", f"<h1>S-{n}</h1><p>This bill received royal assent on {last}</p><h3>First reading</h3><p>Completed on {first}</p>"
                                                           f"<p>Introduction and first reading, {first}</p><p><a href=/bills>Bills</a></p>"))
    turns = [{"steps": [("peek", None, ("link", f"S-{n}")) for n in days]}] if looked_into else [t for n, (first, last) in days.items() for t in (
        {"steps": [("click", ("link", f"S-{n}"), "")]}, {"steps": [("click", ("link", "Bills"), "")], "keep": [f"S-{n} first reading = {first}", f"S-{n} royal assent = {last}"]})]
    end = {"done": True, "answer": answer, "evidence": f"Introduction and first reading, {days['207'][0]}\nThis bill received royal assent on {days['207'][1]}"}
    eng, actor = _eng(tmp_path, [*turns, end, {"impossible": "x"}])
    r = _go(eng, site, "which bill took the longest from first reading to royal assent, in days?", "/bills")
    assert (r.answer, r.learned) == (answer if ok else None, False), (r.reason, actor.seen[-1][-1500:])
    eng.close()


def test_counts_that_only_parts_of_codes_match_make_no_sum(tmp_path, site, monkeypatch):  # noqa: F811
    for n, see in (("h25", "see also (H20.0)"), ("n17", "see also (I12.0)")):
        monkeypatch.setitem(fixture.EXTRA_PAGES, f"/{n}", (n, f"<h1>{n}</h1><p>{see}</p><p><a href=/n17>next</a></p>"))
    eng, actor = _eng(tmp_path, [{"steps": [("click", ("link", "next"), "")], "keep": ["codes of h25 = 20"]},
                                 {"done": True, "answer": "32", "evidence": "", "keep": ["codes of n17 = 12"]}, {"impossible": "x"}])
    assert not _go(eng, site, "how many codes do h25 and n17 have in total?", "/h25").ok and not actor.checked
    eng.close()
