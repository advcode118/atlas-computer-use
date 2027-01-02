"""Right answers of an open model that were refused: numbers added up that stand several in a line, a file that came after the
whole page it was on, a menu that opened slowly, and words that a closed list says first."""
from __future__ import annotations

import pytest

from benchmarks.actions_v1 import fixture
from tests.test_compass_files import html, site as files  # noqa: F401
from tests.test_compass_keep_facts import _eng, _go, site  # noqa: F401

pytestmark = pytest.mark.filterwarnings("ignore")
ARG, ENG = "ARG - ENG 2:1 (0:0)", "ENG - CAM 3:2 (1:0, 2:2, 3:2)"
SAY = "how many goals were scored in the best quarter-final of 1986 and the best one of 1990 together?"


@pytest.fixture
def cups(monkeypatch):
    for year, lines in ((1986, [ARG, "FRA - BRA 1:1 (1:1) p 4-3"]), (1990, ["ITA - IRL 1:0 (1:0)", ENG])):
        monkeypatch.setitem(fixture.EXTRA_PAGES, f"/c/{year}", (str(year), f"<h1>World Cup {year}</h1><pre>{chr(10).join(lines)}</pre><a href=/cups>All cups</a>"))
    monkeypatch.setitem(fixture.EXTRA_PAGES, "/cups", ("Cups", "<h1>All cups</h1><a href=/c/1986>1986</a> <a href=/c/1990>1990</a>"))


def _turns(*ends):
    link = lambda n: ("click", ("link", n), "")  # noqa: E731
    return [{"steps": [link("1986")]}, {"steps": [link("All cups")], "keep": [f"best of 1986 = {ARG}"]}, {"steps": [link("1990")]}, *ends]


def _sum(of, worked="8", evidence=f"{ARG}\n{ENG}"):
    return {"done": True, "worked": worked, "how": "total", "of": of, "evidence": evidence}


def test_the_goals_of_two_matches_are_added_up(tmp_path, site, cups):  # noqa: F811
    eng, actor = _eng(tmp_path, _turns(_sum([ARG, ENG]), _sum(["2", "1", "3", "2"])))
    r = _go(eng, site, SAY, "/cups")
    assert r.answer == "8" and not r.learned and actor.checked, r.reason
    assert "each single number that is added as an item of its own" in actor.seen[4] and "the total of 2 and 1 and 3 and 2" in actor.claim and ARG in actor.claim
    eng.close()


def test_the_lines_may_come_in_any_order_and_count_once(tmp_path, site):  # noqa: F811
    from types import SimpleNamespace

    from compass.act_runner import ActionRunner
    tab = SimpleNamespace(noted=[{"url": "u1", "line": ARG}, {"url": "u1", "line": "Profit: -50, Bonus: 100, Plane B52"}])
    gives = lambda of, *lines: ActionRunner._numbers_of_lines(tab, {"table": {"rows": [of]}, "evidence": "\n".join(lines)}, "u2", ENG)  # noqa: E731
    assert gives(["3", "2", "2", "1"], ENG, ARG) == [("u2", ENG), ("u1", ARG)]
    assert not gives(["2", "1", "2", "1"], ARG, ARG.lower()) and not gives(["50", "100"], "Profit: -50, Bonus: 100, Plane B52") and not gives(["100", "52"], "Profit: -50, Bonus: 100, Plane B52")


def test_a_total_of_one_row_is_still_a_route(tmp_path, site, monkeypatch):  # noqa: F811
    monkeypatch.setitem(fixture.EXTRA_PAGES, "/stock", ("Stock", "<table><tr><th>Thing<th>Left<th>Right</tr><tr><td>Widget<td>10<td>20</tr></table>"))
    eng, _ = _eng(tmp_path, [_sum(["10", "20"], "30", "Widget 10 20")])
    r = _go(eng, site, "how many widgets are there, left and right together?", "/stock")
    assert r.answer == "30" and r.learned, r.reason
    eng.close()


@pytest.mark.parametrize("note", ["1986 ARG - ENG = 2:1 (0:0)", f"best of 1986 = {ARG} = 3 goals"])
def test_a_noted_line_is_known_by_its_value_and_with_a_remark(tmp_path, site, cups, note):  # noqa: F811
    turns = _turns(_sum([ARG, ENG]), _sum(["2", "1", "3", "2"]))
    turns[1]["keep"] = [note]
    eng, actor = _eng(tmp_path, turns)
    r = _go(eng, site, SAY, "/cups")
    assert r.answer == "8" and "not on the page" not in actor.seen[4] and "an item of its own" in actor.seen[4], actor.seen[4][-600:]
    eng.close()


