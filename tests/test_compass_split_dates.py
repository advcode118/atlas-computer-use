"""A day or a time asked for with one box for each part of it, and a page that writes what is chosen into its own address."""
from __future__ import annotations

from datetime import date

import pytest

from compass import fields
from tests.test_compass_actions import Actor, _eng
from tests.test_compass_several import _go, page, shop  # noqa: F401

pytestmark = pytest.mark.filterwarnings("ignore")
MONTHS = "January February March April May June July August September October November December".split()
SUM = """<button id=go>Check</button><p id=o></p><script>const v = n => document.getElementById(n) ? document.getElementById(n).value : 0;
go.onclick = () => { o.innerText = 'Fine is $' + (__SUM__); }; __MORE__</script>"""


def form(boxes, total, more=""):
    return "<h1>Fines</h1>" + boxes + SUM.replace("__SUM__", total).replace("__MORE__", more)


def box(name, label):
    return f"<label>{label} <input id={name} name={name}></label>"


def pick(name, label, options):
    return f"<label>{label} <select id={name} name={name}>" + "".join(f"<option value={n}>{o}</option>" for n, o in enumerate(options, 1)) + "</select></label>"


@pytest.fixture(autouse=True)
def on(monkeypatch):
    monkeypatch.setattr(fields, "today", lambda: date(2026, 12, 22))


DAY = "(+v('d')) + 40 * v('m') + 1000 * (v('y') - 2020)"
WRITTEN = "document.querySelectorAll('input').forEach(i => i.oninput = () => history.replaceState(0, '', '?' + ['d', 'm', 'y'].map(k => k + '=' + v(k)).join('&')));"


@pytest.mark.parametrize("html, typed", [
    (form(box("d", "Day") + box("m", "Month") + box("y", "Year"), DAY), [("fill", "Day", "5"), ("fill", "Month", "3"), ("fill", "Year", "2027")]),
    (form(box("m", "MM") + box("d", "DD") + box("y", "YYYY"), DAY), [("fill", "MM", "03"), ("fill", "DD", "05"), ("fill", "YYYY", "2027")]),
    (form(box("d", "Day:") + pick("m", "Month:", MONTHS) + box("y", "Year:"), DAY), [("fill", "Day:", "5"), ("choose", "Month:", "March"), ("fill", "Year:", "2027")]),
    (form(box("d", "Day") + box("m", "Month") + box("y", "Year"), DAY, WRITTEN), [("fill", "Day", "5"), ("fill", "Month", "3"), ("fill", "Year", "2027")])],
    ids=["three boxes", "two figures", "a list of months", "written into the address"])
def test_a_day_in_three_boxes(tmp_path, shop, page, html, typed):  # noqa: F811
    page("/fines", html)
    done = {"last": True, "params": {}, "answer": "$7125", "evidence": "Fine is $7125"}
    role = lambda v: "combobox" if v == "choose" else "textbox"  # noqa: E731
    eng = _eng(tmp_path, Actor([{"steps": [*[(v, (role(v), n), x) for v, n, x in typed], ("click", ("button", "Check"), "")], **done}, {"done": True, **done}]))
    say = "tell me the fine for a book due on {}"
    r = _go(eng, shop, "/fines", say.format("5 March 2027"))
    assert r.answer == "$7125" and r.model_calls == 3, (r.answer, r.reason, r.metadata["trace"]["steps"])
    for said, fine in (("17 November 2028", "$8457"), ("4 April 2026", "$6164"), ("tomorrow", "$6503")):
        r = _go(eng, shop, "/fines", say.format(said))
        assert (r.answer, r.model_calls) == (fine, 0), (said, r.reason, r.metadata["trace"]["steps"])
    eng.close()


def test_two_days_and_a_time(tmp_path, shop, page):  # noqa: F811
    page("/fines", form(box("a", "From day") + box("b", "From month") + box("c", "To day") + box("d", "To month") + pick("h", "Hour", [f"{n:02d}" for n in range(1, 24)]) + pick("i", "Minutes", ["00", "15", "30", "45"]),
                        "+v('a') + 40 * v('b') + 1000 * v('c') + 40000 * v('d') + 2000000 * v('h') + 100000000 * v('i')"))
    n = 5 + 40 * 3 + 1000 * 17 + 40000 * 11 + 2000000 * 14 + 100000000 * 3
    done = {"last": True, "params": {}, "answer": f"${n}", "evidence": f"Fine is ${n}"}
    T = "textbox"
    eng = _eng(tmp_path, Actor([{"steps": [("fill", (T, "From day"), "5"), ("fill", (T, "From month"), "3"), ("fill", (T, "To day"), "17"), ("fill", (T, "To month"), "11")]},
                                {"steps": [("choose", ("combobox", "Hour"), "14"), ("choose", ("combobox", "Minutes"), "30"), ("click", ("button", "Check"), "")], **done}, {"done": True, **done}]))
    say = "tell me the fine for a book kept from {} until {} at {}"
    r = _go(eng, shop, "/fines", say.format("5 March 2027", "17 November 2027", "2:30 pm"))
    assert r.answer == f"${n}", (r.answer, r.reason, r.metadata["trace"]["steps"])
    r = _go(eng, shop, "/fines", say.format("9 June 2027", "12 August 2027", "9:15 am"))
    want = 9 + 40 * 6 + 1000 * 12 + 40000 * 8 + 2000000 * 9 + 100000000 * 2
    assert (r.answer, r.model_calls) == (f"${want}", 0), (r.reason, r.metadata["trace"]["steps"])
    eng.close()


def test_boxes_that_could_be_either_way_round_are_not_guessed():
    row = lambda name, v: {"verb": "fill", "value": v, "target": {"name": name}}  # noqa: E731
    gaps = lambda rows: [r.get("gap") for r in fields.in_boxes(rows, {"date": "5 May 2027"})]  # noqa: E731
    assert gaps([row("", "5"), row("", "5"), row("", "2027")]) == [None, None, None]
    assert gaps([row("Month", "5"), row("", "5"), row("", "2027")]) == ["{date:month}", "{date:day}", "{date:year}"]
    assert gaps([row("Adults", "5"), row("Rooms", "1"), row("City", "York")]) == [None, None, None]
