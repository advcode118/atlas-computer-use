"""What kept runs on sites it had never seen from finishing: right answers in the form the task asked for, sums left to the model, notes that
were lost, and long texts that a scroll did not move."""
import pytest

from benchmarks.actions_v1 import fixture
from compass import choose
from compass.act_runner import _plainer, without
from compass.actions import excerpt, read_on
from tests.test_compass_keep_facts import _eng, _go, site  # noqa: F401


@pytest.mark.parametrize("answer, line, place", [
    ("4288.67", "Total Interest: \u00a34,288.67", "4,288.67"), ("15 April 2021 13:15:00", "UTC: Thursday, 15 April 2021 at 13:15:00", "15 April 2021 at 13:15:00"),
    ("1234567", "pop 1,234,567 in 2020", "1,234,567"), ("April 15 2021", "on April 15, 2021.", "April 15, 2021"),
    ("4288", "\u00a34,288.67", ""), ("1234", "41,234", ""), ("Paris 5", "Paris 3, London 5", ""), ("2021", "in 2,021.5", ""), ("12345", "Room 12 345", "")])
def test_only_marks_may_be_left_out_of_an_answer(answer, line, place):
    at, left = _plainer(answer, line)
    assert at == place and (not at or without(at, left) == answer)


def test_an_answer_in_the_form_asked_for_is_taken_and_repeated_in_that_form(tmp_path, site, monkeypatch):  # noqa: F811
    monkeypatch.setitem(fixture.EXTRA_PAGES, "/loan", ("Loan", "<h1>Loan</h1><label>Loan<input id=a></label><button onclick=\"document.getElementById('o').textContent="
                                                               "'Total: \u00a3'+(a.value*3.5).toLocaleString('en-US',{minimumFractionDigits:2})\">Go</button><p id=o></p>"))
    for model in ("gpt-6.1-sol", "deepseek-ai/DeepSeek-V4.1-Flash-1214"):
        eng, actor = _eng(tmp_path / model[:3], [{"steps": [("fill", ("textbox", "Loan"), "2000"), ("click", ("button", "Go"), "")], "params": {"loan": "2000"}},
                                            {"done": True, "answer": "7000.00", "evidence": "Total: \u00a37,000.00", "params": {"loan": "2000"}}], model=model)
        say = "give the total for a loan of {}, the number only, without commas"
        r = _go(eng, site, say.format("2000"), "/loan")
        assert r.answer == "7000.00" and r.learned and "CLAIMED ANSWER: 7000.00" in getattr(actor, "claim", "CLAIMED ANSWER: 7000.00"), r.reason
        r = _go(eng, site, say.format("4000"), "/loan")
        assert (r.answer, r.model_calls) == ("14000.00", 0), r.reason
        eng.close()


@pytest.mark.parametrize("how, of, out", [
    ("total", ["166", "70"], "236"), ("difference", ["75.5", "63.75"], "11.75"), ("total", ["$5", "$6.50"], "$11.50"),
    ("difference", ["1", "3"], ""), ("difference", ["16:49", "14:07"], ""), ("total", ["5 ft", "3 ft"], ""), ("total", ["5", "a"], "")])
def test_what_a_sum_comes_to(how, of, out):
    assert choose.comes_to(how, of) == out


def test_a_sum_that_was_left_empty_is_worked_out_and_looked_at(tmp_path, site, monkeypatch):  # noqa: F811
    monkeypatch.setitem(fixture.EXTRA_PAGES, "/f", ("F", "<h1>Families</h1><p>Cats: 70</p><p>Apes: 166</p>"))
    eng, actor = _eng(tmp_path, [{"done": True, "worked": "", "how": "total", "of": ["166", "70"], "evidence": ""}])
    r = _go(eng, site, "how many cats and apes are there together?", "/f")
    assert r.answer == "236" and actor.checked == 1, r.reason
    eng.close()