@pytest.mark.parametrize("end", [
    _sum(["2", "1", "3", "4"], "10"),                                # no 4 in either line
    _sum(["2", "1", "3", "2"], "9"),                                 # does not add up
    _sum(["2", "1", "3", "2"], evidence="ARG - ENG 2:1\nENG - CAM 3:2, 5 goals"),  # no such line: only then a sum of any numbers of the page
])
def test_numbers_that_do_not_stand_in_the_lines_are_no_sum(tmp_path, site, cups, end):  # noqa: F811
    eng, _ = _eng(tmp_path, _turns(*[end] * 6))
    r = _go(eng, site, SAY, "/cups")
    assert not r.ok or r.answer == "8" and "5 goals" in end["evidence"] and not r.learned, (r.answer, r.reason)
    eng.close()


def test_a_file_just_fetched_comes_before_the_page(tmp_path, files):  # noqa: F811
    url = files["url"]
    files["/times"] = html("<p>About our trains</p>" * 400 + "<a href='/times.csv' download>Timetable</a><a href=/more>More</a>")
    files["/more"] = html("<p>Something else</p>" * 400)
    files["/times.csv"] = ("text/csv", ("train,leaves\n" + "\n".join(f"{i},{i % 12}:0{i % 9}" for i in range(100, 200)) + "\n").encode())
    eng, actor = _eng(tmp_path, [{"steps": [("click", ("link", "Timetable"), "")]}, {"steps": [("click", ("link", "More"), "")]},
                                 {"steps": [("goto", None, f"{url}/times")]}, {"impossible": "x"}])
    eng.act(f"On {url}/times open the timetable and say when the first one leaves", f"{url}/times", fallback=False)
    assert "File | 199,7:01" in actor.seen[1] and "File | 100," in actor.seen[2] and "File | 110," not in actor.seen[2].partition("Something else")[0]
    eng.close()


def test_the_newest_file_comes_first(tmp_path, files):  # noqa: F811
    url = files["url"]
    files["/both"] = html("<p>About us</p>" * 900 + "<a href='/big.csv' download>Big</a> <a href='/small.csv' download>Small</a>")
    files["/big.csv"], files["/small.csv"] = ("text/csv", b"big,line\n" * 2000), ("text/csv", b"Trains,417\n")
    eng, actor = _eng(tmp_path, [{"steps": [("click", ("link", "Big"), "")]}, {"steps": [("click", ("link", "Small"), "")]}, {"impossible": "x"}, {"impossible": "x"}])
    eng.act(f"On {url}/both open both lists and say how many trains there are", f"{url}/both", fallback=False)
    text = actor.seen[2].partition("PAGE TEXT:")[2]
    assert "File | big,line" in actor.seen[1] and text.index("File | Trains,417") < 300
    eng.close()


def test_a_menu_that_is_still_moving_is_clicked_all_the_same(tmp_path, site, monkeypatch):  # noqa: F811
    """Its link leads nowhere ("#") but it is in plain sight."""
    monkeypatch.setitem(fixture.EXTRA_PAGES, "/menu", ("Menu", "<style>@keyframes m{to{margin-left:300px}}#a{display:inline-block;animation:m 2.2s linear}</style><h1>Menu</h1>"
                        "<a id=a href='#' onclick=\"o.textContent='Reactors: 417';return false\">Statistics</a><p id=o></p>"))
    eng, _ = _eng(tmp_path, [{"steps": [("click", ("link", "Statistics"), "")]}, {"done": True, "answer": "417", "evidence": "Reactors: 417"}])
    r = _go(eng, site, "how many reactors are there?", "/menu")
    assert r.answer == "417" and not any(x.get("error") for x in r.metadata["trace"]["steps"]), r.reason
    eng.close()


def test_a_scroll_goes_to_the_words_that_can_be_seen(tmp_path, site, monkeypatch):  # noqa: F811
    monkeypatch.setitem(fixture.EXTRA_PAGES, "/stops", ("Stops", "<h1>Stops</h1><ul style=display:none><li>Palo Alto</li></ul>" + "<p>Another stop</p>" * 300 + "<p>Palo Alto 7:59a</p>"))
    eng, _ = _eng(tmp_path, [{"steps": [("scroll", None, "Palo Alto")]}, {"done": True, "answer": "7:59a", "evidence": "Palo Alto 7:59a"}])
    r = _go(eng, site, "when is the train in Palo Alto?", "/stops")
    assert r.answer == "7:59a" and not any(x.get("error") for x in r.metadata["trace"]["steps"]), r.metadata["trace"]["steps"]
    eng.close()


