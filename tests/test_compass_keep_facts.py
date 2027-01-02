"""Facts an open model notes beside its turns, answers taken from the wrong column, and a page that crashes."""
from __future__ import annotations

import pytest

from benchmarks.actions_v1 import fixture
from compass import Compass
from compass.act_runner import OPEN_TURNS, ActionRunner
from tests.test_compass_actions import Actor

pytestmark = pytest.mark.filterwarnings("ignore")
OPEN = "deepseek-ai/DeepSeek-V4.1-Flash-1214"
BORN = {"Marie": ("1867", "Physics 1903"), "Irene": ("1897", "Chemistry 1935"), "Niels": ("1885", "Physics 1922"), "Aage": ("1922", "Physics 1975")}
TABLE = """<h1>Results 2019</h1><table><tr><th>Date</th><th>Name</th><th>Part.</th><th>Str.</th><th>Final</th></tr>
<tr><td>6 May</td><td>Rome</td><td>28.3%</td><td>1372</td><td>Nadal</td></tr><tr><td>13 May</td><td>Paris</td><td>61.0%</td><td>2411</td><td>Thiem</td></tr></table>"""


class Notes(Actor):
    """An ``Actor`` whose turns may also carry ``keep``. ``faults``: what the second look says, in turn."""
    faults: tuple[str, ...] = ()
    checked = 0

    def __call__(self, **kw):
        if kw.get("tag") == "act_check":
            self.checked += 1
            fault, self.faults = (self.faults[0], self.faults[1:]) if self.faults else ("", ())
            self.claim = kw["messages"][-1]["content"]
            return {"json": {"check": "", "fault": fault}, "text": "", "usd": 0.0, "attempts": 0}
        keep = self.turns[0].get("keep", []) if self.turns and kw.get("tag") not in ("act_read", "act_route") else []
        reply = super().__call__(**kw)
        if "then" in (reply["json"] or {}):
            reply["json"]["keep"] = keep
        return reply


@pytest.fixture
def site(monkeypatch):
    for name, (year, prize) in BORN.items():
        monkeypatch.setitem(fixture.EXTRA_PAGES, f"/w/{name.lower()}", (name, f"<h1>{name}</h1><p>Born: {year}</p><p>Prize: {prize}</p><a href=/people>All people</a>"))
    monkeypatch.setitem(fixture.EXTRA_PAGES, "/people", ("People", "<h1>All people</h1>" + " ".join(f"<a href=/w/{n.lower()}>{n}</a>" for n in BORN)))
    monkeypatch.setitem(fixture.EXTRA_PAGES, "/results", ("Results", TABLE))
    fx = fixture.ShopFixture()
    yield fx
    fx.close()


def _eng(tmp_path, turns, model=OPEN):
    return Compass(db_path=tmp_path / "c.sqlite", complete=(actor := Notes(turns)), model=model), actor


def _go(eng, site, say, path="/people"):
    return eng.act(f"On {site.url}{path} {say}", f"{site.url}{path}", commit_approved=True, fallback=False)


def _both(a, b, end):
    return [{"steps": [("click", ("link", a), "")], "params": {"first": a, "second": b}},
            {"steps": [("click", ("link", "All people"), "")], "keep": [f"birth year of {a} = {BORN[a][0]}", f"prize of {a} = {BORN[a][1]}", f"height of {a} = 1.60 m"]},
            {"steps": [("click", ("link", b), "")]}, end]


def test_noted_facts_are_shown_again_and_make_no_route(tmp_path, site):
    eng, actor = _eng(tmp_path, _both("Marie", "Irene", {"done": True, "table": {"names": ["name", "born"], "rows": [["Marie", "1867"], ["Irene", "1897"]]}}))
    r = _go(eng, site, "list the birth years of Marie and Irene")
    assert r.answer == "Marie, 1867\nIrene, 1897" and not r.learned, r.metadata
    assert [(e.url.rsplit("/", 1)[1], "1867" in e.snippet, "1897" in e.snippet) for e in r.evidence] == [("marie", True, False), ("irene", False, True)]
    assert "- birth year of Marie = 1867" in actor.seen[-1] and "1.60 m" not in actor.seen[-1].split("NOTED ON THE WAY")[1]  # that is on no page
    eng.close()