def test_notes_outlive_a_filter_that_changes_the_address_and_lost_ones_are_told(tmp_path, site, monkeypatch):  # noqa: F811
    monkeypatch.setitem(fixture.EXTRA_PAGES, "/top", ("Top", "<h1 id=c></h1><p id=d></p><select aria-label=Land onchange=\"location.search='c='+this.value\"><option>-<option>Japan<option>Peru</select>"
                                                             "<script>const o=location.search.includes('Japan');c.textContent=o?'Japan':'Peru';d.textContent='Floors: '+(o?73:31)</script>"))
    eng, actor = _eng(tmp_path, [{"steps": [("choose", ("combobox", "Land"), "Japan")], "keep": ["floors in Peru = 31", "tallest of Peru = Torre, 31 floors"]},
                                 {"done": True, "worked": "42", "how": "difference", "of": ["73", "31"], "evidence": "Floors: 73"}])
    r = _go(eng, site, "how many more floors has Japan than Peru?", "/top?c=Peru")
    assert r.answer == "42" and "- floors in Peru = 31" in actor.seen[1] and "NOT NOTED" in actor.seen[1] and "- tallest of Peru = Torre, 31 floors" in actor.seen[1], r.reason
    assert "NOT NOTED" not in actor.claim
    eng.close()


def test_an_answer_refused_again_and_again_ends_the_run(tmp_path, site, monkeypatch):  # noqa: F811
    monkeypatch.setitem(fixture.EXTRA_PAGES, "/clock", ("Clock", "<h1>Clock</h1><p id=t></p><script>setInterval(()=>t.textContent='Now '+performance.now(),50)</script>"))
    eng, actor = _eng(tmp_path, [{"done": True, "answer": "noon", "evidence": "Clock"}] * 9)
    r = _go(eng, site, "what time is it?", "/clock")
    assert not r.ok and len(actor.seen) == 4, (r.reason, len(actor.seen))
    eng.close()


def test_a_scroll_reads_on_in_a_long_plain_text(tmp_path, site, monkeypatch):  # noqa: F811
    text = "\n".join(f"Line {i} of the match report" for i in range(900)) + "\nQuarter-finals\nArgentina 2 England 1"
    assert read_on(text, 5000, ("", 0)) == 0 and read_on(text, 5000, ("", 1)) == 5000 and read_on(text, 5000, ("quarter-finals", 1)) == text.index("Quarter-finals")
    assert read_on(text, 5000, ("", 99)) == len(text) - 5000 and "England" in excerpt(text, [], 5000, reading=("", 99)) and "England" not in excerpt(text, [], 5000)
    monkeypatch.setitem(fixture.EXTRA_PAGES, "/plain", ("Report", f"<pre>{text}</pre>"))
    eng, actor = _eng(tmp_path, [{"steps": [("scroll", None, "down")]}, {"steps": [("scroll", None, "Quarter-finals")]},
                                 {"done": True, "answer": "2", "evidence": "Argentina 2 England 1"}])
    r = _go(eng, site, "give the goals of the winner", "/plain")
    assert r.answer == "2" and "Line 250 " in actor.seen[1] and "England" not in actor.seen[1] and "England" in actor.seen[2], r.reason
    eng.close()


def test_a_fact_of_the_same_page_before_its_box_was_changed(tmp_path, site, monkeypatch):  # noqa: F811
    """Two countries in turn in one box, and the address stays as it is."""
    monkeypatch.setitem(fixture.EXTRA_PAGES, "/life", ("Life", "<h1>Life</h1><label>Land<input oninput=\"o.textContent=({Sweden:'77.6',Mexico:'69.0'})[this.value]||'-'\"></label><p id=o>-</p>"))
    box = lambda v: ("fill", ("textbox", "Land"), v)  # noqa: E731
    eng, actor = _eng(tmp_path, [{"steps": [box("Sweden")]}, {"steps": [box("Mexico")], "keep": ["life in Sweden = 77.6"]},
                                 {"done": True, "worked": "8.6", "how": "difference", "of": ["77.6", "69.0"], "evidence": "69.0", "keep": ["life in Mexico = 69.0"]}])
    r = _go(eng, site, "how much longer do people live in Sweden than in Mexico?", "/life")
    assert r.answer == "8.6" and not r.learned and "life in Sweden = 77.6 (before that page was changed)" in actor.seen[2] and actor.checked, r.reason
    eng.close()


