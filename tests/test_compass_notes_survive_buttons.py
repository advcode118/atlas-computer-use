"""Facts noted for one day stay when the next day is picked with buttons, on a page that changes in place (world.rugby's rankings)."""
from __future__ import annotations

import pytest

from benchmarks.actions_v1 import fixture
from tests.test_compass_keep_facts import _eng, _go, site  # noqa: F401

pytestmark = pytest.mark.filterwarnings("ignore")
RANKS = """<h1>Rankings</h1><button id=y onclick="menu(ys,'y')">2026</button><button id=d onclick="menu(ds(),'d')">28TH DECEMBER</button>
<div id=m></div><button onclick="P='Women';show()">Women</button><p id=o></p><script>
const R={2026:{'28TH DECEMBER':'74.86'},2024:{'2ND DECEMBER':'73.85','4TH MARCH':'72.68'},2016:{'5TH DECEMBER':'74.16','7TH NOVEMBER':'75.23'}};
const ys=Object.keys(R), ds=()=>Object.keys(R[y.textContent]); let P='Men';
const show=()=>{m.innerHTML='';o.textContent=(P=='Men'?'Georgia ':'Georgia women ')+(P=='Men'?R[y.textContent][d.textContent]:'41.07')};
const menu=(all,w)=>{m.innerHTML='';for(const v of all){const b=document.createElement('button');b.textContent=v;b.style.display='block';
 b.onclick=()=>{if(w=='y'){y.textContent=v;d.textContent=ds()[0]}else d.textContent=v;show()};m.append(b)}};show()</script>"""
OUT = {"impossible": "x"}
ASK = "how many more ranking points did the men of Georgia have on 7 November 2016 than on 4 March 2024?"


def press(*names, keep=()):
    return {"steps": [("click", ("button", n), "") for n in names], "keep": list(keep)}


def _run(tmp_path, site, monkeypatch, turns):  # noqa: F811
    monkeypatch.setitem(fixture.EXTRA_PAGES, "/ranks", ("Rankings", RANKS))
    eng, actor = _eng(tmp_path, turns)
    r = _go(eng, site, ASK, "/ranks")
    eng.close()
    return r, actor


@pytest.mark.parametrize("name", ["Georgia men 4 March 2024", "Georgia 2024-03-04"])
def test_two_days_picked_with_buttons_are_compared(tmp_path, site, monkeypatch, name):  # noqa: F811
    r, actor = _run(tmp_path, site, monkeypatch, [
        press("2026"), press("2024"), press("2ND DECEMBER"), press("4TH MARCH"), press("2024", keep=[f"{name} = 72.68"]), press("2016"), press("5TH DECEMBER"),
        press("7TH NOVEMBER"), {"done": True, "worked": "2.55", "how": "difference", "of": ["75.23", "72.68"], "evidence": "", "keep": ["Georgia 7 November 2016 = 75.23"]}, OUT])
    assert r.ok and r.answer == "2.55" and not r.learned, (r.reason, actor.seen[-1][:900])
    assert f"{name} = 72.68" in actor.seen[5] and "(before that page was changed)" not in actor.seen[5]  # only a menu was opened
    assert f"{name} = 72.68" in actor.seen[8] and "(before that page was changed)" in actor.seen[8]


@pytest.mark.parametrize("name, value, pressed", [
    ("Georgia men 4 March 2024", "73.85", ["2024"]),  # named a day that was not picked yet: this is the one of 2 December
    ("Georgia men", "72.68", ["2024", "4TH MARCH"]),  # says no day at all
    ("Georgia men 2024", "72.68", ["2024", "4TH MARCH"])])
def test_a_note_that_does_not_say_what_was_picked_goes(tmp_path, site, monkeypatch, name, value, pressed):  # noqa: F811
    turns = [press("2026"), press("2024")] + [press("2ND DECEMBER"), press("4TH MARCH")] * (len(pressed) - 1)
    after = ["2ND DECEMBER", "4TH MARCH"] if len(pressed) == 1 else ["2024", "2016"]
    r, actor = _run(tmp_path, site, monkeypatch, [*turns, press(after[0], keep=[f"{name} = {value}"]), press(after[1]), OUT])
    assert f"- {name} = {value}" in actor.seen[len(turns) + 1]  # only the menu is open
    assert f"- {name} = {value}" not in actor.seen[len(turns) + 2], actor.seen[-1][:900]


def test_another_kind_of_button_still_ends_the_notes(tmp_path, site, monkeypatch):  # noqa: F811
    """The women's table says something else for that same day."""
    r, actor = _run(tmp_path, site, monkeypatch, [
        press("2026"), press("2024"), press("2ND DECEMBER"), press("4TH MARCH"), press("Women", keep=["Georgia 4 March 2024 = 72.68"]), OUT])
    assert "- Georgia 4 March 2024 = 72.68" not in actor.seen[5], actor.seen[5][:900]
