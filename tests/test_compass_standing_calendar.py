"""A day clicked in a calendar that stands on the page, and a list whose address has the site's own number for what was chosen."""
from __future__ import annotations

import calendar
from datetime import date, timedelta

import pytest

from tests.test_compass_actions import Actor, _eng
from tests.test_compass_presets import _again
from tests.test_compass_replay_waits import LONG, site  # noqa: F401

pytestmark = pytest.mark.filterwarnings("ignore")

PORTS = {"Bainbridge": "3", "Seattle": "7", "Clinton": "5", "Mukilteo": "14"}
ASK = "What does the ferry cost from {} to {} {}"


def _month(y, m, on, extra=""):
    first, n = calendar.monthrange(y, m)
    cells = ["<td></td>"] * first + [f"<td{' style=background:gold' if on == date(y, m, d) else ''}><a href='/?{extra}on={date(y, m, d)}'>{d}</a></td>" for d in range(1, n + 1)]
    before, after = date(y, m, 1) - timedelta(1), date(y, m, n) + timedelta(1)
    return (f"<table><tr><td><a title='previous month' href='/?show={before}'>&lt;</a></td><td colspan=5>{calendar.month_name[m]} {y}</td><td><a title='next month' href='/?show={after}'>&gt;</a></td></tr>"
            + "".join("<tr>" + "".join(cells[i:i + 7]) + "</tr>" for i in range(0, len(cells), 7)) + "</table>")


def _ferry(two=False, shut=None):
    def page(path, q, cookie):
        if path == "/fare":
            names = {v: k for k, v in PORTS.items()}
            return f"<h1>Fares</h1>{LONG}<p>Your trip: {names[q['depterm']]} to {names[q['arrterminal']]} on {q['tripdate']}</p>"
        on = date.fromisoformat(q["on"]) if q.get("on") else None
        show = on or date.fromisoformat(q.get("show") or str(date.today()))
        cal = _month(show.year, show.month, on)
        if shut:
            cal = cal.replace(f"<a href='/?on={shut}'>{shut.day}</a>", f"<span class=disabled>{shut.day}</span>")
        lists = "".join(f"<select name='{n}' id={i}><option value=''>Choose" + "".join(f"<option value={v}>{k}" for k, v in PORTS.items()) + "</select>" for n, i in (("ctl$ddlDeptermList", "a"), ("ctl$ddlArrterminalList", "b")))
        return (f"<h1>Fares</h1>{cal}{_month(2030, 1, None, 'x=1&') if two else ''}<p>Chosen: {on or 'no day yet'}</p>{lists}"
                f"<button onclick=\"location='/fare?tripdate={(on or date(1999, 1, 1)).strftime('%Y%m%d')}&depterm='+a.value+'&arrterminal='+b.value\">Get fares</button>")
    return page


def _learned(tmp_path, srv, day="today"):
    today = date.today()
    said = f"Bainbridge to Seattle on {today:%Y%m%d}"
    actor = Actor([{"steps": [("click", ("link", str(today.day)), "")]},
                   {"steps": [("choose", ("combobox", "ctl$ddlDeptermList"), "Bainbridge"), ("choose", ("combobox", "ctl$ddlArrterminalList"), "Seattle"), ("click", ("button", "Get fares"), "")]},
                   {"done": True, "answer": said, "evidence": f"Your trip: {said}", "params": {"from": "Bainbridge", "to": "Seattle"}}])
    eng = _eng(tmp_path, actor)
    r = eng.act(ASK.format("Bainbridge", "Seattle", day), srv.url + "/", fallback=False)
    assert r.ok, (r.reason, r.metadata.get("trace"))
    srv.log.clear()
    return eng, actor, r.learned


def test_another_trip_on_another_day(tmp_path, site):  # noqa: F811
    eng, actor, learned = _learned(tmp_path, srv := site(_ferry()))
    today, later = date.today(), date.today() + timedelta(40)
    assert learned
    assert _again(eng, actor, srv, ASK.format("Mukilteo", "Clinton", "today")) == f"Mukilteo to Clinton on {today:%Y%m%d}"
    assert _again(eng, actor, srv, ASK.format("Seattle", "Clinton", f"{later.day} {calendar.month_name[later.month]} {later.year}")) == f"Seattle to Clinton on {later:%Y%m%d}"
    assert _again(eng, actor, srv, ASK.format("Seattle", "Atlantis", "today")) == ""
    eng.close()


def test_with_two_calendars_nobody_knows_which(tmp_path, site):  # noqa: F811
    eng, _, learned = _learned(tmp_path, site(_ferry(two=True)))
    assert not learned
    eng.close()


def test_a_day_that_cannot_be_picked(tmp_path, site):  # noqa: F811
    shut = date.today() + timedelta(1)
    eng, actor, _ = _learned(tmp_path, srv := site(_ferry(shut=shut)))
    assert _again(eng, actor, srv, ASK.format("Mukilteo", "Clinton", "tomorrow")) == "" and "/fare" not in [p for _, p in srv.log]
    eng.close()


def test_a_list_that_the_page_locks_on_the_only_choice(tmp_path, site):  # noqa: F811
    """From Bainbridge boats go to Seattle only: the page chooses it and lets nobody change it. From Clinton there are two."""
    goes = {"Bainbridge": ["Seattle"], "Mukilteo": ["Clinton"], "Clinton": ["Mukilteo", "Seattle"]}

    def page(path, q, cookie):
        if path == "/fare":
            return f"<h1>Fares</h1>{LONG}<p>Your trip: {q['a']} to {q['b']}</p>"
        a = q.get("a", "")
        to = goes.get(a, [])
        first = "" if len(to) == 1 else "<option value=''>Choose"
        return ("<h1>Fares</h1><select aria-label=Departing id=a onchange=\"location='/?a='+a.value\"><option value=''>Choose" + "".join(f"<option{' selected' if x == a else ''}>{x}" for x in goes)
                + f"</select><select aria-label=Arriving id=b{' disabled' if len(to) == 1 else ''}>{first}{''.join(f'<option>{x}' for x in to)}</select>"
                "<button onclick=\"location='/fare?a='+a.value+'&b='+b.value\">Get fares</button>")
    srv = site(page)
    ask = "What does the ferry cost from {} to {}"
    actor = Actor([{"steps": [("choose", ("combobox", "Departing"), "Bainbridge")]}, {"steps": [("click", ("button", "Get fares"), "")]},
                   {"done": True, "answer": "Bainbridge to Seattle", "evidence": "Your trip: Bainbridge to Seattle", "params": {"from": "Bainbridge", "to": "Seattle"}}])
    eng = _eng(tmp_path, actor)
    assert eng.act(ask.format("Bainbridge", "Seattle"), srv.url + "/", fallback=False).learned
    srv.log.clear()
    assert _again(eng, actor, srv, ask.format("Mukilteo", "Clinton")) == "Mukilteo to Clinton"
    assert _again(eng, actor, srv, ask.format("Clinton", "Seattle")) == "Clinton to Seattle"
    srv.log.clear()
    assert _again(eng, actor, srv, ask.format("Mukilteo", "Seattle")) == "" and "/fare" not in [p for _, p in srv.log]  # it stands on Clinton
    eng.close()
