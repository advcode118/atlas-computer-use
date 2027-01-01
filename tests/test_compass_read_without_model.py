"""Replaying saved routes to read the answer without calling a model, plus counter-tests that must refuse."""
from __future__ import annotations

import json
import sqlite3

import pytest

from benchmarks.actions_v1 import fixture
from compass import Compass
from compass.act_runner import ActionRunner
from tests.test_compass_actions import Actor

pytestmark = pytest.mark.filterwarnings("ignore")


@pytest.fixture
def site():
    fx = fixture.ShopFixture()
    yield fx
    fx.close()


def _replay_only(eng: Compass, task: str, url: str):
    """Run saved-only replay with no model calls allowed."""
    return ActionRunner(eng).run(
        task,
        url,
        commit_approved=True,
        fallback=False,
        fallback_runner=None,
        learn=False,
        saved_only=True,
        max_time_s=30.0,
    )


def _no_model(**kw):
    raise AssertionError(f"unexpected model call: {kw.get('tag')}")


# ---- 1. ID-pinned table row when table row count changes -----------------------------------------------------


def _tax_page(out_path: str, table_id: str, rows_by_salary: dict[str, str], fourth_col_by_salary: dict[str, str]) -> str:
    payload = json.dumps({"rows": rows_by_salary, "col": fourth_col_by_salary})
    tid = f" id={table_id}" if table_id else ""
    return (
        "<h1>Salary Calculator</h1>"
        f"<form action={out_path}><input name=salary aria-label=Salary>"
        "<button type=submit>Calculate</button></form>"
        f"<table{tid}><thead><tr><th>Item</th><th>Pct</th><th>Yearly</th><th id=c4>Monthly</th><th>Weekly</th></tr></thead>"
        "<tbody id=tb></tbody><tfoot><tr><td>Notes</td><td></td><td></td><td></td><td></td></tr></tfoot></table>"
        f"<script>var D={payload};var s=new URLSearchParams(location.search).get('salary')||'';"
        "if(D.rows[s]){document.getElementById('c4').textContent=D.col[s]||'Monthly';"
        "document.getElementById('tb').innerHTML=D.rows[s];}</script>"
    )


def test_id_pinned_table_row_reads_when_row_count_changes(tmp_path, site, monkeypatch):
    rows_37500 = (
        "<tr id=row-gross><td>Gross</td><td>100%</td><td>£37,500.00</td><td class=mth><span>£3,125.00</span></td><td>£721.15</td></tr>"
        "<tr id=row-tax><td>Tax</td><td>18.6%</td><td>£6,978.60</td><td class=mth><span>£581.55</span></td><td>£134.20</td></tr>"
        "<tr id=row-net-pay><td>Net Wage</td><td>81.4%</td><td>£30,521.40</td><td class=mth><span>£2,543.45</span></td><td>£586.95</td></tr>"
    )
    rows_46850 = (
        "<tr id=row-gross><td>Gross</td><td>100%</td><td>£46,850.00</td><td class=mth><span>£3,904.17</span></td><td>£900.96</td></tr>"
        "<tr id=row-tax><td>Basic Tax</td><td>15.0%</td><td>£7,027.50</td><td class=mth><span>£585.63</span></td><td>£135.14</td></tr>"
        "<tr id=row-higher><td>Higher Tax</td><td>5.5%</td><td>£2,569.10</td><td class=mth><span>£214.09</span></td><td>£49.41</td></tr>"
        "<tr id=row-net-pay><td>Net Wage</td><td>79.5%</td><td>£37,253.40</td><td class=mth><span>£3,104.45</span></td><td>£716.41</td></tr>"
    )
    html = _tax_page("/tax-out", "", {"37500": rows_37500, "46850": rows_46850}, {})
    monkeypatch.setitem(fixture.EXTRA_PAGES, "/tax", ("Tax", html))
    monkeypatch.setitem(fixture.EXTRA_PAGES, "/tax-out", ("Tax", html))

    db = tmp_path / "tax.sqlite"
    actor = Actor([
        {"steps": [("fill", ("textbox", "Salary"), "37500"), ("click", ("button", "Calculate"), "")]},
        {
            "done": True,
            "answer": "£2,543.45",
            "evidence": "Net Wage 81.4% £30,521.40 £2,543.45 £586.95",
            "params": {"salary": "37500"},
        },
    ])
    task_t = "On {url}/tax for salary £{s}, what is the monthly net wage?"
    eng = Compass(db_path=db, complete=actor)
    try:
        r0 = eng.act(task_t.format(url=site.url, s="37500"), f"{site.url}/tax", commit_approved=True, fallback=False)
        assert r0.answer == "£2,543.45" and r0.learned
    finally:
        eng.close()

    # Sibling with 4 rows instead of 3 replays without a model.
    eng2 = Compass(db_path=db, complete=_no_model)
    try:
        r1 = _replay_only(eng2, task_t.format(url=site.url, s="46850"), f"{site.url}/tax")
        assert (r1.status, r1.answer, r1.model_calls) == ("verified", "£3,104.45", 0), r1
    finally:
        eng2.close()

    # Pre-fix saved route that still recorded `el.rows = 3` also replays without a model on the 4-row table.
    con = sqlite3.connect(db)
    sid, bj = con.execute("SELECT skill_id, body_json FROM action_skills").fetchone()
    sk = json.loads(bj)
    assert "rows" not in sk["answer"]["el"]
    sk["answer"]["el"]["rows"] = 3
    con.execute("UPDATE action_skills SET body_json = ? WHERE skill_id = ?", (json.dumps(sk), sid))
    con.commit()
    con.close()

    eng3 = Compass(db_path=db, complete=_no_model)
    try:
        r2 = _replay_only(eng3, task_t.format(url=site.url, s="46850"), f"{site.url}/tax")
        assert (r2.status, r2.answer, r2.model_calls) == ("verified", "£3,104.45", 0), r2
    finally:
        eng3.close()