def test_an_answer_that_needs_no_note_is_a_route(tmp_path, site):
    eng, actor = _eng(tmp_path, [{"steps": [("click", ("link", "Irene"), "")], "keep": ["heading = All people"], "params": {"person": "Irene"}},
                                 {"done": True, "answer": "1897", "evidence": "Born: 1897"}])
    for calls in (3, 0):
        r = _go(eng, site, "open Irene and give the birth year of Irene")
        assert (r.answer, r.model_calls) == ("1897", calls), r.metadata
    assert "- heading = All people" in actor.seen[-1]
    eng.close()


@pytest.mark.parametrize("insists, answer", [(True, "30"), (False, None)])
def test_how_far_apart_is_told_once(tmp_path, site, insists, answer):
    end = {"done": True, "worked": "30", "how": "difference", "of": ["1867", "1897"], "evidence": ""}
    eng, actor = _eng(tmp_path, _both("Marie", "Irene", end) + [end if insists else {"impossible": "x"}])
    assert _go(eng, site, "how many years lie between the births of Marie and Irene?").answer == answer and "it is -30; if the task asks how far apart they are, give 1897 first" in actor.seen[-1]
    eng.close()


@pytest.mark.parametrize("said, answer", [("245", "245"), ("244", None)])
def test_how_many_days_apart_is_told_once_too(tmp_path, site, monkeypatch, said, answer):
    monkeypatch.setitem(fixture.EXTRA_PAGES, "/bill", ("S-207", "<h1>S-207</h1><p>First reading, Wednesday, October 17, 2007</p><p>Royal assent on Wednesday, June 18, 2008</p>"))
    end = {"done": True, "worked": said, "how": "difference", "of": ["Wednesday, October 17, 2007", "Wednesday, June 18, 2008"], "evidence": ""}
    eng, actor = _eng(tmp_path, [end, end, {"impossible": "x"}])
    r = _go(eng, site, "how many days did S-207 take from first reading to royal assent?", "/bill")
    assert r.answer == answer and "it is -245 days; if the task asks how far apart they are, give Wednesday, June 18, 2008 first" in actor.seen[1], r.metadata
    eng.close()


def test_an_answer_from_two_lines_given_as_one_is_told_how(tmp_path, site, monkeypatch):
    monkeypatch.setitem(fixture.EXTRA_PAGES, "/bill", ("S-207", "<h1>S-207</h1><p>First reading, Wednesday, October 17, 2007</p><p>Status: law</p><p>Royal assent on Wednesday, June 18, 2008</p>"))
    eng, actor = _eng(tmp_path, [{"done": True, "answer": "244", "evidence": "First reading, Wednesday, October 17, 2007\nRoyal assent on Wednesday, June 18, 2008"}, {"impossible": "x"}, {"impossible": "x"}])
    assert not _go(eng, site, "how many days did S-207 take from first reading to royal assent?", "/bill").ok and "for a difference or total `worked`" in actor.seen[1]
    eng.close()


def _noted(answer, of):
    return {"done": True, "answer": answer, "evidence": f"birth year of {of} = {answer}"}


def test_an_answer_noted_on_an_earlier_page_is_given_there_and_makes_no_route(tmp_path, site):
    eng, actor = _eng(tmp_path, [*_both("Marie", "Irene", _noted("1867", "Marie")), {"steps": [("goto", None, f"{site.url}/w/marie")]}, {"done": True, "answer": "1867", "evidence": "Born: 1867"}])
    r = _go(eng, site, "of Marie and Irene, take the one who was born first; what is the birth year?")
    assert r.answer == "1867" and not r.learned and "where the line says 'Born: 1867'" in actor.seen[-2] and "= 1867 (the line there: Born: 1867)" in actor.seen[-2], r.metadata
    eng.close()


def test_an_earlier_state_of_the_same_page_is_no_answer(tmp_path, site, monkeypatch):
    page = """<h1>Shipping</h1><p id=o>Cost: $4.00</p><button onclick="document.getElementById('o').textContent='Cost: $12.00'">Express</button>"""
    monkeypatch.setitem(fixture.EXTRA_PAGES, "/ship", ("Shipping", page))
    old = {"done": True, "answer": "$4.00", "evidence": "Cost: $4.00"}
    eng, _ = _eng(tmp_path, [{"steps": [("click", ("button", "Express"), "")], "keep": ["standard cost = $4.00"]}, old, old, {"done": True, "answer": "$12.00", "evidence": "Cost: $12.00"}])
    assert _go(eng, site, "select Express and give the shipping cost", "/ship").answer == "$12.00"
    eng.close()


