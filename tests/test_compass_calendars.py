"""A day picked in a calendar that nothing can be typed into, and the same route for another day."""
from __future__ import annotations

from datetime import date

import pytest

from compass import fields
from tests.test_compass_actions import Actor, _eng
from tests.test_compass_several import _go, page, shop  # noqa: F401

pytestmark = pytest.mark.filterwarnings("ignore")

# Stay: a box or a button that opens one or two months, with other months' days at the edges, week numbers and arrows that are drawings.
STAY = """<h1>Rooms</h1>__OPENER__<div id=cal hidden style="position:absolute;top:120px;background:#fff"></div><p id=o></p><script>
const names = __NAMES__; let at = new Date(2026, 11, 1), two = __TWO__, first = null, last = new Date(2027, 11, 20);
const grid = d => { const start = new Date(d); start.setDate(1 - (d.getDay() + 6) % 7); let h = '<div class=m><b>' + names[d.getMonth()] + '</b> <i>' + d.getFullYear() + '</i><table>';
  for (let w = 0; w < 6; w++) { h += '<tr><th class=week-number>' + (w + 1) + '</th>'; for (let k = 0; k < 7; k++) { const x = new Date(start); x.setDate(start.getDate() + w * 7 + k);
    h += '<td class="' + (x.getMonth() !== d.getMonth() ? 'other' : x > last ? 'day disabled' : 'day') + '" data-t="' + x.getTime() + '"><span>' + x.getDate() + '</span>' + (__PRICE__ && x.getMonth() === d.getMonth() ? '<small><br>$' + (80 + x.getDate()) + '</small>' : '') + '</td>'; } h += '</tr>'; }
  return h + '</table></div>'; };
const draw = () => { cal.innerHTML = '<span class="ic chevron-left" style="cursor:pointer" onclick="turn(-1)">\\u2039</span><span class="ic chevron-right" style="cursor:pointer" onclick="turn(1)">\\u203a</span><button title="Next year">\\u00bb</button>' +
  grid(at) + (two ? grid(new Date(at.getFullYear(), at.getMonth() + 1, 1)) : ''); };
const turn = n => setTimeout(() => { at = new Date(at.getFullYear(), at.getMonth() + n, 1); draw(); }, 120);
document.addEventListener('click', e => { const td = e.target.closest('td.day:not(.disabled)'); if (!td) return; const x = new Date(+td.dataset.t);
  const t = names[x.getMonth()].slice(0, 3) + ' ' + x.getDate() + ', ' + x.getFullYear(); const b = document.querySelector('#when'); 'value' in b && b.tagName === 'INPUT' ? b.value = t : b.textContent = t; cal.hidden = true;
  o.innerText = 'Price for ' + t + ': $' + (80 + x.getDate()); });
const show = () => { cal.hidden = false; draw(); };</script>"""
EN = "['January','February','March','April','May','June','July','August','September','October','November','December']"
FR = "['janvier','f\\u00e9vrier','mars','avril','mai','juin','juillet','ao\\u00fbt','septembre','octobre','novembre','d\\u00e9cembre']"
BOX, BUTTON = "<label>Arrival <input id=when readonly onclick='show()'></label>", "<button id=when onclick='show()'>Pick a day</button>"


def stay(opener=BOX, names=EN, two="false", price="false"):
    return STAY.replace("__OPENER__", opener).replace("__NAMES__", names).replace("__TWO__", two).replace("__PRICE__", price)


@pytest.fixture(autouse=True)
def on(monkeypatch):
    set_day = lambda iso: monkeypatch.setattr(fields, "today", lambda: date.fromisoformat(iso))  # noqa: E731
    set_day("2026-12-22")
    return set_day


@pytest.mark.parametrize("opener, who, kw", [
    (BOX, ("textbox", "Arrival"), {}), (BUTTON, ("button", "Pick a day"), {"two": "true"}), (BOX, ("textbox", "Arrival"), {"price": "true", "two": "true"})])
