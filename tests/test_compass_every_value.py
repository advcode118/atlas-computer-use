"""Every value of a task has a step of its own, also when the page showed it already. What another task then gets is right, or from the model."""
from __future__ import annotations

import calendar
from datetime import date, timedelta

import pytest

from tests.test_compass_actions import Actor, _eng
from tests.test_compass_replay_waits import LONG, site  # noqa: F401

pytestmark = pytest.mark.filterwarnings("ignore")


def _repeat(tmp_path, srv, steps, answer, evidence, params, first, *others):
    """What each of the other tasks was told without a model, or "", and the pages that were asked for."""
    actor = Actor([*({"steps": s} for s in steps), {"done": True, "answer": answer, "evidence": evidence, "params": params}])
    eng, got = _eng(tmp_path, actor), []
    r = eng.act(first, srv.url + "/", commit_approved=True, fallback=False)
    assert r.ok, (r.reason, r.metadata.get("trace"))
    srv.log.clear()
    for task in others:
        calls, actor.turns = actor.calls, [{"impossible": "asked the model"}]
        r = eng.act(task, srv.url + "/", commit_approved=True, fallback=False)
        got.append(str(r.answer) if r.ok and actor.calls == calls else "")
    eng.close()
    return got, [p for _, p in srv.log if p != "/" and "favicon" not in p]


def _form(title, form, result):
    return lambda p, q, c: f"<h1>{title}</h1>{LONG}" + (result(q) if p == "/got" else f"<form action=/got>{form}</form>" if "<main>" not in form else form)


def _choose(label, *options):
    return f"<label>{label} <select name=x>" + "".join(f"<option value={n}>{o}" for n, o in enumerate(options, 1)) + "</select></label>"


TRIP = "".join(f"<label><input type=radio name=t value={n} {'checked' if n == 1 else ''} onclick=\"{{}}\"> {x}</label>" for n, x in ((1, "Domestic"), (2, "International")))
ZONES = "<option value=1>Zone 1<option value=2>Zone 2"
WEIGHT = "<label>Weight <input name=w></label><button>Calculate</button>"
PARCEL = (lambda q: f"<p>Price: ${int(q['w']) * int(q['t']) * int(q.get('z', 1))}</p>", ("check", ("radio", "Domestic"), ""), [("fill", ("textbox", "Weight"), "5"), ("click", ("button", "Calculate"), "")],
          "$5", "Price: $5", {"weight": "5", "service": "domestic"}, "What does a {} parcel cost", "5 kg domestic", "7 kg international", "")
