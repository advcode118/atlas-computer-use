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


@pytest.mark.parametrize("task, of, out", [
    ("trip duration in minutes", ["7:59a", "7:20a"], "39"), ("how many minutes longer", ["1 h 25 min", "50 min"], "35"), ("how long is the trip", ["7:59a", "7:20a"], ""),
    ("the time in hours and minutes", ["9:59a", "7:20a"], ""), ("how many minutes longer is the song", ["3:59", "3:20"], ""), ("trip in minutes", ["12:10a", "11:50p"], "")])
def test_times_come_to_minutes_only_where_the_task_says_so(task, of, out):
    assert choose.comes_to("difference", of, task) == out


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
    monkeypatch.setitem(fixture.EXTRA_PAGES, "/clock", ("Clock", "<h1>Clock</h1><p id=t></p><script>(tick=()=>t.textContent='Now '+Math.floor(performance.now()))();setInterval(tick,50)</script>"))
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


LAND = """<h1>Games</h1><label>Land<select id=l><option>-<option>Sweden<option>Mexico<option>Norway<option>Peru</select></label>
<label>Year<select id=y><option>2000<option>2010</select></label><p id=a></p><p id=b></p><script>
const G={Sweden:[19,4],Mexico:[13,19],Norway:[30,6],Peru:[5,7]}, L={Sweden:{2000:79.6,2010:81.5},Mexico:{2000:73.1,2010:75.1}};
const f=()=>{const g=G[l.value]; if(!g) return; a.textContent='Gold medals: '+g[0]; b.textContent='More silver medals: '+g[1]+((L[l.value]||{})[y.value]?' Life: '+L[l.value][y.value]:'')};l.onchange=f;y.onchange=f</script>"""


def _pick(box, value, *keep):
    return {"steps": [("choose", ("combobox", box), value)], "keep": list(keep)}


def test_an_older_fact_makes_no_route_even_where_the_page_shows_the_same_number(tmp_path, site, monkeypatch):  # noqa: F811
    monkeypatch.setitem(fixture.EXTRA_PAGES, "/games", ("Games", LAND))
    eng, _ = _eng(tmp_path, [_pick("Land", "Sweden"), _pick("Land", "Mexico", "gold of Sweden = 19"), {"done": True, "worked": "6", "how": "difference", "of": ["19", "13"], "evidence": ""}])
    r = _go(eng, site, "how many more gold medals has Sweden than Mexico?", "/games")
    assert r.answer == "6" and not r.learned, r.reason
    eng.close()


def test_a_fact_goes_when_another_box_is_changed(tmp_path, site, monkeypatch):  # noqa: F811
    monkeypatch.setitem(fixture.EXTRA_PAGES, "/games", ("Games", LAND))
    end = {"done": True, "worked": "4.5", "how": "difference", "of": ["79.6", "75.1"], "evidence": ""}
    eng, actor = _eng(tmp_path, [_pick("Land", "Sweden"), _pick("Year", "2010", "life in Sweden = 79.6"), _pick("Land", "Mexico"), end, {"impossible": "x"}])
    r = _go(eng, site, "how much longer is life in Sweden than in Mexico in 2010?", "/games")
    assert not r.ok and "- life in Sweden = " not in actor.seen[2], r.answer
    eng.close()


LIFE = """<h1>Life</h1>%s<p id=o></p><script>const L={Sweden:{2000:79.6,2010:81.5},Mexico:{2000:73.1,2010:75.1}};let year=2000,land='';
const f=()=>{o.textContent=L[land]?'Life: '+L[land][year]:''}</script>"""
BOX, GO = "<label>Land<input id=l %s></label>", "<button onclick='land=l.value;f()'>Go</button>"
YEAR = "<button onclick='year=2010;f()'>2010</button>"
LISTS = "".join(f"<select %s onchange='{do};f()'>{''.join(f'<option>{x}' for x in of)}</select>" for do, of in (("land=this.value", ("-", "Sweden", "Mexico")), ("year=this.value", ("2000", "2010"))))
TYPE = [{"steps": [("fill", ("textbox", "Land"), x)]} for x in ("Sweden", "Mexico")]
PRESS = {x: {"steps": [("click", ("button", x), "")]} for x in ("2010", "Go")}