def test_a_day_in_another_month(tmp_path, shop, page, on, opener, who, kw):  # noqa: F811
    page("/stay", stay(opener, **kw))
    eng = _eng(tmp_path, Actor([{"steps": [("fill", who, "14 March 2027")], "last": True, "params": {"day": "14 March 2027"}, "answer": "$94", "evidence": "Price for Mar 14, 2027: $94"},
                                {"done": True, "answer": "$94", "evidence": "Price for Mar 14, 2027: $94", "params": {"day": "14 March 2027"}}]))
    say = "tell me the price of a room on {}"
    r = _go(eng, shop, "/stay", say.format("14 March 2027"))
    assert r.answer == "$94", (r.reason, r.metadata["trace"]["steps"])
    for said, price in (("14 March 2027", "$94"), ("31 August 2027", "$111"), ("tomorrow", "$103"), ("3 November 2026", "$83")):
        r = _go(eng, shop, "/stay", say.format(said))
        assert (r.answer, r.model_calls) == (price, 0), (said, r.reason, r.metadata["trace"]["steps"])
    on("2027-01-31")
    r = _go(eng, shop, "/stay", say.format("tomorrow"))
    assert (r.answer, r.model_calls) == ("$81", 0), r.reason
    r = _go(eng, shop, "/stay", say.format("24 December 2027"))  # shown, but not on offer
    assert r.answer is None and "2027" not in str(r.answer)
    eng.close()


def test_months_in_the_language_of_the_page(tmp_path, shop, page):  # noqa: F811
    page("/stay", "<script>document.documentElement.lang = 'fr'</script>" + stay(names=FR))
    eng = _eng(tmp_path, Actor([{"steps": [("fill", ("textbox", "Arrival"), "14 August 2027")], "last": True, "params": {}, "answer": "$94", "evidence": "Price for ao\u00fb 14, 2027: $94"},
                                {"done": True, "answer": "$94", "evidence": "Price for ao\u00fb 14, 2027: $94", "params": {}}]))
    r = _go(eng, shop, "/stay", "tell me the price of a room on 14 August 2027")
    assert r.answer == "$94", (r.reason, r.metadata["trace"]["steps"])
    eng.close()


def test_a_button_without_a_calendar_says_so(tmp_path, shop, page):  # noqa: F811
    page("/stay", "<button id=when>Pick a day</button><p>12</p>")
    actor = Actor([{"steps": [("fill", ("button", "Pick a day"), "14 March 2027")]}, {"steps": [], "impossible": "no calendar"}])
    eng = _eng(tmp_path, actor)
    assert _go(eng, shop, "/stay", "tell me the price of a room on 14 March 2027").answer is None
    assert "no calendar opens there" in actor.seen[1]
    eng.close()


def clicks(*names):
    return [{"steps": [("click", n, "")]} for n in names]


@pytest.mark.parametrize("task_day, answer, more", [("tomorrow", "$103", []), ("14 January 2027", "$94", [("button", "\u203a")])])
def test_a_calendar_clicked_through_is_saved_as_one_day(tmp_path, shop, page, on, task_day, answer, more):  # noqa: F811
    n = str(int(answer[1:]) - 80)
    html = stay().replace('<span class="ic chevron-right" style="cursor:pointer"', "<button").replace("\\u203a</span>", "\\u203a</button>").replace("<span>' + x.getDate() + '</span>'",
        "<button class=\"' + (x.getMonth() === d.getMonth() ? 'in' : '') + '\" ' + (x.getMonth() === d.getMonth() ? '' : 'disabled') + '>' + x.getDate() + '</button>'")
    page("/stay", html)
    shown = f"{'Jan' if more else 'Dec'} {n}, {2027 if more else 2026}"
    eng = _eng(tmp_path, Actor([*clicks(("textbox", "Arrival"), *more, ("button", n)),
                                {"done": True, "answer": answer, "evidence": f"Price for {shown}: {answer}", "params": {}}]))
    say = "tell me the price of a room on {}"
    r = _go(eng, shop, "/stay", say.format(task_day))
    assert r.answer == answer, (r.reason, r.metadata["trace"]["steps"])
    steps = eng.store.action_skills_for_site(r.metadata["trace"]["site"])[0]["steps"]
    assert [(s["verb"], s["value"], s.get("calendar")) for s in steps] == [("fill", "{date}", "opens")]
    on("2027-01-04")
    for said, price in (("tomorrow", "$85"), ("14 March 2027", "$94"), ("in 30 days", "$83")):
        r = _go(eng, shop, "/stay", say.format(said))
        assert (r.answer, r.model_calls) == (price, 0), (said, r.reason, r.metadata["trace"]["steps"])
    eng.close()