@pytest.mark.parametrize("old", [{"done": True, "table": {"names": ["cost", "tax"], "rows": [["$4.00", "$1.00"]]}},
                                 {"done": True, "worked": "$5.00", "how": "total", "of": ["$4.00", "$1.00"], "evidence": "Cost: $4.00\nTax: $1.00"}])
def test_an_earlier_state_of_the_same_page_is_no_table_and_no_total(tmp_path, site, monkeypatch, old):
    page = """<h1>Shipping</h1><div id=o><p>Cost: $4.00</p><p>Tax: $1.00</p></div>
<button onclick="document.getElementById('o').innerHTML='<p>Cost: $12.00</p><p>Tax: $3.00</p>'">Express</button>"""
    monkeypatch.setitem(fixture.EXTRA_PAGES, "/ship", ("Shipping", page))
    eng, _ = _eng(tmp_path, [{"steps": [("click", ("button", "Express"), "")], "keep": ["standard cost = $4.00", "standard tax = $1.00"]}, old, old, {"impossible": "x"}])
    assert not _go(eng, site, "select Express and give the shipping cost and the tax", "/ship").ok
    eng.close()


def test_an_earlier_state_of_a_page_left_since_is_no_answer(tmp_path, site, monkeypatch):
    page = """<h1>Shipping</h1><p id=o>Cost: $4.00</p><button onclick="document.getElementById('o').textContent='Cost: $12.00'">Express</button><a href=/people>On</a>"""
    monkeypatch.setitem(fixture.EXTRA_PAGES, "/ship", ("Shipping", page))
    old = {"done": True, "answer": "$4.00", "evidence": "Cost: $4.00"}
    eng, _ = _eng(tmp_path, [{"steps": [("click", ("button", "Express"), "")], "keep": ["cost = $4.00"]}, {"steps": [("click", ("link", "On"), "")]}, old, old, {"impossible": "x"}])
    assert not _go(eng, site, "select Express, go on, and give the shipping cost", "/ship").ok
    eng.close()


def test_an_earlier_fact_given_by_the_closing_turn_is_no_route_either(tmp_path, site):
    first = _both("Marie", "Irene", None)[:2]
    for n, end in enumerate([{"steps": [("click", ("link", "Irene"), "")], "last": True}, {"steps": [("click", ("link", "Irene"), "")], "expect": "Born: 1867", "answer": "1867"}]):
        (tmp_path / str(n)).mkdir()
        eng, _ = _eng(tmp_path / str(n), [*first, _noted("1867", "Marie"), end, *([{"read": {"answer": "1867", "evidence": "Born: 1867"}}] if not n else []), *[{"impossible": "x"}] * 3])
        r = _go(eng, site, "of Marie and Irene, take the one who was born first; what is the birth year?")
        assert r.answer in (None, "1867") and not r.learned, r.metadata
        eng.close()


def test_two_things_that_say_the_same_at_one_address_stay_two(tmp_path, site, monkeypatch):
    stock = {"Bristol": 12, "Oxford": 12, "Leeds": 9, "York": 23}

    def page():
        show = "".join(f"""<button onclick="document.getElementById('o').innerHTML='In stock: {n}'">{b}</button>""" for b, n in stock.items())
        over = """<button onclick="document.getElementById('o').innerHTML='Choose a branch'">Overview</button>"""
        monkeypatch.setitem(fixture.EXTRA_PAGES, "/stock", ("Stock", f"<h1>Stock</h1>{show}{over}<div id=o>Choose a branch</div>"))
    page()
    eng, _ = _eng(tmp_path, [{"steps": [("click", ("button", "Bristol"), "")], "params": {"first": "Bristol", "second": "Oxford"}},
                             {"steps": [("click", ("button", "Oxford"), "")], "keep": ["stock of Bristol = 12"]},
                             {"steps": [("click", ("button", "Overview"), "")], "keep": ["stock of Oxford = 12"]},
                             {"done": True, "table": {"names": ["branch", "stock"], "rows": [["Bristol", "12"], ["Oxford", "12"]]}}, *[{"impossible": "x"}] * 4])
    say = "check the stock of {} and {}, go back to Overview and list both"
    assert _go(eng, site, say.format("Bristol", "Oxford"), "/stock").answer in (None, "Bristol, 12\nOxford, 12")
    r = _go(eng, site, say.format("Leeds", "York"), "/stock")
    assert r.answer in (None, "Leeds, 9\nYork, 23"), r.metadata
    stock["Oxford"] = 27
    page()
    assert _go(eng, site, say.format("Bristol", "Oxford"), "/stock").answer in (None, "Bristol, 12\nOxford, 27")
    eng.close()


