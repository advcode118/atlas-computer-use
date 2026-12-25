"""A date of which only the month is put in, and whose answer stands in the cell of that day; a place that is typed without its country.

The page works out what each cell says from the place, the month and the day, so an answer of another one is seen."""
from __future__ import annotations

import calendar

import pytest

from tests.test_compass_actions import Actor, _eng
from tests.test_compass_presets import _again, _pages
from tests.test_compass_replay_waits import LONG, site  # noqa: F401

pytestmark = pytest.mark.filterwarnings("ignore")

FULL = {"reykjavik": "Reykjavík, Iceland", "tromsø": "Tromsø, Norway", "paris": "Paris, France", "nairobi": "Nairobi, Kenya"}
ASK = "What time is sunrise in {} on {}"


def _at(place: str, y: int, m: int, d: int) -> str:
    return f"{5 + len(place) % 4}:{d + 20}:{(y + 5 * m) % 50 + 10} am"


def _table(y, m, cell, days=0):
    first, n = calendar.monthrange(y, m)
    cells = ["<td></td>"] * ((first + 1) % 7) + [f"<td class=day>{cell(d)}</td>" for d in range(1, (days or n) + 1)]
    cells += ["<td></td>"] * (-len(cells) % 7)
    rows = "".join("<tr>" + "".join(cells[i:i + 7]) + "</tr>" for i in range(0, len(cells), 7))
    return "<table><tr>" + "".join(f"<th>{w}</th>" for w in ("SUN", "MON", "TUE", "WED", "THU", "FRI", "SAT")) + f"</tr>{rows}</table>"


def _grid(y, m, cell, days=0):
    """The same without a table: one block for each day, called "15"."""
    return "<div class=grid>" + "".join(f"<div>{cell(d).replace(calendar.month_abbr[m] + ' ', '')}</div>" for d in range(1, calendar.monthrange(y, m)[1] + 1)) + "</div>"


def _sun(draw=_table, title=None, cell=None, days=0):
    def page(path, q, cookie):
        if path != "/calendar":
            return ("<h1>Sun</h1><form action=/calendar><label>Place <input name=place></label><label>Month <input type=month name=month value=2026-12></label>"
                    "<button>Show</button></form>")
        y, m = map(int, q["month"].split("-"))
        full = FULL.get(q["place"].lower(), "Nowhere, Atlantis")
        shows = cell or (lambda p, y, m, d: f"<b class=sunrise>{_at(p, y, m, d)}</b><br><b class=sunset>8:{d + 10}:11 pm</b>")
        head = title(y, m) if title else f"{calendar.month_name[m]} {y}"
        return (f"<h1>Sunrise calendar</h1>{LONG}<p>Updated each year.</p><h2>{head} - {full}</h2><a href=/x>« February 2027</a> <a href=/y>January 2030 »</a>"
                + draw(y, m, lambda d: f"<span>{calendar.month_abbr[m]} {d}</span><br>{shows(full, y, m, d)}", days))
    return page


def _learned(tmp_path, srv, answer=None, typed="Reykjavik"):
    answer = answer or _at("Reykjavík, Iceland", 2027, 3, 15)
    actor = Actor([{"steps": [("fill", ("textbox", "Place"), typed), ("fill", ("textbox", "Month"), "2027-03"), ("click", ("button", "Show"), "")]},
                   {"done": True, "answer": answer, "evidence": answer, "params": {"place": "Reykjavik, Iceland", "date": "15 March 2027"}}])
    eng = _eng(tmp_path, actor)
    r = eng.act(ASK.format("Reykjavik, Iceland", "15 March 2027"), srv.url + "/", fallback=False)
    assert r.ok and r.learned, (r.reason, r.metadata.get("trace"))
    return eng, actor


