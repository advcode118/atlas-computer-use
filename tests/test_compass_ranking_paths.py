"""Every way a ranked answer is read after saved steps: on the last turn, from a list read whole, with little time, in a form that keeps what was typed, and by place."""
from __future__ import annotations

import re
import time

import pytest

from benchmarks.actions_v1 import fixture
from compass import Compass
from compass.act_runner import A_PICK
from tests.test_compass_check_a_ranking import ASK, FAULT, FIRST, PAGE, SECOND, Reader, hills  # noqa: F401
from tests.test_compass_fresh_settings import FIRST_VISIT, LOAN_CALC, TASK_1, LoanModel
from tests.test_compass_half_read_lists import TOLD, pieces  # noqa: F401
from tests.test_compass_keep_facts import OPEN, Notes, site  # noqa: F401
from tests.test_compass_long_lists import paged, said

pytestmark = pytest.mark.filterwarnings("ignore")


class OpenNotes(Notes):
    """Notes actor whose ``act_read`` replies include ``proven: True`` as required by ``open_models.understood``."""

    def __call__(self, **kw):
        reply = super().__call__(**kw)
        if kw.get("tag") == "act_read" and (reply.get("json") or {}).get("result") is not None:
            return {**reply, "json": {**reply["json"], "proven": True}}
        return reply


def test_last_turn_misread_feedback_is_shown_to_next_turn(tmp_path, monkeypatch):
    monkeypatch.setitem(fixture.EXTRA_PAGES, "/hills", ("Hills", PAGE))
    fx = fixture.ShopFixture()
    try:
        actor = OpenNotes([
            {"steps": [("choose", ("combobox", "Region"), "South")], "last": True},
            {"read": FIRST},
            {"done": True, **SECOND},
        ])
        actor.faults = (FAULT,)
        eng = Compass(db_path=tmp_path / "c.sqlite", complete=actor, model=OPEN)
        try:
            r = eng.act(ASK, f"{fx.url}/hills", fallback=False)
            assert r.answer == "Dunmore" and actor.checked == 2, (r.reason, r.metadata)
            assert FAULT in actor.seen[-1]
        finally:
            eng.close()
    finally:
        fx.close()


def test_pick_list_read_by_look_is_not_rejected_and_does_not_lose_paged_list(tmp_path, monkeypatch):
    rows = [("Thing 01", "$30.00"), ("Thing 02", "$25.50"), ("Thing 03", "$8.00"), ("Thing 04", "$41.00")]

    def page(path, body, title="List"):
        monkeypatch.setitem(fixture.EXTRA_PAGES, path, (title, body))

    paged(page, "/p", rows[:2], rows[2:3], rows[3:])
    monkeypatch.setitem(fixture.EXTRA_PAGES, "/start", ("Start", "<h1>Start</h1><a href='/p-1'>Browse</a>"))
    fx = fixture.ShopFixture()
    try:
        pick_table = {**said(rows[:2], "Next", 1), "pick": [{"by": "price", "how": "lowest", "value": ""}]}
        actor = OpenNotes([
            {"steps": [("click", ("link", "Browse"), "")], "last": True},
            {"read": {"table": pick_table, "evidence": ""}},
            # After _to_the_end paginates to /p-3, Thing 03 ($8.00) is no longer on the page and there is no Previous link.
            {"impossible": "only Thing 04 is on this page"},
            {"impossible": "only Thing 04 is on this page"},
        ])
        eng = Compass(db_path=tmp_path / "c.sqlite", complete=actor, model=OPEN)
        try:
            r = eng.act("open Browse and find the cheapest thing with its name and price", f"{fx.url}/start", fallback=False)
            assert actor.checked == 1 and "RULE IT CHOSE BY: lowest price, only the first" in actor.claim and "Thing 04" not in actor.claim  # the rule alone: the page is no longer the one it is from
            assert r.ok and r.answer == "name: Thing 03\nprice: $8.00", (r.answer, r.reason, r.metadata)
        finally:
            eng.close()
    finally:
        fx.close()


def test_ranking_read_right_with_little_time_left_is_not_lost(tmp_path, monkeypatch):
    monkeypatch.setitem(fixture.EXTRA_PAGES, "/hills", ("Hills", PAGE))
    fx = fixture.ShopFixture()
    try:
        t_start = [0.0]

        class SlowRead(Reader):
            def __call__(self, **kw):
                if kw.get("tag") == "act_read" and t_start[0]:
                    # Leave ~6.5s of the 12s budget: enough for _look, < CHECK_S + 8 (20s) for _second_look, < 8s for loop.
                    time.sleep(max(0.0, 5.5 - (time.monotonic() - t_start[0])))
                return super().__call__(**kw)

        actor = SlowRead([
            {"steps": [("choose", ("combobox", "Region"), "North")], "params": {"region": "North"}},
            {"done": True, "answer": "Corrie", "evidence": "Corrie 640 m"},
        ])
        eng = Compass(db_path=tmp_path / "c.sqlite", complete=actor, model=OPEN)
        try:
            r1 = eng.act("choose the region North and give the second highest hill", f"{fx.url}/hills", fallback=False)
            assert r1.answer == "Corrie" and r1.learned
            actor.checked = 0
            actor.turns += [{"read": SECOND}]
            t_start[0] = time.monotonic()
            r2 = eng.act(ASK, f"{fx.url}/hills", fallback=False, max_time_s=12.0)
            assert r2.ok and r2.answer == "Dunmore", (r2.answer, r2.reason, r2.metadata)
        finally:
            eng.close()
    finally:
        fx.close()