FREES = TRIP.format("z.disabled=true", "z.disabled=false") + f"<label>Zone <select name=z id=z disabled>{ZONES}</select></label>" + WEIGHT
TO = [("fill", ("textbox", "To"), "Bergen"), ("click", ("button", "Show"), "")]
SHOW = "<label>To <input name=to></label><button>Show</button>"
SENT = lambda q: "<p>You sent: " + " / ".join(f"{k}={v}" for k, v in q.items()) + "</p>"  # noqa: E731
CASES = {  # name: (form, result, the step for the value that shows already, the others, answer, its line, values, task, said first, said then, the right answer)
    "a choice frees another list": (FREES, *PARCEL),
    "a choice fills another list": (TRIP.format("z.innerHTML='<option value=1>N/A'", f"z.innerHTML='{ZONES}'") + "<label>Zone <select name=z id=z><option value=1>N/A</select></label>" + WEIGHT, *PARCEL),
    "a choice frees another list, and the page says the choice": (
        FREES, lambda q: f"<p>{q['w']} kg {('Domestic', 'International')[int(q['t']) - 1]} parcel cost: ${int(q['w']) * int(q['t']) * int(q.get('z', 1))}</p>", *PARCEL[1:4], "5 kg Domestic parcel cost: $5", *PARCEL[5:]),
    "a later choice puts it back": (TRIP.format("", "") + "<label>Paid in <select name=c onchange=\"document.querySelector('[value=\\'1\\']').checked = true\"><option>Dollar<option>Euro</select></label>" + WEIGHT,
                                    lambda q: f"<p>{q['w']} kg {('Domestic', 'International')[int(q['t']) - 1]} parcel cost: ${int(q['w']) * int(q['t'])}</p>", PARCEL[1], [("choose", ("combobox", "Paid in"), "Euro"), *PARCEL[2]],
                                    "$5", "5 kg Domestic parcel cost: $5", *PARCEL[5:]),
    "every speed is listed": (_choose("Speed", "Express", "Standard") + SHOW, lambda q: "<table><tr><th>Service</th><th>Time</th></tr><tr><td>Next-day air</td><td>1 day</td></tr><tr><td>Ground parcel</td><td>5 days</td></tr></table>",
                              ("choose", ("combobox", "Speed"), "Express"), TO, "1 day", "Next-day air\t1 day", {"to": "Bergen", "speed": "Express"}, "How long does {} take", "Express shipping to Bergen", "Standard shipping to Oslo", "5 days"),
    "every cabin is listed": (_choose("Cabin", "Economy", "Business") + SHOW, lambda q: f"<table><tr><th>Kind</th><th>Price</th></tr><tr><td>Fare</td><td>${120 + len(q['to'])}.25</td></tr><tr><td>Premium cabin</td><td>${450 + len(q['to'])}.25</td></tr></table>",
                              ("choose", ("combobox", "Cabin"), "Economy"), TO, "$126.25", "Fare\t$126.25", {"to": "Bergen", "kind": "economy"}, "What is the fare to {}", "Bergen in economy", "Oslo in business", "$454.25"),
    "the value stands in another unit too": ("<div>From unit: Yard</div><input type=hidden name=src value=yd>" + _choose("To unit", "Yards", "Meters") + "<label>To <input name=to></label><button>Show</button>", SENT, None,
                                             TO, "src=yd / x=1 / to=Bergen", "You sent: src=yd / x=1 / to=Bergen", {"to": "Bergen", "unit": "yard"}, "Find {} and tell me what was sent", "yard to Bergen", "meter to Oslo", ""),
    "the value stands in two pieces too": ("<div>Pickup: <b>Bainbridge</b> <i>Island</i></div><input type=hidden name=pick value=BI>" + _choose("Return", "Bainbridge Island", "Oak Harbor") + SHOW, SENT, None,
                                           TO, "pick=BI / x=1 / to=Bergen", "You sent: pick=BI / x=1 / to=Bergen", {"to": "Bergen", "port": "Bainbridge Island"}, "Find the ferry from {} and tell me what was sent", "Bainbridge Island for Bergen", "Oak Harbor for Oslo", ""),
    "the site's own country": ("<header><label>Country <select onchange=\"fetch('/set-country?c=' + value)\"><option>Iceland<option>Norway</select></label></header><main><form action=/got>" + SHOW + "</form></main>",
                               lambda q: f"<p>Temperature in {q['to']}: {len(q['to'])} C</p>", None, TO, "6 C", "Temperature in Bergen: 6 C", {"to": "Bergen", "country": "Iceland"}, "How warm is {}", "Bergen, Iceland", "Oslo, Norway", ""),
}


@pytest.mark.parametrize(("name", "itself"), [(n, i) for n, c in CASES.items() for i in (False, True) if c[2] or not i])
def test_what_the_page_showed_already(tmp_path, site, name, itself):  # noqa: F811
    form, result, step, steps, answer, line, params, task, first, then, right = CASES[name]
    got, asked = _repeat(tmp_path, site(_form("Page", form, result)), [[step, *steps] if itself else steps], answer, line, params, task.format(first), task.format(then))
    assert got[0] in ("", right) and not [p for p in asked if "set-country" in p]
    assert itself or not asked  # nothing sent with the old one


PORTS = {"Bainbridge": "3", "Seattle": "7", "Clinton": "5", "Mukilteo": "14"}
TODAY = date.today()
SHUT = (TODAY.replace(day=1) + timedelta(35)).replace(day=1)
ASK = "What does the ferry cost from {} to {} {}".format