def test_an_address_with_a_section_is_read_from_there(tmp_path, site, monkeypatch):  # noqa: F811
    lines = "\n".join(f"Line {i} of the match report" for i in range(900))
    monkeypatch.setitem(fixture.EXTRA_PAGES, "/cup", ("Cup", f"<pre>{lines}\n<a name=quarter></a>Round of eight\n{ENG}\n{lines}</pre>"))
    eng, actor = _eng(tmp_path, [{"steps": [("goto", None, f"{site.url}/cup#quarter")]}, {"done": True, "answer": "3:2", "evidence": ENG}])
    r = _go(eng, site, "what was the score in the round of eight that was not a draw?", "/cups2")
    assert r.answer == "3:2" and ENG in actor.seen[1], r.reason
    eng.close()


def test_a_remark_of_its_own_is_never_noted(tmp_path, site, cups):  # noqa: F811
    turns = _turns({"done": True, "answer": "3 goals", "evidence": ARG}, {"impossible": "x"}, {"impossible": "x"})
    turns[1]["keep"] = [f"best of 1986 = {ARG} = 3 goals"]
    eng, actor = _eng(tmp_path, turns)
    assert not _go(eng, site, "how many goals did the best quarter-final of 1986 have?", "/cups").ok and f"best of 1986 = {ARG}\n" in actor.seen[2] + "\n"
    eng.close()


def test_after_a_click_the_section_gives_way_to_the_screen(tmp_path, site, monkeypatch):  # noqa: F811
    lines = "".join(f"<p>Line {i} of the report</p>" for i in range(500))
    monkeypatch.setitem(fixture.EXTRA_PAGES, "/sec", ("Sec", f"{lines}<button onclick=\"o.textContent='Pages in all: 777'\">Count</button><p id=o></p>{lines}<h2 id=end>The very end</h2>{lines}"))
    eng, actor = _eng(tmp_path, [{"steps": [("goto", None, f"{site.url}/sec#end")]}, {"steps": [("click", ("button", "Count"), "")]}, {"done": True, "answer": "777", "evidence": "Pages in all: 777"}])
    r = _go(eng, site, "what does the counter say?", "/cups3")
    assert r.answer == "777" and "The very end" in actor.seen[1] and "777" in actor.seen[2], r.reason
    eng.close()


def test_ever_other_guesses_end_the_run_as_before(tmp_path, site, cups):  # noqa: F811
    eng, actor = _eng(tmp_path, [{"done": True, "answer": str(n), "evidence": f"Goals: {n}"} for n in range(60, 80)])
    r = _go(eng, site, "how many goals were there?", "/cups")
    assert not r.ok and len(actor.seen) <= 5, len(actor.seen)
    eng.close()


@pytest.mark.parametrize("now", ["as it was", "changed"])
def test_a_fact_of_an_earlier_page_is_looked_up_there_again(tmp_path, site, cups, monkeypatch, now):  # noqa: F811
    """The answer was noted, and the run stands on another page: it goes back by itself, and only what that page says now counts."""
    link = lambda n: ("click", ("link", n), "")  # noqa: E731
    line = "FRA - BRA 1:1 (1:1) p 4-3"
    eng, actor = _eng(tmp_path, [{"steps": [link("1986")]}, {"steps": [link("All cups")], "keep": ["penalties of 1986 = 4-3"]}, {"steps": [link("1990")]},
                                 {"done": True, "answer": "4-3", "evidence": line}, {"impossible": "x"}, {"impossible": "x"}])
    if now == "changed":
        was, calls = type(actor).__call__, []

        def call(self, **kw):
            calls.append(1)
            if len(calls) == 4:
                monkeypatch.setitem(fixture.EXTRA_PAGES, "/c/1986", ("1986", "<h1>World Cup 1986</h1><pre>FRA - BRA 1:1 (1:1) p 5-3</pre>"))
            return was(self, **kw)
        monkeypatch.setattr(type(actor), "__call__", call)
    r = _go(eng, site, "which quarter-final of 1986 and 1990 went to penalties, and how did they end?", "/cups")
    if now == "changed":
        assert not r.ok, r.answer
    else:
        assert r.answer == "4-3" and not r.learned and actor.checked and len(actor.seen) == 4, r.reason
    eng.close()