@pytest.mark.parametrize("body, turns, ok", [
    (BOX % "oninput='land=l.value;f()'" + YEAR, [TYPE[0], PRESS["2010"], TYPE[1]], False),
    (BOX % "oninput='land=l.value;f()'" + YEAR, [TYPE[0], TYPE[1], PRESS["2010"]], False),
    (BOX % "" + GO, [TYPE[0], PRESS["Go"], TYPE[1], PRESS["Go"]], True),
    (LISTS % ("", ""), [_pick("", "Sweden"), {"steps": [("choose", ("combobox", "", None), "2010")]}, _pick("", "Mexico")], False),
    (LISTS % (("aria-label=Filter",) * 2), [_pick("Filter", "Sweden"), {"steps": [("choose", ("combobox", "Filter", None), "2010")]}, _pick("Filter", "Mexico")], False),
], ids=["a button sets the year", "a button after the next land", "the same button again", "two lists without a name", "two lists of one name"])
def test_what_is_kept_of_a_fact_once_the_page_is_set_otherwise(tmp_path, site, monkeypatch, body, turns, ok):  # noqa: F811
    monkeypatch.setitem(fixture.EXTRA_PAGES, "/life", ("Life", LIFE % body))
    at = next(i for i, t in enumerate(turns[1:], 1) if t is not PRESS["Go"] or ok and i == 2)
    turns = [{**t, "keep": ["life in Sweden = 79.6"]} if i == at else t for i, t in enumerate(turns)]
    a, out = ("73.1", "6.5") if ok else ("75.1", "4.5")
    eng, actor = _eng(tmp_path, [*turns, {"done": True, "worked": out, "how": "difference", "of": ["79.6", a], "evidence": ""}, {"impossible": "x"}])
    r = _go(eng, site, "how much longer is life in Sweden than in Mexico?", "/life")
    assert r.ok == ok and ("- life in Sweden = " in actor.seen[len(turns)]) == ok, (r.answer, r.reason)
    eng.close()


def test_the_same_number_in_another_box_of_that_name_changes_the_total(tmp_path, site, monkeypatch):  # noqa: F811
    one = lambda n: f"<p>{n}</p><label>Quantity<input id={n} oninput=f()></label>"  # noqa: E731
    monkeypatch.setitem(fixture.EXTRA_PAGES, "/cart3", ("Cart", f"<h1>Cart</h1>{one('apples')}{one('pears')}<p id=t></p><p>Shipping: 3</p>"
                                                                "<script>const f=()=>{t.textContent='Total: '+(7*apples.value+10*pears.value)}</script>"))
    eng, actor = _eng(tmp_path, [{"steps": [("fill", ("textbox", "Quantity"), "2")]}, {"steps": [("fill", ("textbox", "Quantity", None), "2")], "keep": ["total = 14"]},
                                 {"done": True, "worked": "17", "how": "total", "of": ["14", "3"], "evidence": ""}, {"impossible": "x"}])
    r = _go(eng, site, "what do total and shipping come to for 2 apples and 2 pears?", "/cart3")
    assert not r.ok and "Total: 34" in actor.seen[2] and "- total = 14" not in actor.seen[2], r.answer
    eng.close()


def test_a_button_that_is_a_bare_link_outdates_what_was_noted_and_a_jump_link_does_not(tmp_path, site, monkeypatch):  # noqa: F811
    monkeypatch.setitem(fixture.EXTRA_PAGES, "/cart2", ("Cart", "<h1>Cart</h1><p id=t>Total: 5</p><p>Shipping: 3</p><a href='#' onclick=\"t.textContent='Total: 10'\">One more</a> <a href='#s'>Terms</a><p id=s>Nothing else</p>"))
    for link, kept in (("One more", False), ("Terms", True)):
        eng, actor = _eng(tmp_path / link, [{"steps": [("click", ("link", link), "")], "keep": ["total = 5"]}, {"done": True, "worked": "8", "how": "total", "of": ["5", "3"], "evidence": ""}, {"impossible": "x"}])
        r = _go(eng, site, "what do total and shipping come to?", "/cart2")
        assert r.ok == kept and ("- total = 5" in actor.seen[1]) == kept, r.answer
        eng.close()