@pytest.mark.parametrize("bad_kind", ["wrong_col", "wrong_row_label", "positional_no_id"])
def test_id_pinned_table_row_counter_refuses_wrong_structure(tmp_path, site, monkeypatch, bad_kind):
    if bad_kind == "positional_no_id":
        rows_learn = (
            "<tr><td>Year 1</td><td>10%</td><td>£1,000.00</td><td><span>£100.00</span></td><td>£20.00</td></tr>"
            "<tr><td>Year 2</td><td>20%</td><td>£2,000.00</td><td><span>£200.00</span></td><td>£40.00</td></tr>"
            "<tr><td>Year 3</td><td>30%</td><td>£3,000.00</td><td><span>£300.00</span></td><td>£60.00</td></tr>"
        )
        # Tempting wrong value £300.00 still sits in row 3 while final row is £400.00!
        rows_bad = (
            "<tr><td>Year 1</td><td>10%</td><td>£1,000.00</td><td><span>£100.00</span></td><td>£20.00</td></tr>"
            "<tr><td>Year 2</td><td>20%</td><td>£2,000.00</td><td><span>£200.00</span></td><td>£40.00</td></tr>"
            "<tr><td>Year 3</td><td>30%</td><td>£3,000.00</td><td><span>£300.00</span></td><td>£60.00</td></tr>"
            "<tr><td>Year 4</td><td>40%</td><td>£4,000.00</td><td><span>£400.00</span></td><td>£80.00</td></tr>"
        )
        html = _tax_page("/sched-out", "sched", {"37500": rows_learn, "46850": rows_bad}, {})
        start_path, out_path = "/sched", "/sched-out"
        ans, ev = "£300.00", "Year 3 30% £3,000.00 £300.00 £60.00"
        task_t = f"On {site.url}{start_path} for salary £{{s}}, what is the final monthly amount?"
    else:
        rows_learn = (
            "<tr id=row-gross><td>Gross</td><td>100%</td><td>£37,500.00</td><td class=mth><span>£3,125.00</span></td><td>£721.15</td></tr>"
            "<tr id=row-tax><td>Tax</td><td>18.6%</td><td>£6,978.60</td><td class=mth><span>£581.55</span></td><td>£134.20</td></tr>"
            "<tr id=row-net-pay><td>Net Wage</td><td>81.4%</td><td>£30,521.40</td><td class=mth><span>£2,543.45</span></td><td>£586.95</td></tr>"
        )
        if bad_kind == "wrong_col":
            rows_bad = (
                "<tr id=row-gross><td>Gross</td><td>100%</td><td>£46,850.00</td><td class=mth><span>£900.96</span></td><td>£3,904.17</td></tr>"
                "<tr id=row-extra><td>Extra</td><td>5%</td><td>£2,000.00</td><td class=mth><span>£38.46</span></td><td>£166.67</td></tr>"
                "<tr id=row-tax><td>Tax</td><td>15%</td><td>£7,000.00</td><td class=mth><span>£134.62</span></td><td>£583.33</td></tr>"
                "<tr id=row-net-pay><td>Net Wage</td><td>79.5%</td><td>£37,253.40</td><td class=mth><span>£716.41</span></td><td>£3,104.45</td></tr>"
            )
            cols = {"46850": "Weekly"}
        else:
            rows_bad = (
                "<tr id=row-extra><td>Extra</td><td>5%</td><td>£2,000.00</td><td class=mth><span>£166.67</span></td><td>£38.46</td></tr>"
                "<tr id=row-tax><td>Tax</td><td>15%</td><td>£7,000.00</td><td class=mth><span>£583.33</span></td><td>£134.62</td></tr>"
                "<tr id=row-other><td>Other</td><td>1%</td><td>£400.00</td><td class=mth><span>£33.33</span></td><td>£7.69</td></tr>"
                "<tr id=row-net-pay><td>Gross Pay</td><td>100%</td><td>£46,850.00</td><td class=mth><span>£3,904.17</span></td><td>£900.96</td></tr>"
            )
            cols = {}
        html = _tax_page("/tax-out", "", {"37500": rows_learn, "46850": rows_bad}, cols)
        start_path, out_path = "/tax", "/tax-out"
        ans, ev = "£2,543.45", "Net Wage 81.4% £30,521.40 £2,543.45 £586.95"
        task_t = f"On {site.url}{start_path} for salary £{{s}}, what is the monthly net wage?"

    monkeypatch.setitem(fixture.EXTRA_PAGES, start_path, ("Calc", html))
    monkeypatch.setitem(fixture.EXTRA_PAGES, out_path, ("Calc", html))
    db = tmp_path / f"bad_{bad_kind}.sqlite"
    actor = Actor([
        {"steps": [("fill", ("textbox", "Salary"), "37500"), ("click", ("button", "Calculate"), "")]},
        {"done": True, "answer": ans, "evidence": ev, "params": {"salary": "37500"}},
    ])
    eng = Compass(db_path=db, complete=actor)
    try:
        assert eng.act(task_t.format(s="37500"), f"{site.url}{start_path}", commit_approved=True, fallback=False).learned
    finally:
        eng.close()
    if bad_kind == "positional_no_id":
        con = sqlite3.connect(db)
        sk = json.loads(con.execute("SELECT body_json FROM action_skills").fetchone()[0])
        con.close()
        assert sk["answer"]["el"].get("rows") == 3, sk["answer"]["el"]

    eng2 = Compass(db_path=db, complete=_no_model)
    try:
        r = _replay_only(eng2, task_t.format(s="46850"), f"{site.url}{start_path}")
        assert r.status != "verified" and r.answer is None, r
    finally:
        eng2.close()


