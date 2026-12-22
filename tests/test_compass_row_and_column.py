"""A cell of a table is known by what heads its row and what heads its column, whichever the task names next."""
from __future__ import annotations

import pytest

from tests.test_compass_actions import Actor, _eng
from tests.test_compass_several import _go, page, shop  # noqa: F401

pytestmark = pytest.mark.filterwarnings("ignore")

AGES = ("21 and over", "18 to 20", "Apprentice")


def _table(rows, ages=AGES, top="", tag="th"):
    return f"<table><thead>{top}<tr><td></td>" + "".join(f"<th>{a}</th>" for a in ages) + "</tr></thead>" + "".join(
        f"<tr><{tag}>{y}</{tag}>" + "".join(f"<td>{x} </td>" for x in r) + "</tr>" for y, r in rows) + "</table>"


NOW = _table([("April 2026", ("£12.71", "£10.85", "£8")), ("April 2027", ("£13.21", "£11.27", "£8.31"))], top="<tr><td></td><th colspan=2>Adults</th><th>Others</th></tr>")
THEN = _table([("April 2023", ("£10.42", "£7.49", "£5.28"))], ages=("23 and over", *AGES[1:]), tag="td")
SAY = "tell me the hourly rate for {} in {}"


def _saved(tmp_path, shop):  # noqa: F811
    actor = Actor([{"done": True, "answer": "£10.85", "evidence": "April 2026 £12.71 £10.85 £8", "params": {"age": "18 to 20", "from": "April 2026"}}])
    eng = _eng(tmp_path, actor)
    assert _go(eng, shop, "/pay", SAY.format("18 to 20", "April 2026")).answer == "£10.85"
    return eng


def test_another_row_and_another_column(tmp_path, shop, page):  # noqa: F811
    page("/pay", "<h1>Rates</h1>" + NOW + "<h2>Before</h2>" + THEN)
    eng = _saved(tmp_path, shop)
    for age, year, want in (("18 to 20", "April 2027", "£11.27"), ("Apprentice", "April 2026", "£8"), ("21 and over", "April 2027", "£13.21"), ("23 and over", "April 2023", "£10.42")):
        r = _go(eng, shop, "/pay", SAY.format(age, year))
        assert (r.answer, r.model_calls) == (want, 0), (age, year, r.reason)
    for age, year in (("23 and over", "April 2027"), ("21 and over", "April 2023"), ("Under 18", "April 2026")):  # no such cell
        assert _go(eng, shop, "/pay", SAY.format(age, year)).answer is None
    eng.close()


def test_two_tables_that_differ_say_nothing(tmp_path, shop, page):  # noqa: F811
    page("/pay", "<h1>Rates</h1>" + NOW)
    eng = _saved(tmp_path, shop)
    page("/pay", "<h1>Rates</h1>" + NOW + "<h2>In London</h2>" + _table([("April 2026", ("£14.00", "£12.00", "£9")), ("April 2028", ("£15.00", "£13.00", "£9.50"))]))
    assert _go(eng, shop, "/pay", SAY.format("Apprentice", "April 2026")).answer is None
    r = _go(eng, shop, "/pay", SAY.format("Apprentice", "April 2028"))
    assert (r.answer, r.model_calls) == ("£9.50", 0)
    eng.close()