def test_a_line_that_is_nowhere_proves_no_sum_of_other_facts(tmp_path, site, monkeypatch):  # noqa: F811
    for i, (rooms, line) in enumerate((("<p>Beds: 3</p><p>Baths: 2</p>", "Floors: 5"), ("<p>Beds</p><p>3</p><p>Baths</p><p>2</p>", "Floors: 5 (2013)"), ("<p>Beds</p><p>3</p><p>Baths</p><p>2</p>", "Floors: 5 (3, 2)"))):
        monkeypatch.setitem(fixture.EXTRA_PAGES, "/home", ("Home", f"<h1>Home</h1>{rooms}<p>Floors: 7</p><button>More</button>"))
        eng, _ = _eng(tmp_path / str(i), [{"steps": [("click", ("button", "More"), "")]}, {"done": True, "answer": "5", "evidence": line, "keep": ["beds = 3", "baths = 2"]}, {"impossible": "x"}])
        assert not _go(eng, site, "how many floors has it?", "/home").ok
        eng.close()


def test_one_line_proves_no_sum_of_two_facts(tmp_path, site, monkeypatch):  # noqa: F811
    monkeypatch.setitem(fixture.EXTRA_PAGES, "/flat-a", ("A", "<h1>Flat A</h1><p>Beds: 3</p><p>Baths: 2</p><a href=/flat-b>Flat B</a>"))
    monkeypatch.setitem(fixture.EXTRA_PAGES, "/flat-b", ("B", "<h1>Flat B</h1><p>Beds: 4</p>"))
    eng, _ = _eng(tmp_path, [{"steps": [("click", ("link", "Flat B"), "")], "keep": ["beds of A = 3", "baths of A = 2"]}, {"done": True, "answer": "5", "evidence": "Beds: 3"}, {"impossible": "x"}])
    r = _go(eng, site, "how many beds has the flat with fewer beds?", "/flat-a")
    assert not r.ok, r.answer
    eng.close()


def test_a_bare_link_whose_page_changes_late_outdates_what_was_noted(tmp_path, site, monkeypatch):  # noqa: F811
    monkeypatch.setitem(fixture.EXTRA_PAGES, "/cart4", ("Cart", "<h1>Cart</h1><p id=t>Total: 5</p><p>Shipping: 3</p><a href='#' onclick=\"setTimeout(()=>t.textContent='Total: 10',3000)\">One more</a>"))
    eng, actor = _eng(tmp_path, [{"steps": [("click", ("link", "One more"), "")], "keep": ["total = 5"]}, {"steps": [("wait", None, "3")]}, {"done": True, "worked": "8", "how": "total", "of": ["5", "3"], "evidence": ""}, {"impossible": "x"}])
    r = _go(eng, site, "what do total and shipping come to after one more?", "/cart4")
    assert not r.ok and "- total = 5" not in actor.seen[1], r.answer
    eng.close()


def test_a_switch_pressed_before_the_value_was_typed_keeps_nothing(tmp_path, site, monkeypatch):  # noqa: F811
    monkeypatch.setitem(fixture.EXTRA_PAGES, "/shop2", ("Shop", """<h1>Prices</h1><label>Item<input id=i oninput=f()></label><button onclick="c=1-c;f()">Switch currency</button><p id=o></p>
<script>let c=0;const P={Laptop:[900,800],Mouse:[20,18]},f=()=>{o.textContent=P[i.value]?'Price: '+P[i.value][c]:''}</script>"""))
    switch, item = {"steps": [("click", ("button", "Switch currency"), "")]}, lambda x: {"steps": [("fill", ("textbox", "Item"), x)]}
    eng, actor = _eng(tmp_path, [switch, item("Laptop"), {**item("Mouse"), "keep": ["price of Laptop = 800"]}, switch, {"done": True, "worked": "820", "how": "total", "of": ["800", "20"], "evidence": ""}, {"impossible": "x"}])
    r = _go(eng, site, "what do Laptop and Mouse cost together?", "/shop2")
    assert not r.ok and "- price of Laptop = " in actor.seen[3] and "- price of Laptop = " not in actor.seen[4], r.answer
    eng.close()


def test_plain_links_in_a_shadow_root_do_not_stop_the_reading(tmp_path, site, monkeypatch):  # noqa: F811
    monkeypatch.setitem(fixture.EXTRA_PAGES, "/wall", ("Wall", "<h1>Wall</h1><p>Height: 9 m</p><div id=h></div><script>h.attachShadow({mode:'open'}).innerHTML='<a>Terms</a><li><a>Imprint</a></li><button>OK</button>'</script>"))
    eng, _ = _eng(tmp_path, [{"done": True, "answer": "9 m", "evidence": "Height: 9 m"}])
    r = _go(eng, site, "how high is the wall?", "/wall")
    assert r.answer == "9 m", r.reason
    eng.close()