# ---- 2. `headed` check with `{param}` inside `spec["answer"]` and dash separator in `post` -------------------


def test_headed_answer_with_param_and_dash_separator_replays_without_model(tmp_path, site, monkeypatch):
    form = (
        "<h1>Search help</h1><form action=/act-res>"
        "<input name=q aria-label=Title><input name=y aria-label=Year>"
        "<button type=submit>Search</button></form>"
    )
    res_html = (
        "<h1>Search help</h1><div id=out></div>"
        "<script>var p=new URLSearchParams(location.search),q=p.get('q')||'',y=p.get('y')||'';"
        "var n=(y==='1976')?'39/1976':'27/1965';"
        "document.getElementById('out').innerHTML='<h2>Act No. '+n+' - '+q+', '+y+'</h2><p>1 result</p>';</script>"
    )
    monkeypatch.setitem(fixture.EXTRA_PAGES, "/acts", ("Acts", form))
    monkeypatch.setitem(fixture.EXTRA_PAGES, "/act-res", ("Acts", res_html))

    db = tmp_path / "acts.sqlite"
    task_t = f"On {site.url}/acts, what is the number of the {{title}} of {{year}}?"
    actor = Actor([
        {"steps": [("fill", ("textbox", "Title"), "Wildlife Act"), ("fill", ("textbox", "Year"), "1976"), ("click", ("button", "Search"), "")]},
        {"done": True, "answer": "39/1976", "evidence": "Act No. 39/1976 - Wildlife Act, 1976", "params": {"title": "Wildlife Act", "year": "1976"}},
    ])
    eng = Compass(db_path=db, complete=actor)
    try:
        r0 = eng.act(task_t.format(title="Wildlife Act", year="1976"), f"{site.url}/acts", commit_approved=True, fallback=False)
        assert r0.answer == "39/1976" and r0.learned
    finally:
        eng.close()

    eng2 = Compass(db_path=db, complete=_no_model)
    try:
        r1 = _replay_only(eng2, task_t.format(title="Succession Act", year="1965"), f"{site.url}/acts")
        assert (r1.status, r1.answer, r1.model_calls) == ("verified", "27/1965", 0), r1
    finally:
        eng2.close()