def _on(day):
    return f"{day.day} {calendar.month_name[day.month]} {day.year}"


def _ferry(mark=" class=chosen", start=None, two=False, back=""):
    """A calendar that stands on the page and loads it again with each click. It does not take the holiday, which looks like no other day."""
    def month(y, m, on, extra=""):
        first, n = calendar.monthrange(y, m)
        cells = ["<td></td>"] * first + [f"<td{' class=holiday' if date(y, m, d) == SHUT else mark if on == date(y, m, d) else ''}><a href='/?{extra}on={date(y, m, d)}'>{d}</a></td>" for d in range(1, n + 1)]
        before, after = date(y, m, 1) - timedelta(1), date(y, m, n) + timedelta(1)
        return (f"<table><tr><td><a title='previous month' href='/?show={before}'>{calendar.month_abbr[before.month]}</a></td><td colspan=5>{calendar.month_name[m]} {y}</td><td><a title='next month' href='/?show={after}'>{calendar.month_abbr[after.month]}</a></td></tr>"
                + "".join("<tr>" + "".join(cells[i:i + 7]) + "</tr>" for i in range(0, len(cells), 7)) + "</table>")

    def page(path, q, cookie):
        if path == "/fare":
            names = {v: k for k, v in PORTS.items()}
            return f"<h1>Fares</h1>{LONG}<p>Your trip: {names[q['depterm']]} to {names[q['arrterminal']]} on {q['tripdate']}</p>"
        on = date.fromisoformat(q["on"]) if q.get("on") else start
        show = on or date.fromisoformat(q.get("show") or str(TODAY))
        on = TODAY if on == SHUT else on
        lists = "".join(f"<select name='{n}' id={i} onchange=\"{back}\"><option value=''>Choose" + "".join(f"<option value={v}>{k}" for k, v in PORTS.items()) + "</select>" for n, i in (("ctl$ddlDeptermList", "a"), ("ctl$ddlArrterminalList", "b")))
        return (f"<h1>Fares</h1>{month(show.year, show.month, on)}{month(2030, 1, None, 'x=1&') if two else ''}{lists}"
                f"<button onclick=\"location='/fare?tripdate={(on or date(1999, 1, 1)).strftime('%Y%m%d')}&depterm='+a.value+'&arrterminal='+b.value\">Get fares</button>")
    return page


def _trips(tmp_path, srv, *trips):
    said = f"Bainbridge to Seattle on {TODAY:%Y%m%d}"
    return _repeat(tmp_path, srv, [[("click", ("link", str(TODAY.day)), "")], [("choose", ("combobox", "ctl$ddlDeptermList"), "Bainbridge"), ("choose", ("combobox", "ctl$ddlArrterminalList"), "Seattle"), ("click", ("button", "Get fares"), "")]],
                   said, f"Your trip: {said}", {"from": "Bainbridge", "to": "Seattle", "day": "today"}, ASK("Bainbridge", "Seattle", "today"), *trips)


def test_another_day_in_the_calendar_that_stands_on_the_page(tmp_path, site):  # noqa: F811
    later = TODAY + timedelta(40)
    got, _ = _trips(tmp_path, site(_ferry()), ASK("Mukilteo", "Clinton", "today"), ASK("Seattle", "Clinton", _on(later)), ASK("Seattle", "Atlantis", "today"))
    assert got == [f"Mukilteo to Clinton on {TODAY:%Y%m%d}", f"Seattle to Clinton on {later:%Y%m%d}", ""]


def test_a_day_that_the_calendar_does_not_take(tmp_path, site):  # noqa: F811
    got, asked = _trips(tmp_path, site(_ferry()), ASK("Mukilteo", "Clinton", _on(SHUT)))
    assert got == [""] and not [p for p in asked if "/fare" in p]