@pytest.mark.parametrize("given", ["25", ""])
def test_the_sign_of_a_difference_is_not_changed(tmp_path, site, monkeypatch, given):
    monkeypatch.setitem(fixture.EXTRA_PAGES, "/sums", ("Sums", "<h1>Sums</h1><p>Revenue: 40</p><p>Expenses: 65</p>"))
    end = {"done": True, "how": "difference", "of": ["40", "65"], "evidence": "Revenue: 40\nExpenses: 65"}
    eng, actor = _eng(tmp_path, [{**end, "worked": given}, {**end, "worked": "-25"}])
    assert _go(eng, site, "what is revenue minus expenses, with its sign?", "/sums").answer == "-25"
    assert ("`worked` is empty: the difference of 40 and 65 is -25" if not given else "it is -25; if the task asks how far apart they are, give 65 first") in actor.seen[1]
    eng.close()


def test_a_line_with_two_numbers_stands_for_neither(tmp_path, site, monkeypatch):
    monkeypatch.setitem(fixture.EXTRA_PAGES, "/bill", ("Bill", "<h1>Bill</h1><p>Base: 100, tax: 5</p><a href=/people>All people</a>"))
    end = {"done": True, "worked": "10", "how": "total", "of": ["Base: 100, tax: 5", "Tax = 5"], "evidence": "Base: 100, tax: 5"}
    eng, _ = _eng(tmp_path, [{"steps": [("click", ("link", "All people"), "")], "keep": ["Base = 100", "Tax = 5"]}, end, {**end, "worked": "105", "of": ["Base = 100", "Tax = 5"]}])
    assert _go(eng, site, "what do base and tax come to in all? end on the page with all people", "/bill").answer == "105"
    eng.close()


def test_what_was_noted_is_in_no_trace(tmp_path, site, monkeypatch):
    monkeypatch.setitem(fixture.EXTRA_PAGES, "/acc", ("Account", "<h1>Account</h1><p>Sign in code: 481516</p><a href=/w/marie>Status</a>"))
    eng, _ = _eng(tmp_path, [{"steps": [("click", ("link", "Status"), "")], "keep": ["number shown = 481516"]}, {"done": True, "answer": "1867", "evidence": "Born: 1867"}])
    r = _go(eng, site, "open Status and give the birth year", "/acc")
    eng.close()
    assert r.answer == "1867" and "481516" not in str(r.metadata) and b"481516" not in (tmp_path / "c.sqlite").read_bytes()


def test_notes_about_other_things_decide_nothing(tmp_path, site):
    eng, _ = _eng(tmp_path, [{"steps": [("click", ("link", "Marie"), "")], "params": {"a": "Niels", "b": "Aage"}},
                             {"steps": [("click", ("link", "All people"), "")], "keep": ["birth year of Marie = 1867", "prize of Marie = Physics 1903"]},
                             {"done": True, "answer": "Niels", "evidence": ""}, {"impossible": "x"}])
    assert not _go(eng, site, "who is older, Niels or Aage?").ok
    eng.close()


def test_one_note_about_a_longer_name_decides_nothing(tmp_path, site, monkeypatch):
    monkeypatch.setitem(fixture.EXTRA_PAGES, "/pro", ("Plans", "<h1>Plans</h1><p>Pro Max price: $890</p>"))
    eng, _ = _eng(tmp_path, [{"keep": ["Pro Max price = $890"], "done": True, "answer": "Pro", "evidence": "", "params": {"a": "Pro", "b": "Pro Max"}}, *[{"impossible": "x"}] * 2])
    assert not _go(eng, site, "which is cheaper, Pro or Pro Max?", "/pro").ok
    eng.close()


def test_a_note_of_the_last_page_itself(tmp_path, site):
    eng, _ = _eng(tmp_path, [{"keep": ["Rome Str. = 1372"], **_cell("1372")}])
    assert _go(eng, site, "what was the Str. of Rome?", "/results").answer == "1372"
    eng.close()


def test_a_button_that_is_nowhere_is_not_needed(tmp_path, site):
    eng, actor = _eng(tmp_path, [{"steps": [("click", None, "Accept all cookies")]}, {"steps": [("click", ("link", "Niels"), "")], "expect": "Born: 1885", "answer": "1885"}])
    assert _go(eng, site, "when was Niels born?").answer == "1885" and "nothing on the page says that, so it is not needed" in actor.seen[1]
    eng.close()