def test_headed_answer_with_param_counter_refuses_mismatched_heading(tmp_path, site, monkeypatch):
    form = (
        "<h1>Search help</h1><form action=/act-res>"
        "<input name=q aria-label=Title><input name=y aria-label=Year>"
        "<button type=submit>Search</button></form>"
    )
    # On 1965, a tempting echo paragraph says Succession Act while the actual H2 heading names Finance Act!
    res_html = (
        "<h1>Search help</h1><div id=out></div>"
        "<script>var p=new URLSearchParams(location.search),q=p.get('q')||'',y=p.get('y')||'';"
        "document.getElementById('out').innerHTML=(y==='1976')"
        "?'<h2>Act No. 39/1976 - '+q+', '+y+'</h2><p>1 result</p>'"
        ":'<h2>Act No. 99/1965 - Finance Act, 1965</h2><p>Act No. 99/1965 - Succession Act, 1965</p>';</script>"
    )
    monkeypatch.setitem(fixture.EXTRA_PAGES, "/acts", ("Acts", form))
    monkeypatch.setitem(fixture.EXTRA_PAGES, "/act-res", ("Acts", res_html))

    db = tmp_path / "acts_bad.sqlite"
    task_t = f"On {site.url}/acts, what is the number of the {{title}} of {{year}}?"
    actor = Actor([
        {"steps": [("fill", ("textbox", "Title"), "Wildlife Act"), ("fill", ("textbox", "Year"), "1976"), ("click", ("button", "Search"), "")]},
        {"done": True, "answer": "39/1976", "evidence": "Act No. 39/1976 - Wildlife Act, 1976", "params": {"title": "Wildlife Act", "year": "1976"}},
    ])
    eng = Compass(db_path=db, complete=actor)
    try:
        assert eng.act(task_t.format(title="Wildlife Act", year="1976"), f"{site.url}/acts", commit_approved=True, fallback=False).learned
    finally:
        eng.close()

    eng2 = Compass(db_path=db, complete=_no_model)
    try:
        r1 = _replay_only(eng2, task_t.format(title="Succession Act", year="1965"), f"{site.url}/acts")
        assert r1.status != "verified" and r1.answer is None, r1
    finally:
        eng2.close()


# ---- 3. Two-line answer + label evidence (`line_above` & `adjacent_pair`) ------------------------------------


def _credits_html(title: str, items: list[tuple[str, str]]) -> str:
    lis = "".join(f"<li><div><span><p>{who}</p><p>{role}</p></span></div></li>" for who, role in items)
    return f"<header><h1>{title}</h1></header><main><section id=crew_editing><ol class='people credits'>{lis}</ol></section></main>"