def test_the_box_says_that_it_opens_a_calendar(tmp_path, shop, page):  # noqa: F811
    page("/stay", stay(BOX) + "<button id=b2>Choose dates</button><button>Update</button>")
    actor = Actor([{"steps": [], "impossible": "only looking"}])
    eng = _eng(tmp_path, actor)
    _go(eng, shop, "/stay", "tell me the price of a room tomorrow")
    lines = [x for x in actor.seen[0].split("\n") if "opens a calendar" in x]
    assert len(lines) == 2 and '"Arrival"' in lines[0] and '"Choose dates"' in lines[1], actor.seen[0]
    eng.close()


RANGE = """<h1>Rooms</h1><button id=when onclick='show()'>Dates</button><div id=cal hidden></div><p id=o></p><script>
const names = __NAMES__; let at = new Date(__AT__), from = null; const lead = d => (d.getDay() + 6) % 7;
const grid = d => { let h = '<b>' + names[d.getMonth()] + ' ' + d.getFullYear() + '</b><div style="display:grid;grid-template-columns:repeat(7,40px)">' + '<i></i>'.repeat(lead(d));
  for (const x = new Date(d); x.getMonth() === d.getMonth(); x.setDate(x.getDate() + 1)) h += '<button data-t="' + x.getTime() + '">' + x.getDate() + '</button>'; return h + '</div>'; };
const next = n => new Date(at.getFullYear(), at.getMonth() + n, 1);
const draw = () => { cal.innerHTML = '<button aria-label="Previous month">\\u2039</button><button aria-label="Next month">\\u203a</button>' + grid(at) + grid(next(1)); };
const show = () => { cal.hidden = false; draw(); }; const say = d => d.getDate() + ' ' + names[d.getMonth()] + ' ' + d.getFullYear();
cal.addEventListener('click', e => { const b = e.target.closest('button'); if (!b) return; if (!b.dataset.t) { at = next(b.innerText === '\\u203a' ? 1 : -1); return draw(); }
  const d = new Date(+b.dataset.t); if (!from) { from = d; return; } cal.hidden = true; o.innerText = 'From ' + say(from) + ' to ' + say(d) + ': ' + Math.round((d - from) / 864e5) + ' nights'; from = null; });</script>"""


@pytest.mark.parametrize("say, params, other", [
    ("tell me how many nights a stay from {} to {} is", ["5 January 2027", "9 January 2027"], ["28 March 2027", "3 April 2027", "6 nights"]),
    ("tell me how many nights a stay from {} is", ["5 to 9 January 2027"], ["28 March to 3 April 2027", "6 nights"]),
    ("tell me how many nights a stay from {} is", ["5 to 9 January 2027"], ["28 March 2027 to 3 April 2027", "6 nights"])])
def test_both_days_of_a_stay(tmp_path, shop, page, on, say, params, other):  # noqa: F811
    html = lambda y, m: RANGE.replace("__NAMES__", EN).replace("__AT__", f"{y}, {m - 1}, 1")  # noqa: E731
    page("/stay", html(2026, 12))
    line = "From 5 January 2027 to 9 January 2027: 4 nights"
    eng = _eng(tmp_path, Actor([*clicks(("button", "Dates"), ("button", "Next month"), ("button", "5")), *clicks(("button", "9")),
                                {"done": True, "answer": "4 nights", "evidence": line, "params": {}}]))
    r = _go(eng, shop, "/stay", say.format(*params))
    assert r.answer == "4 nights", (r.reason, r.metadata["trace"]["steps"])
    on("2027-01-02")
    page("/stay", html(2027, 1))  # next month the calendar opens on another page
    r = _go(eng, shop, "/stay", say.format(*params))
    assert (r.answer, r.model_calls) == ("4 nights", 0), (r.reason, r.metadata["trace"]["steps"])
    if other:
        r = _go(eng, shop, "/stay", say.format(*other[:-1]))
        assert (r.answer, r.model_calls) == (other[-1], 0), (r.reason, r.metadata["trace"]["steps"])
    eng.close()