def test_a_difference_of_noted_years(tmp_path, site):
    end = {"done": True, "worked": "30", "how": "difference", "of": ["1897", "1867"], "evidence": "Born: 1897\nBorn: 1867"}
    eng, _ = _eng(tmp_path, _both("Marie", "Irene", end))
    r = _go(eng, site, "how many years after Marie was Irene born?")
    assert r.answer == "30" and not r.learned, r.metadata
    eng.close()


def test_an_open_model_that_gives_up_at_once_is_asked_once_more(tmp_path, site):
    eng, actor = _eng(tmp_path, [{"impossible": "no such thing"}, {"steps": [("click", ("link", "Marie"), "")], "expect": "Born: 1867", "answer": "1867"}])
    assert _go(eng, site, "when was Marie born?").answer == "1867" and "NOT SO FAST" in actor.seen[1]
    eng.close()
    (tmp_path / "b").mkdir()
    eng, actor = _eng(tmp_path / "b", [{"impossible": "no such thing"}, {"impossible": "no such thing"}], "gpt-6.2-sol")
    assert not _go(eng, site, "when was Marie born?").ok and actor.calls == 1
    assert ActionRunner(eng).max_turns * OPEN_TURNS == ActionRunner(Compass(db_path=tmp_path / "o.sqlite", complete=actor, model=OPEN)).max_turns
    eng.close()


def _cell(answer):
    return {"done": True, "answer": answer, "evidence": "6 May Rome 28.3% 1372 Nadal"}


@pytest.mark.parametrize("first", ["28.3%", "28.3"])
def test_an_answer_under_another_column_is_questioned_once(tmp_path, site, first):
    eng, actor = _eng(tmp_path, [_cell(first), _cell("1372")])
    r = _go(eng, site, "what was the strength (Str.) of the Rome tournament?", "/results")
    assert r.answer == "1372" and f"'{first}' stands under 'part.', and the task names 'str.'; by its columns the row says part. = 28.3%, date = 6 may, name = rome, str. = 1372" in actor.seen[1]
    eng.close()


def test_an_answer_that_is_given_again_counts(tmp_path, site):
    eng, actor = _eng(tmp_path, [_cell("28.3%"), _cell("28.3%")])
    r = _go(eng, site, "what share of the top players, beside the Str. value, came to Rome?", "/results")
    assert r.answer == "28.3%" and actor.calls == 2
    eng.close()


@pytest.mark.parametrize("say, answer", [("what was the Str. of Rome?", "1372"), ("who won in Rome?", "Nadal"), ("on what date was Rome, and not its Final?", "6 May")])
def test_an_answer_under_its_own_column_or_none_that_is_named_is_taken(tmp_path, site, say, answer):
    eng, actor = _eng(tmp_path, [_cell(answer)])
    assert _go(eng, site, say, "/results").answer == answer and actor.calls == 1
    eng.close()


def test_a_page_that_crashes_is_not_opened_again(tmp_path, site, monkeypatch):
    from compass.actions import Tab
    monkeypatch.setitem(fixture.EXTRA_PAGES, "/addlink", ("Cart", "<h1>Cart</h1><p id=o>Adding</p><script>fetch('/settings',{method:'POST'}).then(()=>document.getElementById('o').textContent='Added')</script>"))
    eng, actor = _eng(tmp_path, [{"done": True, "answer": "Added", "evidence": "Added"}] * 2)

    def crash(self, *_a, **_k):
        self.wait_until(lambda _u, t: "Added" in t, 5.0)
        raise RuntimeError("Page.evaluate: Target crashed ")
    monkeypatch.setattr(Tab, "observe", crash)
    r = _go(eng, site, "open the cart link and say what it shows", "/addlink")
    assert r.status == "unsure" and "crashed" in r.reason and len(site.writes) == 1 and not actor.calls
    eng.close()


def test_a_page_that_crashes_after_something_was_sent_is_not(tmp_path, site, monkeypatch):
    from compass.actions import Tab
    monkeypatch.setitem(fixture.EXTRA_PAGES, "/send", ("Send", """<h1>Send</h1><button onclick="fetch('/settings',{method:'POST'});document.getElementById('o').textContent='Done: 7'">Go</button><p id=o></p>"""))
    eng, actor = _eng(tmp_path, [{"steps": [("click", ("button", "Go"), "")]}, {"done": True, "answer": "7", "evidence": "Done: 7"}])

    def crash(*_a, **_k):
        raise RuntimeError("Page.evaluate: Target crashed ")
    monkeypatch.setattr(Tab, "by_columns", crash)
    assert _go(eng, site, "press Go and give the number", "/send").status == "unsure" and len(site.writes) == 1 and actor.calls == 2
    eng.close()