def test_a_section_after_a_long_paragraph_and_hidden_words_is_read_from_its_heading(tmp_path, site, monkeypatch):  # noqa: F811
    head = "\n".join(f"Line {i} of the match report" for i in range(5000 // 29))
    for cut in (4000, 4900):
        text = head[:cut] + "x" * 3000 + "\nResults\nChampion: Anna\n" + "\n".join(f"Row {i} of the table" for i in range(900))
        assert "Champion: Anna" in excerpt(text, [], 5000, reading=("Results", 1))
    pad = "".join(f"<p>Line {i} of the match report</p>" for i in range(1000))
    monkeypatch.setitem(fixture.EXTRA_PAGES, "/years", ("Years", f"<nav style='display:none'>Results</nav><a href='#y18'>2018</a>{pad}<h2 id=y18>Results</h2><p>Winner: Anna</p>{pad}<h2 id=y19>Results</h2><p>Winner: Bea</p>{pad}"))
    eng, actor = _eng(tmp_path, [{"steps": [("click", ("link", "2018"), "")]}, {"done": True, "answer": "Anna", "evidence": "Winner: Anna"}])
    r = _go(eng, site, "who won in 2018?", "/years")
    assert r.answer == "Anna" and "Winner: Anna" in actor.seen[1] and "Winner: Bea" not in actor.seen[1], r.reason
    eng.close()


def test_every_comma_goes_from_a_number_however_it_is_grouped():
    assert without("14,00,000", ["1,000"]) == "1400000" and without("1,234,567.50", ["1,000"]) == "1234567.50" and without("3,5", ["1,000"]) == "3,5"


def test_a_click_on_an_arrow_without_a_name_says_what_it_did(tmp_path, site, monkeypatch):  # noqa: F811
    """`click link "" -> ok`, over and over, told the model neither which branch of a tree it was nor that the second click closed it again."""
    row = lambda n: f"<li><a href='#' onclick=\"k{n}.hidden=!k{n}.hidden;return false\"><svg width=9 height=9></svg></a> <a href='/c/{n}'>Block {n}</a><ul id=k{n} hidden><li>Part {n}.0</li><li>Part {n}.1</li></ul></li>"  # noqa: E731
    monkeypatch.setitem(fixture.EXTRA_PAGES, "/tree", ("Tree", f"<h1>Tree</h1><ul>{row(1)}{row(2)}</ul>"))
    arrow = {"steps": [("click", ("link", ""), "")]}
    eng, actor = _eng(tmp_path, [arrow, arrow, {"impossible": "x"}, {"impossible": "x"}])
    _go(eng, site, "how many parts has Block 1?", "/tree")
    assert '- click link "" near "Block 1" -> ok; now there: "Part 1.0", "Part 1.1"' in actor.seen[1], actor.seen[1][:900]
    assert '- click link "" near "Block 1" -> ok; no longer there: "Part 1.0", "Part 1.1"' in actor.seen[2], actor.seen[2][:900]
    eng.close()


@pytest.mark.parametrize("part, line, there", [("9", "S60.9 Contusion", False), ("9", "0.9 m", False), ("12", "$12.50", False), ("12", "12.50, or 12 each", True), ("25", "$25.00", True), ("0.9", "0.9 m", True),
                                               ("2005", "27.5.2005", True), ("27", "27.5.2005", True), ("1", "1. Oslo", True), ("9", "There are 9.", True), ("500", "Rs.500", True)])
def test_a_piece_of_a_decimal_proves_nothing(part, line, there):
    """A count of 9 that the model had made itself passed as read, for the page said "S60.9"."""
    from compass.actions import whole_at
    assert (whole_at(part, line) >= 0) == there


@pytest.mark.parametrize("part, line, there", [("2024", "Published: 05.2024", True), ("05", "Published: 05.2024", True), ("1999", "Date: 12.1999", True),
                                               ("2024", "0.2024", False), ("27", "Termin: 27.5.", False), ("27", "Born: 27.05", False)])
def test_month_and_year_in_dotted_date_still_count(part, line, there):
    from compass.actions import whole_at
    assert (whole_at(part, line) >= 0) == there


PORTS = {"EGLL": ("London Heathrow", "83"), "RJTT": ("Tokyo Haneda", "35"), "WSSS": ("Singapore Changi", "22")}


@pytest.mark.parametrize("more, calls", [("", 0), ("<tr><td>RJTT <a href=/port/Singapore>Haneda Heliport</a></td></tr>", None), ("<tr><td>RJTT-2 <a href=/port/Singapore>Haneda Heliport</a></td></tr>", 0)])
def test_a_link_in_the_row_of_the_value_has_another_name_for_another_value(tmp_path, site, monkeypatch, more, calls):  # noqa: F811
    """"London Heathrow" was the link in the row of EGLL; for RJTT it is the one in the row of RJTT, if there is only one."""
    for code, (name, feet) in PORTS.items():
        monkeypatch.setitem(fixture.EXTRA_PAGES, f"/port/{name.split()[0]}", (name, f"<h1>{name}</h1><p>Code: {code}</p><p>Elevation: {feet} ft</p>"))
    rows = "".join(f"<tr><td>{code} <a href=/port/{name.split()[0]}>{name}</a></td></tr>" for code, (name, _) in PORTS.items())
    monkeypatch.setitem(fixture.EXTRA_PAGES, "/ports", ("Airports", f"<h1>Airports</h1><table>{rows}</table>"))
    eng, actor = _eng(tmp_path, [{"steps": [("click", ("link", "London Heathrow"), "")], "params": {"code": "EGLL"}}, {"done": True, "answer": "83", "evidence": "Elevation: 83 ft"}])
    r = _go(eng, site, "open the airport with code EGLL and give its elevation in ft", "/ports")
    assert r.answer == "83" and r.learned, r.metadata
    monkeypatch.setitem(fixture.EXTRA_PAGES, "/ports", ("Airports", f"<h1>Airports</h1><table>{rows}{more}</table>"))
    seen, actor.turns = len(actor.seen), [{"impossible": "x"}] * 4
    r = _go(eng, site, "open the airport with code RJTT and give its elevation in ft", "/ports")
    assert (r.answer, r.model_calls) == ("35", 0) if calls == 0 else r.answer != "22" and len(actor.seen) > seen, (r.answer, r.model_calls, r.reason, r.metadata)
    eng.close()


@pytest.mark.parametrize("case, replay_row, extra_param", [
    ("cut_at_60", "<tr><td>RJTT <a href=/port/Singapore>Details</a> <a href=/port/Tokyo>Tokyo Haneda International Airport Terminal 3 Passenger Hub</a></td></tr>", False),
    ("code_link_and_sibling", "<tr><td><a href=/port/Tokyo>RJTT</a> <a href=/port/Singapore>Alternate</a></td></tr>", False),
    ("action_link", "<tr><td>RJTT <a href=/delete/rjtt>Delete</a></td></tr>", False),
    ("extra_word", "<tr><td>RJTT Annex <a href=/port/Singapore>Haneda Heliport</a></td></tr>", False),
    ("endash_code", "<tr><td>RJTT\u20132 <a href=/port/Singapore>Haneda Heliport</a></td></tr>", False),
    ("wrong_page", "<tr><td>RJTT <a href=/port/Singapore>Haneda</a></td></tr>", False),
    ("two_params", "<tr><td>Japan RJAA <a href=/port/Singapore>Tokyo Narita</a></td></tr>", True),
])
def test_in_its_row_refuses_ambiguous_action_and_wrong_rows(tmp_path, site, monkeypatch, case, replay_row, extra_param):  # noqa: F811
    for code, (name, feet) in PORTS.items():
        monkeypatch.setitem(fixture.EXTRA_PAGES, f"/port/{name.split()[0]}", (name, f"<h1>{name}</h1><p>Elevation: {feet} ft</p>"))
    monkeypatch.setitem(fixture.EXTRA_PAGES, "/delete/rjtt", ("Deleted", "<h1>Deleted RJTT</h1>"))
    learn_row = f"<tr><td>{'Britain ' if extra_param else ''}EGLL <a href=/port/London>London Heathrow</a></td></tr>"
    params = {"country": "Britain", "code": "EGLL"} if extra_param else {"code": "EGLL"}
    ask_learn = f"open the airport {'in Britain ' if extra_param else ''}with code EGLL and give its elevation in ft"
    ask_replay = f"open the airport {'in Japan ' if extra_param else ''}with code RJTT and give its elevation in ft"
    monkeypatch.setitem(fixture.EXTRA_PAGES, "/ports", ("Airports", f"<h1>Airports</h1><table>{learn_row}</table>"))
    eng, actor = _eng(tmp_path, [{"steps": [("click", ("link", "London Heathrow"), "")], "params": params}, {"done": True, "answer": "83", "evidence": "Elevation: 83 ft"}])
    r = eng.act(f"On {site.url}/ports {ask_learn}", f"{site.url}/ports", commit_approved=case != "action_link", fallback=False)
    assert r.answer == "83" and r.learned, r.metadata
    monkeypatch.setitem(fixture.EXTRA_PAGES, "/ports", ("Airports", f"<h1>Airports</h1><table>{learn_row}{replay_row}</table>"))
    actor.turns = [{"impossible": "x"}] * 4
    r2 = eng.act(f"On {site.url}/ports {ask_replay}", f"{site.url}/ports", commit_approved=case != "action_link", fallback=False)
    steps = (r2.metadata.get("trace") or {}).get("steps") or []
    assert not r2.ok and r2.answer != "22", (case, r2.answer, r2.model_calls, r2.reason)
    assert not any(s.get("how") == "in the row of the value" or "/delete/rjtt" in str(s.get("url") or "") for s in steps), steps
    eng.close()


def test_a_number_joined_to_letters_does_not_lose_the_link(tmp_path, site, monkeypatch):  # noqa: F811
    """The task and the link both say "ATSAMD51". The route asked for a link with a "51" of its own, so it never found its own link again."""
    monkeypatch.setitem(fixture.EXTRA_PAGES, "/boards", ("Boards", "<h1>Boards</h1><a href=/b/1>Metro M4 feat. ATSAMD51</a> <a href=/b/2>Metro M4 feat. ATSAMD21</a>"))
    monkeypatch.setitem(fixture.EXTRA_PAGES, "/b/1", ("Metro", "<h1>Metro M4</h1><p>Weight: 20.6 g</p>"))
    eng, _ = _eng(tmp_path, [{"steps": [("click", ("link", "Metro M4 feat. ATSAMD51"), "")], "params": {"board": "Metro M4"}}, {"done": True, "answer": "20.6", "evidence": "Weight: 20.6 g"}])
    for calls in (3, 0):
        r = _go(eng, site, "open the Metro M4 (featuring ATSAMD51, not the ATSAMD21) and give its weight in g", "/boards")
        assert (r.answer, r.model_calls) == ("20.6", calls), (r.reason, r.metadata)
    eng.close()


@pytest.mark.parametrize("said, learn_link, bad_link", [
    ("2025 guide", "Metro Model B2 (2025)", "Feather Model B2025 (2024)"),
    ("1.0.2 release", "Metro - 1.0.2 Release", "Feather - 1.0-2 Release"),
])
def test_said_number_must_not_match_inside_letters_or_wrong_separator(tmp_path, site, monkeypatch, said, learn_link, bad_link):  # noqa: F811
    monkeypatch.setitem(fixture.EXTRA_PAGES, "/boards", ("Boards", f"<h1>Boards</h1><a href=/b/1>{learn_link}</a> <a href=/b/2>{bad_link}</a>"))
    monkeypatch.setitem(fixture.EXTRA_PAGES, "/b/1", ("Metro", "<h1>Metro</h1><p>Weight: 20.6 g</p>"))
    monkeypatch.setitem(fixture.EXTRA_PAGES, "/b/2", ("Feather", "<h1>Feather</h1><p>Weight: 99.9 g</p>"))
    eng, actor = _eng(tmp_path, [{"steps": [("click", ("link", learn_link), "")], "params": {"board": "Metro"}}, {"done": True, "answer": "20.6", "evidence": "Weight: 20.6 g"}])
    r = _go(eng, site, f"open the {said} for Metro and give its weight in g", "/boards")
    assert r.answer == "20.6" and r.learned, r.metadata
    actor.turns = [{"impossible": "x"}] * 4
    r2 = _go(eng, site, f"open the {said} for Feather and give its weight in g", "/boards")
    assert not r2.ok and r2.answer != "99.9", (r2.answer, r2.model_calls, r2.reason)
    eng.close()