def test_two_line_answer_and_label_replays_without_model(tmp_path, site, monkeypatch):
    monkeypatch.setitem(fixture.EXTRA_PAGES, "/films", ("Films", "<h1>Films</h1><a href=/film/the-third-man>The Third Man</a> <a href=/film/brief-encounter>Brief Encounter</a>"))
    monkeypatch.setitem(fixture.EXTRA_PAGES, "/film/the-third-man", ("Film", _credits_html("The Third Man", [("Peter Taylor", "Assistant Editor"), ("Oswald Hafenrichter", "Editor"), ("Sam Smith", "Sound Editor")])))
    monkeypatch.setitem(fixture.EXTRA_PAGES, "/film/brief-encounter", ("Film", _credits_html("Brief Encounter", [("Jack Harris", "Editor"), ("Pat Jones", "Assistant Editor")])))

    db = tmp_path / "crew.sqlite"
    task_t = f"On {site.url}/films, who is credited as Editor of the film {{film}}?"
    actor = Actor([
        {"steps": [("click", ("link", "The Third Man"), "")]},
        {"done": True, "answer": "Oswald Hafenrichter", "evidence": "Oswald Hafenrichter\n\nEditor", "params": {"film": "The Third Man"}},
    ])
    eng = Compass(db_path=db, complete=actor)
    try:
        r0 = eng.act(task_t.format(film="The Third Man"), f"{site.url}/films", commit_approved=True, fallback=False)
        assert r0.answer == "Oswald Hafenrichter" and r0.learned
    finally:
        eng.close()

    # Newly learned route uses `under: "Editor"`, so both exact and sibling (different list position) pass with 0 calls.
    eng2 = Compass(db_path=db, complete=_no_model)
    try:
        r_ex = _replay_only(eng2, task_t.format(film="The Third Man"), f"{site.url}/films")
        assert (r_ex.status, r_ex.answer, r_ex.model_calls) == ("verified", "Oswald Hafenrichter", 0), r_ex
        r_sib = _replay_only(eng2, task_t.format(film="Brief Encounter"), f"{site.url}/films")
        assert (r_sib.status, r_sib.answer, r_sib.model_calls) == ("verified", "Jack Harris", 0), r_sib
    finally:
        eng2.close()

    # Pre-fix saved spec (`pre="", post=" Editor"`, no `under`, with `el`) also replays exact via `adjacent_pair`.
    con = sqlite3.connect(db)
    sid, bj = con.execute("SELECT skill_id, body_json FROM action_skills").fetchone()
    sk = json.loads(bj)
    sk["answer"].pop("under", None)
    sk["answer"]["pre"] = ""
    sk["answer"]["post"] = " Editor"
    con.execute("UPDATE action_skills SET body_json = ? WHERE skill_id = ?", (json.dumps(sk), sid))
    con.commit()
    con.close()

    eng3 = Compass(db_path=db, complete=_no_model)
    try:
        r_old = _replay_only(eng3, task_t.format(film="The Third Man"), f"{site.url}/films")
        assert (r_old.status, r_old.answer, r_old.model_calls) == ("verified", "Oswald Hafenrichter", 0), r_old
    finally:
        eng3.close()