def test_a_second_look_at_an_open_models_answer(tmp_path, site):
    eng, actor = _eng(tmp_path, [_cell("Nadal"), _cell("1372")])
    actor.faults = ("Nadal won; the task asks for the strength.",)
    r = _go(eng, site, "what was the strength of Rome?", "/results")
    assert r.answer == "1372" and "a second look at your answer says: Nadal won" in actor.seen[1] and actor.checked == 2 and "CLAIMED ANSWER: 1372" in actor.claim and "TODAY: " in actor.claim
    assert _go(eng, site, "what was the strength of Rome?", "/results").model_calls == 0 and actor.checked == 2  # a saved route is not asked about
    eng.close()


def test_an_objection_is_heard_even_after_turns_that_led_nowhere(tmp_path, site):
    """Some turns brought nothing new and the answer is doubted on the same page: the run stopped there as going in circles, before the model was told."""
    still = {"steps": [("wait", None, "0.1")]}
    eng, actor = _eng(tmp_path, [still, still, still, _cell("Nadal"), _cell("1372")])
    actor.faults = ("Nadal won; the task asks for the strength.",)
    r = _go(eng, site, "what was the strength of Rome?", "/results")
    assert r.answer == "1372" and "a second look at your answer says: Nadal won" in actor.seen[4], r.reason
    eng.close()


def test_an_answer_that_stays_in_doubt_is_none(tmp_path, site):
    eng, actor = _eng(tmp_path, [_cell("1372")] * 4)
    actor.faults = ("no",) * 4
    r = _go(eng, site, "what was the strength of Rome?", "/results")
    assert r.status == "unsure" and "doubted" in r.reason and actor.checked == 4 and not r.learned
    eng.close()


def test_other_models_get_no_second_look(tmp_path, site):
    eng, actor = _eng(tmp_path, [_cell("1372")], "gpt-6.2-sol")
    assert _go(eng, site, "what was the strength of Rome?", "/results").answer == "1372" and not actor.checked
    eng.close()


def test_other_models_are_not_asked_about_a_column(tmp_path, site):
    eng, actor = _eng(tmp_path, [_cell("28.3%")], "gpt-6.2-sol")
    assert _go(eng, site, "in the row of Rome, what stands just left of Str.?", "/results").answer == "28.3%" and actor.calls == 1
    eng.close()


def test_what_is_checked_is_what_is_returned(tmp_path, site, monkeypatch):
    for n in (13, 14):
        monkeypatch.setitem(fixture.EXTRA_PAGES, f"/a{n}", (f"Apollo {n}", f"<h1>Apollo {n}</h1><a href=/a14>Next</a>"))
    eng, actor = _eng(tmp_path, [{"steps": [("click", ("link", "Next"), "")], "keep": ["first number = 13"]},
                                 {"done": True, "table": {"names": ["first", "second"], "rows": [["Apollo 13", "Apollo 14"]]}}, *[{"impossible": "x"}] * 2])
    r = _go(eng, site, "give the full names of this mission and the next one", "/a13")
    assert r.answer in (None, "Apollo 13, Apollo 14") or r.answer in actor.claim, r.answer
    eng.close()


def test_a_sum_the_other_way_round_is_taken_only_with_a_second_look(tmp_path, site, monkeypatch):
    monkeypatch.setitem(fixture.EXTRA_PAGES, "/sums", ("Sums", "<h1>Sums</h1><p>Revenue: 40</p><p>Expenses: 65</p><button onclick=\"document.getElementById('o').textContent='More'\">Details</button><p id=o></p>"))
    end = {"worked": "25", "how": "difference", "of": ["40", "65"], "evidence": "Revenue: 40\nExpenses: 65"}
    eng, _ = _eng(tmp_path, [{"done": True, **end}, {"steps": [("click", ("button", "Details"), "")], "last": True}, {"read": end}, *[{"impossible": "x"}] * 2])
    assert not _go(eng, site, "what is revenue minus expenses, with its sign?", "/sums").ok
    eng.close()