@pytest.mark.parametrize("first, typed, others", [
    ("5 to 9 January 2027", "5 January 2027 to 9 January 2027", {"28 March to 3 April 2027": "6 nights", "30 December to 2 January": "3 nights", "14 May 2027 to 16 May 2027": "2 nights"}),
    ("5 January 2027 to 9 January 2027", "5 January 2027 to 9 January 2027", {"28 March 2027 to 3 April 2027": "6 nights", "tomorrow to 28 December": "5 nights", "14 to 16 May 2027": "2 nights"})])
def test_a_stay_filled_in_one_go(tmp_path, shop, page, on, first, typed, others):  # noqa: F811
    page("/stay", RANGE.replace("__NAMES__", EN).replace("__AT__", "2026, 11, 1"))
    eng = _eng(tmp_path, Actor([{"steps": [("fill", ("button", "Dates"), typed)], "last": True, "answer": "4 nights", "evidence": "From 5 January 2027 to 9 January 2027: 4 nights", "params": {}},
                                {"done": True, "answer": "4 nights", "evidence": "From 5 January 2027 to 9 January 2027: 4 nights", "params": {}}]))
    say = "tell me how many nights a stay from {} is"
    r = _go(eng, shop, "/stay", say.format(first))
    assert r.answer == "4 nights", (r.reason, r.metadata["trace"]["steps"])
    for said, nights in others.items():
        r = _go(eng, shop, "/stay", say.format(said))
        assert (r.answer, r.model_calls) == (nights, 0), (said, r.reason, r.metadata["trace"]["steps"])
    eng.close()


@pytest.mark.parametrize("expanded", ["", "true"])
def test_a_calendar_that_is_open_already(tmp_path, shop, page, expanded):  # noqa: F811
    page("/stay", RANGE.replace("__NAMES__", EN).replace("__AT__", "2026, 11, 1").replace("onclick='show()'", f"aria-expanded='{expanded}' onclick='cal.hidden = !cal.hidden'") + "<script>show()</script>")
    eng = _eng(tmp_path, Actor([{"steps": [("fill", ("button", "Dates"), "5 to 9 January 2027")], "expect": "From 5 January 2027 to 9 January 2027: {answer}", "answer": "4 nights", "params": {}}]))
    for said, nights in (("5 to 9 January 2027", "4 nights"), ("28 March to 3 April 2027", "6 nights")):
        r = _go(eng, shop, "/stay", f"tell me how many nights a stay from {said} is")
        assert r.answer == nights, (r.reason, r.metadata["trace"]["steps"])
    eng.close()


def test_arrows_called_by_the_month_they_lead_to(tmp_path, shop, page):  # noqa: F811
    html = RANGE.replace("__NAMES__", EN).replace("__AT__", "2026, 11, 1").replace("""'<button aria-label="Previous month">\\u2039</button><button aria-label="Next month">\\u203a</button>'""",
        """'<button title="' + names[next(-1).getMonth()] + '"><svg width=9 height=9></svg></button><button data-n=1 title="' + names[next(2).getMonth()] + '"><svg width=9 height=9></svg></button>'""").replace(
        "b.innerText === '\\u203a'", "b.dataset.n")
    assert "names[next(2)" in html and "b.dataset.n" in html
    page("/stay", html)
    eng = _eng(tmp_path, Actor([{"steps": [("fill", ("button", "Dates"), "28 March to 3 April 2027")], "expect": "From 28 March 2027 to 3 April 2027: {answer}", "answer": "6 nights", "params": {}}]))
    for said, nights in (("28 March to 3 April 2027", "6 nights"), ("30 November to 2 December 2026", "2 nights")):
        r = _go(eng, shop, "/stay", f"tell me how many nights a stay from {said} is")
        assert r.answer == nights, (said, r.reason, r.metadata["trace"]["steps"])
    eng.close()