def test_two_line_answer_and_label_counter_refuses_ambiguous_or_wrong_role(tmp_path, site, monkeypatch):
    monkeypatch.setitem(fixture.EXTRA_PAGES, "/films", ("Films", "<h1>Films</h1><a href=/film/the-third-man>The Third Man</a> <a href=/film/two-editors>Two Editors</a>"))
    monkeypatch.setitem(fixture.EXTRA_PAGES, "/film/the-third-man", ("Film", _credits_html("The Third Man", [("Peter Taylor", "Assistant Editor"), ("Oswald Hafenrichter", "Editor"), ("Sam Smith", "Sound Editor")])))
    monkeypatch.setitem(fixture.EXTRA_PAGES, "/film/two-editors", ("Film", _credits_html("Two Editors", [("Alice Jones", "Editor"), ("Bob Roe", "Editor")])))

    db = tmp_path / "crew_bad.sqlite"
    task_t = f"On {site.url}/films, who is credited as Editor of the film {{film}}?"
    actor = Actor([
        {"steps": [("click", ("link", "The Third Man"), "")]},
        {"done": True, "answer": "Oswald Hafenrichter", "evidence": "Oswald Hafenrichter\n\nEditor", "params": {"film": "The Third Man"}},
    ])
    eng = Compass(db_path=db, complete=actor)
    try:
        assert eng.act(task_t.format(film="The Third Man"), f"{site.url}/films", commit_approved=True, fallback=False).learned
    finally:
        eng.close()

    # Counter-test 1: two different Editors on sibling film -> must refuse.
    eng2 = Compass(db_path=db, complete=_no_model)
    try:
        r_two = _replay_only(eng2, task_t.format(film="Two Editors"), f"{site.url}/films")
        assert r_two.status != "verified" and r_two.answer is None, r_two
    finally:
        eng2.close()

    # Counter-test 2: pre-fix spec (`post=" Editor"` + `el`), where the element now holds a Sound Editor -> must refuse.
    con = sqlite3.connect(db)
    sid, bj = con.execute("SELECT skill_id, body_json FROM action_skills").fetchone()
    sk = json.loads(bj)
    sk["answer"].pop("under", None)
    sk["answer"]["pre"] = ""
    sk["answer"]["post"] = " Editor"
    con.execute("UPDATE action_skills SET body_json = ? WHERE skill_id = ?", (json.dumps(sk), sid))
    con.commit()
    con.close()

    monkeypatch.setitem(fixture.EXTRA_PAGES, "/film/the-third-man", ("Film", _credits_html("The Third Man", [("Peter Taylor", "Assistant Editor"), ("Jane Doe", "Sound Editor"), ("Sam Smith", "Sound Editor")])))
    eng3 = Compass(db_path=db, complete=_no_model)
    try:
        r_wrong_role = _replay_only(eng3, task_t.format(film="The Third Man"), f"{site.url}/films")
        assert r_wrong_role.status != "verified" and r_wrong_role.answer is None, r_wrong_role
    finally:
        eng3.close()


# ---- 4. `over`-pinned line with exact `<pre_label>: <num> <post_label>:` -------------------------------------


def _season_html(year: str, prelim: str, gf_heading: str, gf_row: str) -> str:
    return (
        f"<h1>{year} Season Scores</h1>"
        "<table>"
        "<tr><td colspan=4><b>Preliminary Final</b></td></tr>"
        f"{prelim}"
        f"<tr><td colspan=4><b>{gf_heading}</b></td></tr>"
        f"{gf_row}"
        "</table>"
    )


def _match_row(team: str, scores: str, total: str, info: str) -> str:
    return f"<tr><td>{team}</td><td>{scores}</td><td>{total}</td><td>{info}</td></tr>"


def test_over_pinned_line_reads_framed_number_without_model(tmp_path, site, monkeypatch):
    monkeypatch.setitem(fixture.EXTRA_PAGES, "/seasons", ("Seasons", "<h1>Seasons</h1><a href=/season-1970>1970</a> <a href=/season-1956>1956</a>"))
    monkeypatch.setitem(fixture.EXTRA_PAGES, "/season-1970", ("1970", _season_html(
        "1970",
        _match_row("Carlton", "3.2 6.4 9.6 12.8", "80", "Sat 19-Sep-1970 2:30 PM <b>Att: </b>90,000 <b>Venue:</b> M.C.G."),
        "Grand Final",
        _match_row("Collingwood", "4.8 10.13 13.16 14.17", "101", "Sat 26-Sep-1970 2:30 PM <b>Att: </b>121,696 <b>Venue:</b> M.C.G."),
    )))
    monkeypatch.setitem(fixture.EXTRA_PAGES, "/season-1956", ("1956", _season_html(
        "1956",
        # Tempting wrong row with the learned team name Collingwood!
        _match_row("Collingwood", "6.1 6.1 11.5 15.6", "96", "Sat 08-Sep-1956 2:30 PM <b>Att: </b>94,104 <b>Venue:</b> M.C.G."),
        "Grand Final",
        _match_row("Melbourne", "2.4 6.11 10.16 17.19", "121", "Sat 15-Sep-1956 2:50 PM <b>Att: </b>115,902 <b>Venue:</b> M.C.G."),
    )))

    db = tmp_path / "gf.sqlite"
    task_t = f"On {site.url}/seasons, what was the attendance at the {{year}} VFL Grand Final?"
    actor = Actor([
        {"steps": [("click", ("link", "1970"), "")]},
        {
            "done": True,
            "answer": "121,696",
            "evidence": "Collingwood 4.8 10.13 13.16 14.17 101 Sat 26-Sep-1970 2:30 PM Att: 121,696 Venue: M.C.G.",
            "params": {"year": "1970"},
        },
    ])
    eng = Compass(db_path=db, complete=actor)
    try:
        r0 = eng.act(task_t.format(year="1970"), f"{site.url}/seasons", commit_approved=True, fallback=False)
        assert r0.answer == "121,696" and r0.learned
    finally:
        eng.close()

    eng2 = Compass(db_path=db, complete=_no_model)
    try:
        r1 = _replay_only(eng2, task_t.format(year="1956"), f"{site.url}/seasons")
        assert (r1.status, r1.answer, r1.model_calls) == ("verified", "115,902", 0), r1
    finally:
        eng2.close()


