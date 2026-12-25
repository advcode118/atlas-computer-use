"""A date or a time in a box with a little box for each part of it, and the same route for another one."""
from __future__ import annotations

from datetime import date

import pytest

from compass import fields
from tests.test_compass_actions import Actor, _eng
from tests.test_compass_several import _go, page, shop  # noqa: F401

pytestmark = pytest.mark.filterwarnings("ignore")

# Each part takes keys only, goes on to the next when it is full, and never holds more than its most.
PARTS = """<h1>Rooms</h1>__FIELDS__<button id=go>Check</button><p id=o></p><script>
const MAX = {month: 12, day: 31, year: 9999, hour: 12, minute: 59, half: 1}, HINT = {month: 'MM', day: 'DD', year: 'YYYY', hour: 'hh', minute: 'mm', half: 'aa'};
document.querySelectorAll('[data-of]').forEach(g => { g.dataset.of.split(' ').forEach(k => { const s = document.createElement('span'); s.dataset.k = k; s.tabIndex = 0; s.contentEditable = true;
  s.setAttribute('role', 'spinbutton'); s.setAttribute('aria-valuemax', MAX[k]); s.setAttribute('aria-label', __OWN__); s.innerText = HINT[k]; s.style.margin = '4px'; let typed = '';
  s.onfocus = () => typed = ''; s.onbeforeinput = e => e.preventDefault();
  s.onkeydown = e => { if (e.key === 'Tab') return; e.preventDefault(); const put = n => { s.setAttribute('aria-valuenow', n); s.innerText = k === 'half' ? ['AM', 'PM'][n] : String(n).padStart(HINT[k].length, '0'); };
    if (k === 'half') { if (/^[ap]$/i.test(e.key)) put(/p/i.test(e.key) ? 1 : 0); return; } if (!/\\d/.test(e.key)) return; typed += e.key; if (+typed > MAX[k]) typed = e.key; put(+typed);
    if (typed.length >= HINT[k].length) { const all = [...g.querySelectorAll('span')], next = all[all.indexOf(s) + 1]; next && next.focus(); } };
  g.append(s); }); });
go.onclick = () => o.innerText = 'Asked for ' + [...document.querySelectorAll('[data-of]')].map(g => [...g.querySelectorAll('span')].map(s => s.innerText).join(g.dataset.of[0] === 'h' ? ':' : '/').replace(/:([AP]M)/, ' $1')).join(' until ') + '. Room ' +
  [...document.querySelectorAll('span')].reduce((n, s) => n + (+s.getAttribute('aria-valuenow') || 0), 0);</script>"""


def rooms(of, own="k[0].toUpperCase() + k.slice(1)"):
    return PARTS.replace("__FIELDS__", of).replace("__OWN__", own)


@pytest.fixture(autouse=True)
def on(monkeypatch):
    monkeypatch.setattr(fields, "today", lambda: date(2026, 12, 22))


ARRIVAL = "<p id=n>Arrival</p><div role=group aria-labelledby=n data-of='{}'></div>"


@pytest.mark.parametrize("of, box, said, room, others", [
    ("month day year", "date", "14 March 2027", 2044, {"5 April 2028": 2037, "tomorrow": 2061}),
    ("day month year", "date", "14 March 2027", 2044, {"5 April 2028": 2037}),
    ("hour minute half", "time", "2:35 pm", 38, {"12:20 am": 32, "9:05 pm": 15})])
def test_all_of_it_and_then_another(tmp_path, shop, page, of, box, said, room, others):  # noqa: F811
    page("/rooms", rooms(ARRIVAL.format(of)))
    done = {"last": True, "params": {"when": said}, "answer": str(room), "evidence": f"Room {room}"}
    actor = Actor([{"steps": [("fill", ("spinbutton", "Arrival"), said), ("click", ("button", "Check"), "")], **done}, {"done": True, **done}])
    eng = _eng(tmp_path, actor)
    say = "tell me which room is free on {}"
    r = _go(eng, shop, "/rooms", say.format(said))
    assert r.answer == str(room), (r.reason, r.metadata["trace"]["steps"])
    assert f"(one box for the whole {box}: fill it with all of it)" in actor.seen[0] and actor.seen[0].count("spinbutton") == 1, actor.seen[0]
    for other, number in others.items():
        r = _go(eng, shop, "/rooms", say.format(other))
        assert (r.answer, r.model_calls) == (str(number), 0), (other, r.reason, r.metadata["trace"]["steps"])
    eng.close()