def test_an_open_calendar_whose_arrow_names_the_next_month(tmp_path, shop, page, on):  # noqa: F811
    """"Nov | December 2026 | Jan" stands over the days, and Jan is the nearest to them."""
    page("/fares", """<h1>Fares</h1><table title=Calendar><tr><td colspan=7><table><tr><td><a href="#">Nov</a></td><td>December 2026</td><td><a href="#">Jan</a></td></tr></table></td></tr>
        <tr><th>Sun<th>Mon<th>Tue<th>Wed<th>Thu<th>Fri<th>Sat</tr><tbody id=days></tbody></table><p id=o></p><script>
        let h = '<tr><td></td><td></td>';
        for (let d = 1; d <= 31; d++) h += '<td>' + (d < 22 ? d : '<a href="#" onclick="show(' + d + ')">' + d + '</a>') + '</td>' + (d % 7 === 5 ? '</tr><tr>' : '');
        days.innerHTML = h + '</tr>';
        function show(d) { o.textContent = 'Fare on December ' + d + ': $' + d + '.25' }</script>""")
    eng = _eng(tmp_path, Actor([{"steps": [("click", ("link", "22"), "")], "expect": "Fare on December 22: {answer}", "answer": "$22.25"}]))
    for day, calls in ((22, 1), (22, 0), (23, 0)):
        on(f"2026-12-{day}")
        r = _go(eng, shop, "/fares", "tell me the fare for today")
        assert (r.answer, r.model_calls) == (f"${day}.25", calls), (day, r.reason, r.metadata)
    eng.close()


def _open_month(box, month, extra=0, head="", label="", post=""):
    """December 2026 or January 2027, always open, in a box of its own."""
    named = lambda d: f" aria-label='{label}'" if label and d == 23 else ""  # noqa: E731
    days = "".join(f"<button onclick=\"document.getElementById('o').textContent='Fare: ${d + extra}.25';{post}\"{named(d)}>{d}</button>" for d in range(1, 32))
    return f"<div id={box}>{head or f'<p>{month}</p>'}<div>{days}</div></div>"


@pytest.mark.parametrize("now, why", [
    (_open_month("east", "December 2026", 100) + _open_month("west", "December 2026"), "another calendar stands before it now"),
    (_open_month("east", "December 2026", 100), "only another one is left"),
    (_open_month("west", "", 100, head="<p><a href='#'>December 2026</a> <button>January</button> <b>2027</b></p>"), "it shows January"),
    (_open_month("west", "December 2026", label="Place order", post="fetch('/api/order',{method:'POST'})"), "a day that orders"),
])
def test_an_open_calendar_is_only_its_own(tmp_path, shop, page, on, now, why):  # noqa: F811
    page("/west", "<h1>West</h1><p id=o></p>" + _open_month("west", "December 2026"))
    eng = _eng(tmp_path, Actor([{"steps": [("click", ("button", "22"), "")], "expect": "Fare: {answer}", "answer": "$22.25"}, {"impossible": "only looking"}]))
    say = lambda: _go(eng, shop, "/west", "tell me the fare for today")  # noqa: E731
    on("2026-12-22")
    assert [say().answer, say().answer] == ["$22.25", "$22.25"]
    on("2026-12-23")
    page("/west", "<h1>West</h1><p id=o></p>" + now)
    sent = len(shop.writes)
    r = say()
    assert r.answer == ("$23.25" if "before it" in why else None) and len(shop.writes) == sent, (why, r.metadata)
    eng.close()