def test_what_a_page_said_before_it_was_changed_is_no_answer(tmp_path, site, monkeypatch):  # noqa: F811
    monkeypatch.setitem(fixture.EXTRA_PAGES, "/basket", ("Basket", "<h1>Basket</h1><p id=o>Total $5</p><button onclick=\"o.textContent='Total $10'\">One more</button>"))
    eng, actor = _eng(tmp_path, [{"steps": [("click", ("button", "One more"), "")], "keep": ["total = $5"]},
                                 {"done": True, "answer": "$5", "evidence": "Total $5", "keep": ["total = $10"]}, {"done": True, "answer": "$10", "evidence": "Total $10"}])
    r = _go(eng, site, "add one more and give the total", "/basket")
    assert r.answer == "$10" and "total = $5" not in actor.seen[2], r.reason
    eng.close()


def test_boxes_in_a_closed_panel_are_not_listed(tmp_path, site, monkeypatch):  # noqa: F811
    monkeypatch.setitem(fixture.EXTRA_PAGES, "/filters", ("Filters", "<h1>Reports</h1><details><summary>Filters</summary><label style='position:relative'><input type=checkbox style='opacity:0;width:44px;height:44px' "
                                                          "onchange=\"o.textContent='3 reports'\">Standards</label></details><p id=o>90 reports</p>"))
    eng, actor = _eng(tmp_path, [{"steps": [("click", ("button", "Filters"), "")]}, {"steps": [("check", ("checkbox", "Standards"), "")]}, {"done": True, "answer": "3", "evidence": "3 reports"}])
    r = _go(eng, site, "how many standards are there?", "/filters")
    assert r.answer == "3" and "checkbox" not in actor.seen[0] and "checkbox" in actor.seen[1], r.reason
    eng.close()


def test_a_second_look_that_comes_to_no_end_is_a_doubt(tmp_path, site, monkeypatch):  # noqa: F811
    monkeypatch.setitem(fixture.EXTRA_PAGES, "/f", ("F", "<h1>Families</h1><p>Cats: 70</p>"))
    end = {"done": True, "answer": "70", "evidence": "Cats: 70"}
    for faults, turns, ok in (((None,), [end, end], True), ((None,) * 9, [end, end, {"impossible": "x"}], False)):
        eng, actor = _eng(tmp_path / str(ok), turns)
        actor.faults = faults
        r = _go(eng, site, "how many cats are there?", "/f")
        assert r.ok == ok and actor.checked > 1 and "came to no end" in actor.seen[1], r.reason
        eng.close()


def test_a_fact_noted_at_the_same_path_with_another_query_is_given_there(tmp_path, site, monkeypatch):  # noqa: F811
    monkeypatch.setitem(fixture.EXTRA_PAGES, "/c", ("C", "<h1 id=h></h1><p id=d></p><a href='/c?b'>B</a><script>const b=location.search=='?b';h.textContent=b?'B':'A';d.textContent='Since: '+(b?'2017-09':'2012-12')</script>"))
    end = {"done": True, "answer": "2012-12", "evidence": "Since: 2012-12"}
    eng, actor = _eng(tmp_path, [{"steps": [("click", ("link", "B"), "")], "keep": ["A since = 2012-12"]}, end, {"steps": [("goto", None, f"{site.url}/c?a")]}, end])
    r = _go(eng, site, "since when is the older of A and B there?", "/c?a")
    assert r.answer == "2012-12" and "`goto` " in actor.seen[2] and "/c?a" in actor.seen[2], r.reason
    eng.close()


def test_entries_of_a_menu_without_addresses_are_listed(tmp_path, site, monkeypatch):  # noqa: F811
    entries = lambda names, more="": "".join(f"<li><a class=x {more}>{n}</a></li>" for n in names)  # noqa: E731
    monkeypatch.setitem(fixture.EXTRA_PAGES, "/menu", ("Menu", f"<h1>Menu</h1><ul id=m>{entries(['Italy', 'Kazakhstan', 'Lithuania'])}</ul><ul>{entries(['One', 'Two', 'Three'], 'name=n')}</ul><p id=o></p>"
                                                               "<script>m.addEventListener('click',e=>{o.textContent='Chosen: '+e.target.textContent})</script>"))
    eng, actor = _eng(tmp_path, [{"steps": [("click", ("link", "Kazakhstan"), "")]}, {"done": True, "answer": "Kazakhstan", "evidence": "Chosen: Kazakhstan"}])
    r = _go(eng, site, "press Kazakhstan and say what was chosen", "/menu")
    assert r.answer == "Kazakhstan" and 'link "Lithuania"' in actor.seen[0] and 'link "Two"' not in actor.seen[0], r.reason
    eng.close()