@pytest.mark.parametrize("html, names", [
    (rooms("<p id=n>Stay</p><div role=group aria-labelledby=n><b data-of='month day year'></b> to <b data-of='month day year'></b></div>"), ("Stay, start", "Stay, end")),
    (rooms("<p id=n>Stay</p><div aria-labelledby=n><b data-of='month day year'></b> to <b data-of='month day year'></b></div>",
           "k + ', ' + (g.previousElementSibling ? 'End date' : 'Start date') + ', '"), ("Stay, Start date", "Stay, End date"))])
def test_from_and_to(tmp_path, shop, page, html, names):  # noqa: F811
    page("/rooms", html)
    done = {"last": True, "params": {"a": "14 March 2027", "b": "2 April 2027"}, "answer": "4077", "evidence": "Room 4077"}
    eng = _eng(tmp_path, Actor([{"steps": [("fill", ("spinbutton", names[0]), "14 March 2027"), ("fill", ("spinbutton", names[1]), "2 April 2027"), ("click", ("button", "Check"), "")], **done},
                                {"done": True, **done}]))
    say = "tell me which room is free from {} to {}"
    r = _go(eng, shop, "/rooms", say.format("14 March 2027", "2 April 2027"))
    assert r.answer == "4077", (r.reason, r.metadata["trace"]["steps"])
    r = _go(eng, shop, "/rooms", say.format("1 May 2027", "3 June 2027"))
    assert (r.answer, r.model_calls) == ("4069", 0), (r.reason, r.metadata["trace"]["steps"])
    eng.close()


def test_a_date_that_is_not_clear_is_said_to_be_so(tmp_path, shop, page):  # noqa: F811
    page("/rooms", rooms(ARRIVAL.format("month day year")))
    actor = Actor([{"steps": [("fill", ("spinbutton", "Arrival"), "03/04/2027")]}, {"steps": [], "impossible": "unclear"}])
    eng = _eng(tmp_path, actor)
    _go(eng, shop, "/rooms", "tell me which room is free on 03/04/2027")
    assert "can be two dates" in actor.seen[1]
    eng.close()


@pytest.mark.parametrize("said, at", [("7 pm", "19:00"), ("7:30pm", "19:30"), ("12 am", "00:00"), ("noon", "12:00"), ("09:15", "09:15"), ("7.30 p.m.", "19:30"), ("16:90", ""), ("3.25", ""), ("a kettle", ""), ("7", "")])
def test_which_time_is_meant(said, at):
    assert fields.clock(said) == at


def test_the_times_a_task_names():
    assert fields.times_in("a table at 7 pm, the 09:15 train or noon, not https://x.example/10:30, 3.5 or 1920:1080") == ["7 pm", "09:15", "noon"]


@pytest.mark.parametrize("said, slots", [("7 pm", "24"), ("19:00", "12")])
def test_a_slot_the_page_writes_another_way(tmp_path, shop, page, said, slots):  # noqa: F811
    of = lambda h, m: f"{h:02d}:{m:02d}" if slots == "24" else f"{h % 12 or 12}:{m:02d} {'PM' if h > 11 else 'AM'}"  # noqa: E731
    page("/table", "<h1>Tables</h1>" + "".join(f"<button onclick=\"o.innerText='Table {n} is yours at {of(h, m)}'\">{of(h, m)}</button> "
                                                 for n, (h, m) in enumerate(((11, 0), (17, 30), (19, 0), (21, 15)), 1)) + "<p id=o></p>")
    done = {"last": True, "params": {}, "answer": "Table 3", "evidence": f"Table 3 is yours at {of(19, 0)}"}
    eng = _eng(tmp_path, Actor([{"steps": [("click", ("button", of(19, 0)), "")], **done}, {"done": True, **done}]))
    say = "tell me which table I get at {}"
    r = _go(eng, shop, "/table", say.format(said))
    assert r.answer == "Table 3", (r.reason, r.metadata["trace"]["steps"])
    for other, table in (("9:15 pm", "Table 4"), ("17:30", "Table 2"), ("11 am", "Table 1")):
        r = _go(eng, shop, "/table", say.format(other))
        assert (r.answer, r.model_calls) == (table, 0), (other, r.reason, r.metadata["trace"]["steps"])
    eng.close()