def test_a_box_for_one_day_takes_no_stay(tmp_path, shop, page):  # noqa: F811
    page("/stay", stay(BOX))
    actor = Actor([{"steps": [("fill", ("textbox", "Arrival"), "14 to 16 March 2027")]}, {"steps": [], "impossible": "only looking"}])
    eng = _eng(tmp_path, actor)
    _go(eng, shop, "/stay", "tell me the price of a room from 14 to 16 March 2027")
    assert "it took 2027-03-14, but not 2027-03-16 as the second day" in actor.seen[1], actor.seen[1]
    eng.close()


@pytest.mark.parametrize("said, days", [
    ("14 to 16 March 2027", "2027-03-14 2027-03-16"), ("March 14-16, 2027", "2027-03-14 2027-03-16"), ("28 December to 3 January 2028", "2027-12-28 2028-01-03"),
    ("2027-03-14 to 2027-03-16", "2027-03-14 2027-03-16"), ("tomorrow until Friday", "2026-12-23 2026-12-25"), ("28 Dec \u2013 3 Jan", "2026-12-28 2027-01-03"),
    ("16 to 14 March 2027", ""), ("5 to 9", ""), ("2027-03-14", ""), ("14 March 2027", "")])
def test_what_a_period_means(said, days):
    assert " ".join(d.isoformat() for d in fields.span(said) or ()) == days


def test_the_days_of_an_open_calendar_are_one_line():
    from compass.actions import render_observation
    day = lambda i, name, **k: {"i": i, "role": "button", "name": name, "near": str(i), **k}  # noqa: E731
    week = ["Fri", "Sat", "Sun", "Mon", "Tue", "Wed", "Thu"]
    els = [day(0, "Next")] + [day(n, f"{week[n % 7]} {n} May 2027") for n in range(1, 32)] + [day(31 + n, f"{n}", disabled=n < 9) for n in range(1, 31)]
    seen = render_observation({"url": "https://x.example/", "title": "", "els": els, "text": ""})
    assert '[1]-[31] buttons "Sat 1 May 2027", one by one up to "Mon 31 May 2027" (so [16] is "Sun 16 May 2027")' in seen
    assert '[32]-[39] buttons "1", one by one up to "8" (so [36] is "5") disabled' in seen and '[40]-[61] buttons "9"' in seen and seen.count("\n") < 9
    priced = render_observation({"url": "https://x.example/", "title": "", "els": [day(n, f"{n} May, {40 + n % 3} pounds") for n in range(1, 20)], "text": ""})
    assert "one by one" not in priced and '"7 May, 41 pounds"' in priced  # what it costs is not left out


def test_a_day_named_in_any_form():
    assert fields.dated("Prices for Wed, 23 Dec 2026", "tomorrow") and not fields.dated("Prices for Wed, 23 Dec 2026", "Friday")
    assert fields.dated("28/03/2027 - 03/04/2027", "28 March to 3 April 2027") and not fields.dated("28/03/2027 - 04/04/2027", "28 March to 3 April 2027")
    assert fields.dated("doors 19:30", "7:30 pm") and not fields.dated("room 119:30", "7:30 pm") and not fields.dated("Oslo", "Oslo")


def test_a_period_typed_in_other_words():
    from compass.actions import templatize
    assert templatize("5 to 9 May 2027", {"d": "5 and 9 May 2027"}) == "{d}" and templatize("5 to 9 May 2027", {"a": "5 May 2027", "b": "9 May 2027"}) == "{a} to {b}"
    assert templatize("from 5 May 2027 on", {"a": "5 May 2027"}) == "from {a} on"


def test_a_period_in_a_task():
    assert fields.dates_in("a stay from 5 to 9 January 2027 in Bath") == ["5 to 9 January 2027"]
    assert fields.dates_in("the days between 5 and 9 January") == ["5 and 9 January"]
    assert fields.dates_in("rooms 5 and 9 January 2027") == ["9 January 2027"]  # two rooms, maybe
    assert fields.date_gaps("/s?in=2027-03-14&out=2027-03-16", {"d": "14 to 16 March 2027"}, url=True) == "/s?in={d:from10}&out={d:to10}"