def test_a_link_within_a_long_page_is_read_from_where_it_leads(tmp_path, site, monkeypatch):  # noqa: F811
    lines = [f"Line {i} of the match report" for i in range(1400)]
    text = "\n".join(["Quarterfinals (see below)", *lines[:700], "<a name=qf></a>", "Quarterfinals", *lines[700:900], "Argentina 2 England 1", *lines[900:]])
    monkeypatch.setitem(fixture.EXTRA_PAGES, "/plain", ("Report", f"<a href='#qf'>Jump</a><pre>{text}</pre>"))
    eng, actor = _eng(tmp_path, [{"steps": [("click", ("link", "Jump"), "")]}, {"steps": [("scroll", None, "down")]}, {"steps": [("scroll", None, "up")]},
                                 {"steps": [("scroll", None, "down")]}, {"done": True, "answer": "2", "evidence": "Argentina 2 England 1"}])
    r = _go(eng, site, "give the goals of the winner", "/plain")
    at = ["Line 705 " in x for x in actor.seen], ["Argentina 2" in x for x in actor.seen]
    assert r.answer == "2" and at == ([False, True, False, True, False], [False, False, True, False, True]), (r.reason, at)
    eng.close()


def test_giving_up_before_anything_was_tried_is_sent_back_once(tmp_path, site):  # noqa: F811
    eng, actor = _eng(tmp_path, [{"done": True, "answer": "1999", "evidence": ""}, {"impossible": "not shown"}, {"impossible": "not shown"}])
    r = _go(eng, site, "when was Marie born?")
    assert not r.ok and "NOT SO FAST" in actor.seen[2] and len(actor.seen) == 3, r.reason
    eng.close()


def test_the_same_step_again_and_again_is_pointed_out(tmp_path, site, monkeypatch):  # noqa: F811
    monkeypatch.setitem(fixture.EXTRA_PAGES, "/t", ("T", "<h1>T</h1><button onclick=\"m.hidden=!m.hidden;o.textContent+=' word'\">Country</button><p id=m hidden>Kazakhstan: 52</p><p id=o></p>"))
    press = {"steps": [("click", ("button", "Country"), "")]}
    eng, actor = _eng(tmp_path, [press, press, press, {"done": True, "answer": "52", "evidence": "Kazakhstan: 52"}])
    r = _go(eng, site, "what is the number of Kazakhstan?", "/t")
    assert r.answer == "52" and ["THE SAME AGAIN" in x for x in actor.seen] == [False, False, True, True], r.reason
    eng.close()


def test_a_sum_of_two_pages_with_both_lines_for_evidence(tmp_path, site, monkeypatch):  # noqa: F811
    monkeypatch.setitem(fixture.EXTRA_PAGES, "/a", ("A", "<h1>Carnivora</h1><p>Mustelidae: 70</p><p>all: 314</p><a href=/b>Next</a>"))
    monkeypatch.setitem(fixture.EXTRA_PAGES, "/b", ("B", "<h1>Primates</h1><p>Cercopithecidae: 166</p>"))
    steps = {"steps": [("click", ("link", "Next"), "")], "keep": ["largest of Carnivora = 70", "species = 314"]}
    for claim, ok in (("236", True), ("237", False)):
        end = {"done": True, "answer": claim, "evidence": "Mustelidae: 70\nCercopithecidae: 166", "keep": ["largest of Primates = 166"]}
        eng, actor = _eng(tmp_path / claim, [steps, end, {"impossible": "x"}])
        r = _go(eng, site, "add the largest family of Carnivora and that of Primates", "/a")
        assert r.ok == ok and not r.learned and (not ok or r.answer == claim and actor.checked == 1), r.reason
        eng.close()


def test_minutes_between_two_times_may_be_given_as_a_clock_writes_them(tmp_path, site, monkeypatch):  # noqa: F811
    monkeypatch.setitem(fixture.EXTRA_PAGES, "/f", ("F", "<h1>Train 506</h1><p>San Francisco 7:20a</p><p>Palo Alto 7:59a</p>"))
    eng, _ = _eng(tmp_path, [{"done": True, "worked": ":39", "how": "difference", "of": ["7:59a", "7:20a"], "evidence": ""}])
    r = _go(eng, site, "how many minutes does train 506 take?", "/f")
    assert r.answer == "39", r.reason
    eng.close()