@pytest.mark.parametrize("draw", [_table, _grid])
def test_another_place_and_another_day_are_read_in_their_own_cell(tmp_path, site, draw):  # noqa: F811
    srv = site(_sun(draw))
    eng, actor = _learned(tmp_path, srv)
    for place, day, y, m, d in (("Reykjavik, Iceland", "15 March 2027", 2027, 3, 15), ("Tromsø, Norway", "15 March 2027", 2027, 3, 15), ("Nairobi", "3 February 2028", 2028, 2, 3),
                                ("Reykjavik, Iceland", "31 May 2029", 2029, 5, 31), ("Paris, France", "1st of March 2027", 2027, 3, 1)):
        assert _again(eng, actor, srv, ASK.format(place, day)) == _at(FULL[place.split(",")[0].lower()], y, m, d), (place, day)
    eng.close()


def test_the_place_of_that_name_in_another_country_is_not_it(tmp_path, site):  # noqa: F811
    srv = site(_sun())
    eng, actor = _learned(tmp_path, srv)
    assert _again(eng, actor, srv, ASK.format("Paris, Texas", "15 March 2027")) == ""
    assert _again(eng, actor, srv, ASK.format("Paris, France", "15 March 2027")) == _at("Paris, France", 2027, 3, 15)
    eng.close()


def test_a_place_that_is_said_of_the_time_itself(tmp_path, site):  # noqa: F811
    """"Sunrise on March 15 in Reykjavik, Iceland" as the title of the time, and only "March 2027" over the days."""
    cell = lambda p, y, m, d: f"<b class=sunrise title='Sunrise {m}/{d} in {p}'>{_at(p, y, m, d)}</b><br><b class=sunset>8:{d + 10}:11 pm</b>"  # noqa: E731
    srv = site(lambda *a: _sun(cell=cell)(*a).replace(" - Reykjavík, Iceland</h2>", "</h2>").replace(" - Paris, France</h2>", "</h2>"))
    eng, actor = _learned(tmp_path, srv)
    assert _again(eng, actor, srv, ASK.format("Paris, France", "3 May 2027")) == _at("Paris, France", 2027, 5, 3)
    assert _again(eng, actor, srv, ASK.format("Paris, Texas", "3 May 2027")) == ""
    eng.close()


def test_a_page_that_does_not_say_the_country_serves_no_other_place(tmp_path, site):  # noqa: F811
    srv = site(lambda *a: _sun()(*a).replace(", Iceland", "").replace(", France", ""))
    eng, actor = _learned(tmp_path, srv, _at("Reykjavík, Iceland", 2027, 3, 15))
    assert _again(eng, actor, srv, ASK.format("Paris, Texas", "15 March 2027")) == ""
    eng.close()


@pytest.mark.parametrize("why,page,day", [
    ("another month stands over the days", _sun(title=lambda y, m: "March 2027"), "15 May 2027"),
    ("another year stands over the days", _sun(title=lambda y, m: f"{calendar.month_name[m]} 2027"), "15 March 2028"),
    ("the month has no such day", _sun(), "31 April 2027"),
    ("nothing rises that day", _sun(cell=lambda p, y, m, d: "<i>polar night</i>" if m == 12 else f"<b class=sunrise>{_at(p, y, m, d)}</b>"), "15 December 2027"),
    ("it stands there twice", _sun(cell=lambda p, y, m, d: f"<b class=sunrise>{_at(p, y, m, d)}</b>" * (2 if m == 5 else 1)), "15 May 2027"),
    ("two months stand there", lambda *a: _sun()(*a) + ("" if a[1].get("month", "2027-03") == "2027-03" else _table(2027, 4, lambda d: f"<b>{d}</b>")), "15 May 2027"),
])
def test_in_doubt_the_model_is_asked(tmp_path, site, why, page, day):  # noqa: F811
    srv = site(page)
    eng, actor = _learned(tmp_path, srv)
    assert _again(eng, actor, srv, ASK.format("Reykjavik, Iceland", day)) == "", why
    eng.close()