def test_an_answer_found_by_going_back_counts_only_after_a_second_look(tmp_path, site, cups, monkeypatch):  # noqa: F811
    link = lambda n: ("click", ("link", n), "")  # noqa: E731
    eng, _ = _eng(tmp_path, [{"steps": [link("1986")]}, {"steps": [link("All cups")], "keep": ["penalties of 1986 = 4-3"]}, {"steps": [link("1990")]},
                             {"done": True, "answer": "4-3", "evidence": "FRA - BRA 1:1 (1:1) p 4-3"}, {"impossible": "x"}, {"impossible": "x"}])
    monkeypatch.setattr("compass.act_runner.CHECK_S", 10_000)  # there is no time for it
    assert not _go(eng, site, "which quarter-final of 1986 and 1990 went to penalties, and how did they end?", "/cups").ok
    eng.close()


def test_going_back_still_needs_a_second_look_on_a_repeat_turn(tmp_path, site, cups, monkeypatch):  # noqa: F811
    link = lambda n: ("click", ("link", n), "")  # noqa: E731
    done = {"done": True, "answer": "4-3", "evidence": "FRA - BRA 1:1 (1:1) p 4-3"}
    eng, actor = _eng(tmp_path, [{"steps": [link("1986")]}, {"steps": [link("All cups")], "keep": ["penalties of 1986 = 4-3"]}, {"steps": [link("1990")]},
                                 done, done, {"impossible": "x"}, {"impossible": "x"}])
    monkeypatch.setattr("compass.act_runner.CHECK_S", 10_000)
    r = _go(eng, site, "which quarter-final of 1986 and 1990 went to penalties, and how did they end?", "/cups")
    assert not r.ok and actor.checked == 0, (r.ok, r.answer, actor.checked)
    monkeypatch.setattr("compass.act_runner.CHECK_S", 12.0)
    actor.turns, actor.faults = [{"impossible": "x"}] * 2, ("wrong",)
    r2 = _go(eng, site, "which quarter-final of 1986 and 1990 went to penalties, and how did they end?", "/cups")
    assert not r2.ok, (r2.answer, r2.source)
    eng.close()


@pytest.mark.parametrize("case", ["prior_action", "link_sends", "other_evidence"])
def test_going_back_is_skipped_after_prior_action_or_other_evidence(tmp_path, site, monkeypatch, case):  # noqa: F811
    if case == "prior_action":
        html = ("<h1>Archive</h1><div id=yr>Year: 2022</div><div id=win>Winner: Argentina</div>"
                "<button onclick=\"yr.textContent='Year: 1986';win.textContent='Winner: Argentina'\">Show 1986</button><a href=/other>Other</a>")
        monkeypatch.setitem(fixture.EXTRA_PAGES, "/arch", ("Archive", html))
        monkeypatch.setitem(fixture.EXTRA_PAGES, "/other", ("Other", "<h1>Other</h1><p>Nothing here</p>"))
        turns = [{"steps": [("click", ("button", "Show 1986"), "")]}, {"steps": [("click", ("link", "Other"), "")], "keep": ["winner of 1986 = Argentina"]},
                 {"done": True, "answer": "Argentina", "evidence": "Winner: Argentina"}, {"impossible": "x"}]
        path, ask = "/arch", "who won in 1986?"
    else:
        click_send = " onclick=\"event.preventDefault();fetch('/api/save',{method:'POST',body:'x'}).then(()=>location='/p2')\"" if case == "link_sends" else ""
        monkeypatch.setitem(fixture.EXTRA_PAGES, "/p1", ("P1", f"<h1>Page 1</h1><p>Items: 12</p><a href=/p2{click_send}>Page 2</a>"))
        monkeypatch.setitem(fixture.EXTRA_PAGES, "/p2", ("P2", "<h1>Page 2</h1><p>Comments: 5</p>"))
        ev = "Items: 12" if case == "link_sends" else "Comments: 12"
        turns = [{"steps": [("click", ("link", "Page 2"), "")], "keep": ["items on p1 = 12"]},
                 {"done": True, "answer": "12", "evidence": ev}, {"impossible": "x"}]
        path, ask = "/p1", "how many comments are on Page 2?"
    eng, _ = _eng(tmp_path, turns)
    assert not _go(eng, site, ask, path).ok
    eng.close()
