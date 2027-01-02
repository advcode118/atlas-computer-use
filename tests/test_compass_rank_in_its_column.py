"""The second look is told by code where the claimed row comes in its columns: it let the latest date pass for the earliest, and the highest for the second highest."""
from __future__ import annotations

import pytest

from benchmarks.actions_v1 import fixture
from compass.actions import rank_of
from tests.test_compass_keep_facts import _eng, _go, site  # noqa: F401

pytestmark = pytest.mark.filterwarnings("ignore")


def table(head, *rows):
    return "<h1>List</h1><table><thead><tr>" + "".join(f"<th>{h}</th>" for h in head) + "</tr></thead><tbody>" + "".join("<tr>" + "".join(f"<td>{c}</td>" for c in r) + "</tr>" for r in rows) + "</tbody></table>"


HISTORY = table(("Date", "Status"), ("14 January 2003", "Recommendation"), ("15 November 2002", "Proposed"), ("30 April 2002", "Candidate"), ("30 October 2001", "Draft"))
TONGUES = table(("Id", "Name", "Latitude"), ("ache1246", "Ache", "-25.59"), ("coca1259", "Cocama", "-4.50"), ("nhen1239", "Nhengatu", "1.05"), ("suru1261", "Surui", "-5.93"))


def _claim(tmp_path, site, monkeypatch, page, task, *claims, faults=()):  # noqa: F811
    monkeypatch.setitem(fixture.EXTRA_PAGES, "/list", ("List", page))
    eng, actor = _eng(tmp_path, [{"done": True, **c} for c in claims])
    actor.faults, seen = faults, []
    call = actor.__class__.__call__

    def spy(self, **kw):
        out = call(self, **kw)
        if kw.get("tag") == "act_check":
            seen.append(self.claim.partition("ITS RANK, COUNTED: ")[2])
        return out
    monkeypatch.setattr(actor.__class__, "__call__", spy)
    r = _go(eng, site, task, "/list")
    eng.close()
    return r, seen


def test_the_second_look_is_told_the_rank(tmp_path, site, monkeypatch):  # noqa: F811
    r, seen = _claim(tmp_path, site, monkeypatch, HISTORY, "give the earliest date of the history", {"answer": "14 January 2003", "evidence": "14 January 2003 Recommendation"},
                     {"answer": "30 October 2001", "evidence": "30 October 2001 Draft"}, faults=("It is the latest.",))
    assert r.answer == "30 October 2001" and seen == ["Date = 14 January 2003, the latest of 4 rows here", "Date = 30 October 2001, the earliest of 4 rows here"], (r.reason, seen)


FILTERS = "<tr><th><input></th><th><input></th><th></th></tr></thead>"  # a second row of the head, as tables with filters have it


@pytest.mark.parametrize("page", [TONGUES, TONGUES.replace("</thead>", FILTERS)])
def test_the_rank_is_that_of_the_row_whatever_cell_answers(tmp_path, site, monkeypatch, page):  # noqa: F811
    r, seen = _claim(tmp_path, site, monkeypatch, page, "give the id of the tongue with the second highest latitude", {"answer": "coca1259", "evidence": "coca1259 Cocama -4.50"})
    assert r.answer == "coca1259" and seen == ["Latitude = -4.50, the 2nd highest of 4 rows here"], (r.reason, seen)


@pytest.mark.parametrize("page, task", [(TONGUES, "give the id of the tongue Cocama"), (TONGUES.replace("-25.59", "unknown"), "give the id of the tongue with the second highest latitude"),
                                        ("<h1>List</h1><p>coca1259 Cocama -4.50</p>", "give the id of the tongue with the second highest latitude")])
def test_nothing_is_said_when_no_rank_is_asked_or_can_be_counted(tmp_path, site, monkeypatch, page, task):  # noqa: F811
    r, seen = _claim(tmp_path, site, monkeypatch, page, task, {"answer": "coca1259", "evidence": "coca1259 Cocama -4.50"})
    assert r.answer == "coca1259" and seen == [""], (r.reason, seen)


@pytest.mark.parametrize("cell, column, said", [
    ("1.05", ["1.05", "\u22124.50", "-25.59"], "X = 1.05, the highest of 3 rows here"),
    ("$1,200", ["$1,200", "$900", "$1,200", "$3"], "X = $1,200, the highest of 4 rows here (1 more with the same)"),
    ("3", [str(n) for n in range(1, 30)], "X = 3, the 3rd lowest of 29 rows here"),
    ("12", [str(n) for n in range(1, 30)], "X = 12, the 12th lowest of 29 rows here"),
    ("$5", ["$5", "\u20ac6", "$7"], ""), ("1", ["1", "", "3"], ""), ("5 km", ["5 km", "300 m", "2 km"], ""), ("14 March", ["14 March", "15 March", "1 May"], ""),
    ("3-1", ["3-1", "2-0", "1-1"], ""), ("4", ["4", "4", "4"], ""), ("1,5", ["1,5", "2,5", "3,5"], ""), ("1", ["1", "2"], "")])
def test_what_can_be_counted(cell, column, said):
    assert rank_of("X", cell, column) == said