@pytest.mark.parametrize("bad_case", ["missing_att", "wrong_pre_label", "wrong_post_label", "wrong_year"])
def test_over_pinned_line_counter_refuses_tempting_wrong_row_or_label(tmp_path, site, monkeypatch, bad_case):
    bad_info = {
        "missing_att": "Sat 15-Sep-1956 2:50 PM <b>Venue:</b> M.C.G.",
        "wrong_pre_label": "Sat 15-Sep-1956 Rnd <b>Att: </b>88,000 <b>Venue:</b> M.C.G.",
        "wrong_post_label": "Sat 15-Sep-1956 2:50 PM <b>Att: </b>88,000 <b>Capacity:</b> 100,000",
        "wrong_year": "Sat 15-Sep-1955 2:50 PM <b>Att: </b>88,000 <b>Venue:</b> M.C.G.",
    }[bad_case]
    monkeypatch.setitem(fixture.EXTRA_PAGES, "/seasons", ("Seasons", "<h1>Seasons</h1><a href=/season-1970>1970</a> <a href=/season-1956>1956</a>"))
    monkeypatch.setitem(fixture.EXTRA_PAGES, "/season-1970", ("1970", _season_html(
        "1970",
        _match_row("Carlton", "3.2 6.4 9.6 12.8", "80", "Sat 19-Sep-1970 2:30 PM <b>Att: </b>90,000 <b>Venue:</b> M.C.G."),
        "Grand Final",
        _match_row("Collingwood", "4.8 10.13 13.16 14.17", "101", "Sat 26-Sep-1970 2:30 PM <b>Att: </b>121,696 <b>Venue:</b> M.C.G."),
    )))
    monkeypatch.setitem(fixture.EXTRA_PAGES, "/season-1956", ("1956", _season_html(
        "1956",
        # Preliminary Final has Collingwood + valid PM Att: 94,104 Venue: M.C.G. as a tempting wrong value!
        _match_row("Collingwood", "6.1 6.1 11.5 15.6", "96", "Sat 08-Sep-1956 2:30 PM <b>Att: </b>94,104 <b>Venue:</b> M.C.G."),
        "Grand Final",
        _match_row("Melbourne", "2.4 6.11 10.16 17.19", "121", bad_info),
    )))

    db = tmp_path / f"gf_bad_{bad_case}.sqlite"
    task_t = f"On {site.url}/seasons, what was the attendance at the {{year}} VFL Grand Final?"
    actor = Actor([
        {"steps": [("click", ("link", "1970"), "")]},
        {
            "done": True,
            "answer": "121,696",
            "evidence": "Collingwood 4.8 10.13 13.16 14.17 101 Sat 26-Sep-1970 2:30 PM Att: 121,696 Venue: M.C.G.",
            "params": {"year": "1970"},
        },
    ])
    eng = Compass(db_path=db, complete=actor)
    try:
        assert eng.act(task_t.format(year="1970"), f"{site.url}/seasons", commit_approved=True, fallback=False).learned
    finally:
        eng.close()

    eng2 = Compass(db_path=db, complete=_no_model)
    try:
        r = _replay_only(eng2, task_t.format(year="1956"), f"{site.url}/seasons")
        assert r.status != "verified" and r.answer is None, r
    finally:
        eng2.close()