class OpenLoanModel(LoanModel):
    faults: tuple[str, ...] = ()
    checked = 0

    def __call__(self, **kw):
        if kw.get("tag") == "act_check":
            self.checked += 1
            fault, self.faults = (self.faults[0], self.faults[1:]) if self.faults else ("", ())
            return {"json": {"check": "", "fault": fault}, "text": "", "usd": 0.0, "attempts": 0}
        if kw.get("tag") == "act_read" and self.read_reply == "live":
            self.read_reply = None
            msg = kw["messages"][-1]["content"]
            self.reads.append(msg)
            m = re.search(r'Box "Total Interest:": ([0-9.,]+)', msg)
            assert m, f"no Total Interest in act_read:\n{msg}"
            return {"json": {"proven": True, "result": {"answer": m.group(1), "evidence": f'Box "Total Interest:": {m.group(1)}'}},
                    "text": "", "usd": 0.0005, "attempts": 1}
        return super().__call__(**kw)


@pytest.mark.parametrize("route_use", [
    {"route": "1", "same": True, "values": ["40000", "48", "5.25"]},
    {"like": "1", "steps": ["40000", "48", "5.25", "Quarterly", ""], "params": ["loan_amount=40000", "payments=48", "rate=5.25"], "whole": True},
], ids=["read_first", "go_on"])
def test_after_a_doubt_a_form_starts_afresh(tmp_path, monkeypatch, route_use):
    monkeypatch.setitem(fixture.EXTRA_PAGES, "/loan", ("Loan", LOAN_CALC.replace("type=tel", "type=text")))
    fx = fixture.ShopFixture()
    try:
        actor = OpenLoanModel(list(FIRST_VISIT), route_use=route_use, read_reply="live")
        eng = Compass(db_path=tmp_path / "c.sqlite", complete=actor, model=OPEN)
        try:
            r1 = eng.act(TASK_1, f"{fx.url}/loan", fallback=False)
            assert r1.ok and r1.answer == "4288.67" and r1.learned, r1.metadata
            actor.faults = ("Amortization Method is Normal, not Fixed Principal.",)
            task2 = ("What is the lowest total interest paid on a 40000 loan repaid in 48 monthly installments "
                     "at 5.25% annual interest using quarterly compounding and the Fixed Principal amortization method?")
            r2 = eng.act(task2, f"{fx.url}/loan", fallback=False)
            assert r2.ok and r2.answer == "4268.88", (r2.answer, r2.reason, r2.metadata)
        finally:
            eng.close()
    finally:
        fx.close()


def test_a_half_read_list_is_looked_into_before_the_last_turn_ends(tmp_path, site, pieces):  # noqa: F811
    class PeekAwareChecker(OpenNotes):
        def __call__(self, **kw):
            if kw.get("tag") == "act_check":
                self.checked += 1
                self.claim = kw["messages"][-1]["content"]
                fault = "Cane was revised later (2015)" if "Cane, revised 2015" in self.claim and "CLAIMED ANSWER: 2.2014" in self.claim else ""
                return {"json": {"check": "", "fault": fault}, "text": "", "usd": 0.0, "attempts": 0}
            return super().__call__(**kw)

    actor = PeekAwareChecker([
        {"steps": [("click", ("link", "Rag"), "")], "last": True},
        {"read": {"answer": "2.2014", "evidence": "Typeset with: 2.2014"}},
        {"steps": [("goto", None, f"{site.url}/p/cane")]},
        {"done": True, "answer": "2.2015", "evidence": "Typeset with: 2.2015"},
    ])
    eng = Compass(db_path=tmp_path / "c.sqlite", complete=actor, model=OPEN)
    try:
        r = eng.act("which version typeset the latest revised piece?", f"{site.url}/list", fallback=False)
        assert r.answer == "2.2015" and TOLD in actor.claim, (r.answer, actor.claim[:600])
    finally:
        eng.close()


def test_the_second_highest_in_the_first_row_is_not_read_by_place(hills):  # noqa: F811
    actor, go = hills
    actor.turns += [{"read": SECOND}]
    r1 = go("which hill of the South region is the second highest?")
    assert r1.answer == "Dunmore" and r1.learned, (r1.answer, r1.metadata)
    actor.turns += [{"read": {"answer": "Corrie", "evidence": "Corrie 640 m"}}]
    r2 = go("which hill of the North region is the second highest?")
    assert r2.answer == "Corrie", (r2.answer, r2.source, r2.model_calls, r2.metadata)


@pytest.mark.parametrize("task", [
    "which hill of the South region is ranked 2nd?",
    "which hill of the South region is the runner-up?",
    "which hill of the South region has the maximum height?",
    "which hill of the South region has the minimum height?",
])
def test_other_words_for_a_ranking_are_checked_too(hills, task):  # noqa: F811
    actor, go = hills
    actor.faults = (FAULT,)
    actor.turns += [{"read": FIRST}, {"steps": [("choose", ("combobox", "Region"), "South")]}, {"done": True, **SECOND}]
    r = go(task)
    assert r.answer == "Dunmore" and actor.checked >= 1, (task, r.answer, actor.checked)


@pytest.mark.parametrize("task", [
    "what is the height of Esk Fell in the Northwest region?",
    "what is the height of Esk Fell other than in feet?",
    "give the height of Esk Fell in meters rather than feet",
])
def test_these_words_ask_for_no_ranking(task):
    assert not A_PICK.search(task)