def test_a_change_that_shows_in_the_address_ends_a_note_too(tmp_path, site, monkeypatch):
    page = """<h1>Shipping</h1><p id=o>Cost: $4.00</p><button onclick="document.getElementById('o').textContent='Cost: $12.00';history.replaceState(0,'','?by=express')">Express</button><a href=/people>On</a>"""
    monkeypatch.setitem(fixture.EXTRA_PAGES, "/ship", ("Shipping", page))
    old = {"done": True, "answer": "$4.00", "evidence": "Cost: $4.00"}
    eng, _ = _eng(tmp_path, [{"steps": [("click", ("button", "Express"), ""), ("click", ("link", "On"), "")], "keep": ["cost = $4.00"]}, old, old, {"impossible": "x"}])
    assert not _go(eng, site, "select Express, go on, and give the shipping cost", "/ship").ok
    eng.close()


@pytest.mark.parametrize("model", [OPEN, "gpt-6.2-sol"])
def test_nothing_is_sent_twice_by_a_double_click_either(tmp_path, site, monkeypatch, model):
    from compass.actions import Tab
    monkeypatch.setitem(fixture.EXTRA_PAGES, "/twice", ("Twice", """<h1>Mug</h1><button ondblclick="fetch('/settings',{method:'POST'});document.getElementById('o').textContent='Added'">Mug</button><p id=o></p>"""))
    eng, _ = _eng(tmp_path, [{"steps": [("double_click", ("button", "Mug"), "")]}] * 2, model)
    real, seen = Tab.observe, []

    def crash(self, *a, **k):
        seen.append(1)
        if len(seen) > 1:
            raise RuntimeError("Page.evaluate: Target crashed ")
        return real(self, *a, **k)
    monkeypatch.setattr(Tab, "observe", crash)
    assert _go(eng, site, "double-click Mug and give the word it shows", "/twice").status == "unsure" and len(site.writes) < 2
    eng.close()


def test_noted_rows_are_not_chosen_from(tmp_path, site):
    end = {"done": True, "table": {"names": ["name", "born"], "rows": [["Marie", "1867"], ["Irene", "1897"]], "pick": [{"by": "", "how": "count", "value": ""}]}}
    eng, _ = _eng(tmp_path, [*_both("Marie", "Irene", end), *[{"impossible": "x"}] * 2])
    assert not _go(eng, site, "how many of Marie and Irene have a birth year?").ok
    eng.close()


def test_a_wrong_difference_given_twice_is_refused_twice(tmp_path, site, monkeypatch):
    monkeypatch.setitem(fixture.EXTRA_PAGES, "/sums", ("Sums", "<h1>Sums</h1><p>Revenue: 40</p><p>Expenses: 65</p>"))
    end = {"done": True, "how": "difference", "of": ["40", "65"], "evidence": "Revenue: 40\nExpenses: 65"}
    eng, _ = _eng(tmp_path, [{**end, "worked": "26"}, {**end, "worked": "26"}, {"impossible": "x"}])
    assert not _go(eng, site, "how far apart are revenue and expenses?", "/sums").ok
    eng.close()


def test_the_other_way_round_needs_the_second_look(tmp_path, site, monkeypatch):
    monkeypatch.setitem(fixture.EXTRA_PAGES, "/sums", ("Sums", "<h1>Sums</h1><p>Revenue: 40</p><p>Expenses: 65</p>"))
    end = {"done": True, "worked": "25", "how": "difference", "of": ["40", "65"], "evidence": "Revenue: 40\nExpenses: 65"}
    eng, _ = _eng(tmp_path, [end, end, {"impossible": "x"}])
    monkeypatch.setattr("compass.act_runner.CHECK_S", 999.0)
    assert not _go(eng, site, "what is revenue minus expenses, with its sign?", "/sums").ok
    eng.close()


def test_facts_keep_the_address_they_were_noted_at(tmp_path, site):
    turns = _both("Marie", "Irene", {"steps": [("click", ("link", "All people"), "")], "keep": ["prize of Irene = Chemistry 1935"]})
    eng, actor = _eng(tmp_path, [*turns, {"done": True, "table": {"names": ["born", "prize"], "rows": [["1867", "Physics 1903"]]}}])
    r = _go(eng, site, "give the birth year and prize of Marie, then look at Irene")
    assert r.answer == "born: 1867\nprize: Physics 1903" and r.evidence[0].url.endswith("/w/marie") and "/w/marie)" in actor.claim and "/w/irene)" not in actor.claim, r.metadata
    eng.close()