@pytest.mark.parametrize("page", [{"mark": ""}, {"start": TODAY}, {"two": True}])
def test_no_sign_of_what_was_chosen(tmp_path, site, page):  # noqa: F811
    """The day looks as before the click, or two calendars stand there: nobody can say that another day was taken."""
    got, asked = _trips(tmp_path, site(_ferry(**page)), ASK("Mukilteo", "Clinton", _on(TODAY + timedelta(40))))
    assert got == [""] and not [p for p in asked if "/fare" in p]


def test_a_day_that_a_later_step_puts_back(tmp_path, site):  # noqa: F811
    got, asked = _trips(tmp_path, site(_ferry(back="document.querySelectorAll('.chosen').forEach(x => x.className = '')")), ASK("Mukilteo", "Clinton", _on(TODAY + timedelta(40))))
    assert got == [""] and not [p for p in asked if "/fare" in p]


def test_two_times_in_the_cell_of_a_day(tmp_path, site):  # noqa: F811
    def page(p, q, c):
        if p == "/":
            return "<h1>Moon</h1><form action=/got><label>Month <input type=month name=month value=2026-12></label><button>Show</button></form>"
        y, m = map(int, q["month"].split("-"))
        cells = [f"<td><p>{d}</p><b class=first-time>{a}</b> <b class=second-time>{b}</b></td>" for d in range(1, 29) for a, b in [(f"5:{d + 20} pm", f"6:{d + 10} am")[::1 if d < 16 else -1]]]
        return f"<h1>Moon calendar</h1>{LONG}<h2>{calendar.month_name[m]} {y}</h2><table>" + "".join("<tr>" + "".join(cells[i:i + 7]) + "</tr>" for i in range(0, 28, 7)) + "</table>"
    ask = "What time is moonrise on {}".format
    got, _ = _repeat(tmp_path, site(page), [[("fill", ("textbox", "Month"), "2027-03"), ("click", ("button", "Show"), "")]], "5:25 pm", "5:25 pm", {"date": "5 March 2027"}, ask("5 March 2027"), ask("20 April 2027"), ask("20 March 2027"))
    assert got == ["", ""]


def test_a_list_that_the_page_locks_on_the_only_choice(tmp_path, site):  # noqa: F811
    """From Bainbridge boats go to Seattle only: the page chooses it and lets nobody change it. From Clinton there are two."""
    goes = {"Bainbridge": ["Seattle"], "Mukilteo": ["Clinton"], "Clinton": ["Mukilteo", "Seattle"]}

    def page(path, q, cookie):
        if path == "/fare":
            return f"<h1>Fares</h1>{LONG}<p>Cost from {q['a']} to {q['b']}: ${len(q['a'] + q['b'])}</p>"
        to = goes.get(q.get("a"), [])
        return ("<h1>Fares</h1><select aria-label=Departing id=a onchange=\"location='/?a='+a.value\"><option value=''>Choose" + "".join(f"<option{' selected' if x == q.get('a') else ''}>{x}" for x in goes)
                + f"</select><select aria-label=Arriving id=b{' disabled' if len(to) == 1 else ''}>{'' if len(to) == 1 else '<option>Choose'}{''.join(f'<option>{x}' for x in to)}</select>"
                "<button onclick=\"location='/fare?a='+a.value+'&b='+b.value\">Get fares</button>")
    ask = "What does the ferry cost from {} to {}".format
    got, asked = _repeat(tmp_path, site(page), [[("choose", ("combobox", "Departing"), "Bainbridge")], [("choose", ("combobox", "Arriving"), "Seattle"), ("click", ("button", "Get fares"), "")]], "$17",
                         "Cost from Bainbridge to Seattle: $17", {"from": "Bainbridge", "to": "Seattle"}, ask("Bainbridge", "Seattle"), ask("Mukilteo", "Clinton"), ask("Clinton", "Seattle"), ask("Mukilteo", "Seattle"))
    assert got == ["$15", "$14", ""] and len([p for p in asked if "/fare" in p]) == 2  # it stands on Clinton