def test_a_month_that_shows_only_some_of_its_days(tmp_path, site):  # noqa: F811
    srv = site(lambda p, q, c: _sun(days=28 if q.get("month") == "2027-05" else 0)(p, q, c))
    eng, actor = _learned(tmp_path, srv)
    assert _again(eng, actor, srv, ASK.format("Reykjavik, Iceland", "30 May 2027")) == ""
    assert _again(eng, actor, srv, ASK.format("Reykjavik, Iceland", "15 May 2027")) == ""
    eng.close()


def test_a_day_that_only_its_month_was_put_in_for_is_not_trusted(tmp_path, site):  # noqa: F811
    """The answer stands outside any calendar: nothing says that it is of that day."""
    srv = site(lambda p, q, c: _sun()(p, q, c) if p != "/calendar" else f"<h1>Sun</h1>{LONG}<p>First light: {q['month'][-2:]}:15:00 am</p>")
    eng, actor = _learned(tmp_path, srv, "03:15:00 am")
    assert _again(eng, actor, srv, ASK.format("Reykjavik, Iceland", "20 March 2027")) == ""
    assert _again(eng, actor, srv, ASK.format("Reykjavik, Iceland", "15 May 2027")) == ""
    eng.close()


def test_a_booking_for_which_only_the_month_was_put_in(tmp_path, site):  # noqa: F811
    """The day stood on 15 already: another day, or the same day of another month, must not book the 15th of March."""
    days = "".join(f"<option{' selected' if d == 15 else ''}>{d}" for d in range(1, 32))
    srv = site(_pages(f"<label>Month <input type=month name=month></label><label>Night <select name=night>{days}</select></label><label>Name <input name=who></label><button>Book</button>"))
    ask = "Book a room for {} on {} and tell me what was sent"
    actor = Actor([{"steps": [("fill", ("textbox", "Month"), "2027-03"), ("fill", ("textbox", "Name"), "Ada Byron"), ("click", ("button", "Book"), "")],
                    "expect": "You sent: month=2027-03 / night=15 / who=Ada Byron", "answer": "month=2027-03 / night=15 / who=Ada Byron", "last": True,
                    "params": {"guest": "Ada Byron", "date": "15 March 2027"}}])
    eng = _eng(tmp_path, actor)
    assert eng.act(ask.format("Ada Byron", "15 March 2027"), srv.url + "/", commit_approved=True, fallback=False).ok
    srv.log.clear()
    for day in ("20 March 2027", "15 May 2027", "20 May 2028"):
        assert _again(eng, actor, srv, ask.format("Grace Hopper", day)) == ""
    assert not [x for x in srv.log if x[1].startswith("/got")]
    eng.close()


@pytest.mark.parametrize("preset", [False, True])
def test_a_month_box_for_a_month(tmp_path, site, preset):  # noqa: F811
    srv = site(_pages(f"<label>Month <input type=month name=m{' value=2027-03' if preset else ''}></label><label>Town <input name=town></label><button>Show</button>"))
    ask = "How much rain falls in {} in {}"
    actor = Actor([{"steps": [*([] if preset else [("fill", ("textbox", "Month"), "2027-03")]), ("fill", ("textbox", "Town"), "Bergen"), ("click", ("button", "Show"), "")],
                    "expect": "You sent: m=2027-03 / town=Bergen", "answer": "m=2027-03 / town=Bergen", "last": True, "params": {"town": "Bergen", "month": "March 2027"}}])
    eng = _eng(tmp_path, actor)
    assert eng.act(ask.format("Bergen", "March 2027"), srv.url + "/", commit_approved=True, fallback=False).ok
    assert _again(eng, actor, srv, ask.format("Oslo", "May 2028")) == "" and not [x for x in srv.log if "2027-03" in x[1] and "Oslo" in x[1]]  # nothing on the page says whose month it is
    eng.close()