def test_a_cut_off_second_look_checked_nothing(tmp_path, site, monkeypatch):
    monkeypatch.setitem(fixture.EXTRA_PAGES, "/sums", ("Sums", "<h1>Sums</h1><p>Revenue: 40</p><p>Expenses: 65</p>"))
    end = {"done": True, "worked": "25", "how": "difference", "of": ["40", "65"], "evidence": "Revenue: 40\nExpenses: 65"}
    eng, actor = _eng(tmp_path, [end, end, {"impossible": "x"}])
    actor.faults = (None,) * 9
    assert not _go(eng, site, "what is revenue minus expenses, with its sign?", "/sums").ok and actor.checked
    eng.close()


def test_the_same_number_on_the_last_page_is_no_source(tmp_path, site, monkeypatch):
    monkeypatch.setitem(fixture.EXTRA_PAGES, "/a", ("A", "<h1>Marie</h1><p>Born: 1867</p><p>Prize: Physics 1903</p><a href=/b>Next</a>"))
    monkeypatch.setitem(fixture.EXTRA_PAGES, "/b", ("B", "<h1>Irene</h1><p>Catalogue number: 1867</p>"))
    eng, _ = _eng(tmp_path, [{"steps": [("click", ("link", "Next"), "")], "keep": ["born = 1867", "prize = Physics 1903"]},
                             {"done": True, "table": {"names": ["born", "prize"], "rows": [["1867", "Physics 1903"]]}}])
    r = _go(eng, site, "give the birth year and prize of Marie, then look at the next page", "/a")
    assert r.ok and [(e.url[-2:], "Born: 1867" in e.snippet, "Catalogue" in e.snippet) for e in r.evidence] == [("/a", True, False)], r.metadata
    eng.close()


@pytest.mark.parametrize("end, answer", [({"done": True, "worked": "30", "how": "difference", "of": ["1897", "1867"], "evidence": ""}, "30"),
                                         ({"done": True, "table": {"names": ["name", "born"], "rows": [["Marie", "1867"], ["Irene", "1897"]]}}, "Marie, 1867\nIrene, 1897")])
def test_noted_facts_are_read_again_for_the_same_task_word_for_word(tmp_path, site, monkeypatch, end, answer):
    """No route is made of noted facts, but while every page says the same to the letter, the answer is the same too. A changed page is solved anew."""
    say = "of Marie and Irene, take the birth years and answer for both"
    eng, actor = _eng(tmp_path, _both("Marie", "Irene", end))
    first = _go(eng, site, say)
    assert first.answer == answer and not first.learned, first.reason
    r = _go(eng, site, say)
    assert (r.answer, r.model_calls) == (answer, 0), r.metadata
    saved, = [x["body_json"] for x in eng.store._conn.execute("SELECT body_json FROM action_again").fetchall()]
    assert "1867" not in saved and "1897" not in saved
    monkeypatch.setitem(fixture.EXTRA_PAGES, "/w/marie", ("Marie", "<h1>Marie</h1><p>Born: 1868</p><a href=/people>All people</a>"))
    actor.turns = [{"impossible": "x"}] * 3
    assert not _go(eng, site, say).ok
    eng.close()


def test_a_number_noted_from_another_column_is_pointed_out(tmp_path, site, monkeypatch):
    """ "Rome Elo = 2233", and 2233 is its strength: what was picked by it is the wrong one. Said with the note, and nothing is refused."""
    rows = (("Madrid", 2009, 2244, 2110), ("Rome", 2005, 2233, 2104))
    monkeypatch.setitem(fixture.EXTRA_PAGES, "/cups", ("Cups", "<h1>Cups</h1><table><tr><th>Name<th>Since<th>Str.<th>Elo</tr>" + "".join(
        f"<tr><td><a href=/w/marie>{n}</a><td>{y}<td>{s}<td>{e}</tr>" for n, y, s, e in rows) + "</table>"))
    keep = ["Rome Elo = 2233", "Madrid Elo = 2110", "Rome Str. = 2233", "Cup with the best Elo = Madrid", "Madrid strength = 2244", "Madrid = 2009"]
    eng, actor = _eng(tmp_path, [{"steps": [("click", ("link", "Rome"), "")], "keep": keep}, {"impossible": "x"}, {"impossible": "x"}])
    _go(eng, site, "what was the prize of the cup with the best Elo?", "/cups")
    noted = actor.seen[1].split("NOTED ON THE WAY")[1].split("URL:")[0]
    assert "- Rome Elo = 2233 (LOOK AGAIN: 2233 stands under 'str.', and 'elo' there is 2104." in noted, noted
    assert noted.count("LOOK AGAIN") == 1 and all(f"- {x}" in noted for x in keep), noted
    eng.close()
