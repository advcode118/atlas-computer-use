"""Tests for parallel warm batch execution in compass.each, compass.act_agent, and BrowserThread pool sizing."""
from __future__ import annotations

import threading
import time
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from atlas.compass.pageweb import BrowserThread
from compass import each
from compass.act_agent import AgentActions
from compass.act_runner import ActionRunner
from compass.engine import CompassResult
from tests.test_compass_actions import Actor, _eng, _mcp_call
from tests.test_compass_several import page, shop  # noqa: F401

pytestmark = pytest.mark.filterwarnings("ignore")

PRICES = {"Kettle": "$31.00", "Toaster": "$22.50", "Blue Lamp": "$9.99", "Mixer": "$60.00"}
SAY = "open the page of {product} and tell me its price"


@pytest.fixture
def goods(page):  # noqa: F811
    page("/goods", "<h1>Goods</h1>" + "".join(f"<p><a href='/g/{k.replace(' ', '-')}'>{k}</a></p>" for k in PRICES))
    for k, v in PRICES.items():
        page(f"/g/{k.replace(' ', '-')}", f"<h1>{k}</h1><p>Price: {v}</p><form method=post action=/buy><button>Buy now</button></form>")


def _first_actor(name: str = "Kettle"):
    return Actor([
        {"steps": [("click", ("link", name), "")], "last": True},
        {"done": True, "answer": PRICES[name], "evidence": f"Price: {PRICES[name]}"},
    ])


def test_warm_each_runs_all_items_concurrently_without_serial_seed(tmp_path):
    """When a deterministic read-only saved route covers every item, all 3 items start in a single wave."""
    eng = _eng(tmp_path, Actor([]))
    barrier = threading.Barrier(3, timeout=3.0)
    started_order: list[str] = []
    lock = threading.Lock()

    def fake_run(self, task, start_url, **kw):
        thing = (kw.get("given") or {}).get("product", "")
        with lock:
            started_order.append(thing)
        barrier.wait()  # Would deadlock/timeout if item 0 ran serially before items 1 and 2!
        return CompassResult(status="verified", answer=PRICES[thing], source="action_template_replay", reused=True)

    with patch.object(each, "_has_saved_route", return_value=True), patch.object(ActionRunner, "run", fake_run):
        got = each.run(eng, SAY, ["Kettle", "Toaster", "Mixer"], "https://example.test/goods", at_once=3)

    assert len(started_order) == 3
    assert [(r.metadata["thing"], r.answer) for r in got] == [
        ("Kettle", "$31.00"), ("Toaster", "$22.50"), ("Mixer", "$60.00"),
    ]
    eng.close()


def test_cold_each_still_seeds_serially_before_fanning_out(tmp_path):
    """Cold batches without a saved route still run item 0 serially to learn before fanning out the rest."""
    eng = _eng(tmp_path, Actor([]))
    events: list[tuple[str, str]] = []
    lock = threading.Lock()
    fanout_barrier = threading.Barrier(2, timeout=3.0)

    def fake_run(self, task, start_url, **kw):
        thing = (kw.get("given") or {}).get("product", "")
        with lock:
            events.append(("start", thing))
        if thing != "Kettle":
            fanout_barrier.wait()
        else:
            time.sleep(0.05)
        with lock:
            events.append(("end", thing))
        return CompassResult(status="verified", answer=PRICES[thing], source="action_cold")

    with patch.object(each, "_has_saved_route", return_value=False), patch.object(ActionRunner, "run", fake_run):
        got = each.run(eng, SAY, ["Kettle", "Toaster", "Mixer"], "https://example.test/goods", at_once=3)

    # Item 0 ("Kettle") must complete before items 1 and 2 begin.
    kettle_end = events.index(("end", "Kettle"))
    assert events.index(("start", "Toaster")) > kettle_end
    assert events.index(("start", "Mixer")) > kettle_end
    assert [r.metadata["thing"] for r in got] == ["Kettle", "Toaster", "Mixer"]
    eng.close()


def test_signed_in_each_stays_strictly_serial_even_when_warm(tmp_path):
    """Signed-in sessions must never run concurrently even if a saved route exists."""
    eng = _eng(tmp_path, Actor([]))
    active = 0
    peak = 0
    lock = threading.Lock()

    def fake_run(self, task, start_url, **kw):
        nonlocal active, peak
        with lock:
            active += 1
            peak = max(peak, active)
        time.sleep(0.04)
        with lock:
            active -= 1
        thing = (kw.get("given") or {}).get("product", "")
        return CompassResult(status="verified", answer=PRICES[thing], source="action_template_replay")

    with patch.object(each, "_has_saved_route", return_value=True), patch.object(ActionRunner, "run", fake_run):
        got = each.run(eng, SAY, ["Kettle", "Toaster", "Mixer"], "https://example.test/goods", at_once=3, session="acct1")

    assert peak == 1
    assert [r.metadata["thing"] for r in got] == ["Kettle", "Toaster", "Mixer"]
    eng.close()


def test_warm_each_preserves_order_and_isolates_exceptions(tmp_path):
    """Result ordering matches input order and one item raising never cancels siblings."""
    eng = _eng(tmp_path, Actor([]))

    def fake_run(self, task, start_url, **kw):
        thing = (kw.get("given") or {}).get("product", "")
        if thing == "Toaster":
            raise RuntimeError("boom on toaster")
        if thing == "Kettle":
            time.sleep(0.06)
        return CompassResult(status="verified", answer=PRICES[thing], source="action_template_replay")

    with patch.object(each, "_has_saved_route", return_value=True), patch.object(ActionRunner, "run", fake_run):
        got = each.run(eng, SAY, ["Kettle", "Toaster", "Mixer"], "https://example.test/goods", at_once=3)

    assert [r.metadata["thing"] for r in got] == ["Kettle", "Toaster", "Mixer"]
    assert got[0].answer == "$31.00"
    assert got[1].status == "error" and "boom on toaster" in (got[1].reason or "")
    assert got[2].answer == "$60.00"
    eng.close()


def test_warm_each_live_fixture_skips_serial_seed(tmp_path, shop, goods):  # noqa: F811
    """End-to-end on local ShopFixture: learn once, then warm batch detects saved route and replays with 0 model calls."""
    eng = _eng(tmp_path, _first_actor("Kettle"))
    url = f"{shop.url}/goods"
    # Cold learn of 1 item
    first = eng.act_each(SAY, ["Kettle"], url)
    assert first[0].ok and first[0].answer == "$31.00"
    # Preflight now sees a deterministic read-only route for other items
    assert each._has_saved_route(eng, SAY.format(product="Toaster"), url)
    assert each._has_saved_route(eng, SAY.format(product="Mixer"), url)
    # Warm batch runs without model calls and returns exact answers in order
    got = eng.act_each(SAY, ["Toaster", "Blue Lamp", "Mixer"], url, at_once=3)
    assert [(r.metadata["thing"], r.answer) for r in got] == [
        ("Toaster", "$22.50"), ("Blue Lamp", "$9.99"), ("Mixer", "$60.00"),
    ]
    assert sum(r.model_calls for r in got) == 0
    eng.close()


def test_mcp_act_start_others_runs_item1_and_others_concurrently_when_warm(tmp_path):
    """MCP act_start(others=...) runs item 1 and others in one concurrent wave when covered by a read-only route."""
    eng = _eng(tmp_path, Actor([]))
    agent = AgentActions(eng)
    barrier = threading.Barrier(3, timeout=3.0)

    def fake_start(self, task, start_url="", **kw):
        prod = (kw.get("values") or {}).get("product", "")
        barrier.wait()  # Proves item 1 and both others run concurrently!
        return {"ok": True, "status": "verified", "answer": PRICES[prod], "evidence": [{"snippet": f"Price: {PRICES[prod]}"}]}

    with patch.object(AgentActions, "_has_readonly_route", return_value=True), patch.object(AgentActions, "_start", fake_start):
        out = agent.start(
            SAY, "https://example.test/goods",
            values={"product": "Kettle"},
            others=[{"product": "Toaster"}, {"product": "Mixer"}],
        )

    assert out["status"] == "verified" and out["answer"] == "$31.00"
    assert [(r["product"], r["answer"]) for r in out["others"]] == [("Toaster", "$22.50"), ("Mixer", "$60.00")]
    eng.close()


def test_mcp_act_start_parallel_closes_speculative_sessions_if_item1_drives(tmp_path):
    """If item 1 falls back to driving during parallel start, speculative driving sessions from others are cleanly closed."""
    eng = _eng(tmp_path, Actor([]))
    agent = AgentActions(eng)
    closed_tabs: list[str] = []

    class FakeTab:
        def __init__(self, name: str):
            self.name = name

        def close(self):
            closed_tabs.append(self.name)

    class FakeWeb:
        def close(self):
            pass

    def fake_start(self, task, start_url="", **kw):
        prod = (kw.get("values") or {}).get("product", "")
        sid = f"sid_{prod}"
        fake_session = SimpleNamespace(sid=sid, tab=FakeTab(prod), web=FakeWeb(), obs={"text": ""}, more=[], look="")
        self._sessions[sid] = fake_session
        return {"ok": True, "status": "driving", "session_id": sid, "page": "page", "hint": ""}

    with patch.object(AgentActions, "_has_readonly_route", return_value=True), patch.object(AgentActions, "_start", fake_start):
        out = agent.start(
            SAY, "https://example.test/goods",
            values={"product": "Kettle"},
            others=[{"product": "Toaster"}, {"product": "Mixer"}],
        )

    assert out["status"] == "driving" and "others" not in out
    assert set(closed_tabs) == {"Toaster", "Mixer"}
    assert list(agent._sessions.keys()) == ["sid_Kettle"]
    assert len(agent._sessions["sid_Kettle"].more) == 2
    eng.close()


def test_mcp_act_start_warm_others_live_fixture(tmp_path, shop, goods):  # noqa: F811
    """End-to-end on local ShopFixture: warm MCP act_start with others returns all verified answers cleanly."""
    call, store = _mcp_call(tmp_path)
    url = f"{shop.url}/goods"
    one = call("act_start", task=SAY, start_url=url, values={"product": "Kettle"})
    el_line = next(x for x in one["page"].split("\n") if '"Kettle"' in x)
    el_num = int(el_line[1:el_line.index("]")])
    call("act_step", session_id=one["session_id"], steps=[{"verb": "click", "el": el_num, "value": ""}])
    done = call("act_done", session_id=one["session_id"], answer="$31.00", evidence="Price: $31.00")
    assert done["answer"] == "$31.00"

    warm = call("act_start", task=SAY, start_url=url, values={"product": "Mixer"},
                others=[{"product": "Kettle"}, {"product": "Toaster"}, {"product": "Blue Lamp"}])
    assert warm["status"] == "verified" and warm["answer"] == "$60.00"
    assert [r["answer"] for r in warm["others"]] == ["$31.00", "$22.50", "$9.99"]
    store.close()


def test_browser_thread_pool_capacity_matches_batch_parallelism():
    assert BrowserThread.SHARED >= 5
    assert BrowserThread.WARM_SHARED == 3
    assert BrowserThread.WARM_SHARED <= BrowserThread.SHARED


def test_first_request_can_use_a_browser_still_starting(monkeypatch):
    stop = threading.Event()
    monkeypatch.setattr(BrowserThread, "_pool", [])
    monkeypatch.setattr(BrowserThread, "_loop", lambda self: stop.wait(5))
    try:
        BrowserThread.warm_up()
        BrowserThread.warm_up()
        assert len(BrowserThread._pool) == 1
        first = BrowserThread.shared()
        assert first is BrowserThread._pool[0] and first.load == 1
        second = BrowserThread.shared()
        assert second is not first
        # Complete the queued warm-up after two real reservations have arrived.
        first._jobs.get_nowait()[1].set_result(None)
        assert first.load == second.load == 1
        assert len(BrowserThread._pool) == BrowserThread.WARM_SHARED
    finally:
        stop.set()


def test_failed_warmup_does_not_launch_more_browsers(monkeypatch):
    stop = threading.Event()
    monkeypatch.setattr(BrowserThread, "_pool", [])
    monkeypatch.setattr(BrowserThread, "_loop", lambda self: stop.wait(5))
    try:
        BrowserThread.warm_up()
        BrowserThread._pool[0]._jobs.get_nowait()[1].set_exception(RuntimeError("browser unavailable"))
        assert len(BrowserThread._pool) == 1
    finally:
        stop.set()


def test_preflight_malformed_url_does_not_abort_batch(tmp_path):
    """Malformed port in one item's URL must fall through to per-item error handling instead of aborting the batch."""
    eng = _eng(tmp_path, Actor([]))
    assert each._has_saved_route(eng, "open Kettle", "https://example.test:99999/bad") is False
    agent = AgentActions(eng)
    assert agent._has_readonly_route("open Kettle", "https://example.test:99999/bad", values={"product": "Kettle"}) is False
    eng.close()


def test_mcp_speculation_requires_all_others_validated_and_closes_on_exception(tmp_path):
    """If any sibling fails read-only preflight, speculation is skipped; if _one_other raises after popping, session is closed."""
    eng = _eng(tmp_path, Actor([]))
    agent = AgentActions(eng)
    order: list[str] = []

    def fake_preflight(self, task, start_url, values=None, skill_id=""):
        return (values or {}).get("product") != "Toaster"  # Toaster is NOT covered

    def fake_start(self, task, start_url="", **kw):
        prod = (kw.get("values") or {}).get("product", "")
        order.append(prod)
        return {"ok": True, "status": "verified", "answer": PRICES[prod], "evidence": [{"snippet": f"Price: {PRICES[prod]}"}]}

    with patch.object(AgentActions, "_has_readonly_route", fake_preflight), patch.object(AgentActions, "_start", fake_start):
        out = agent.start(
            SAY, "https://example.test/goods",
            values={"product": "Kettle"},
            others=[{"product": "Toaster"}, {"product": "Mixer"}],
        )
    assert order[0] == "Kettle"  # Kettle ran serially first because Toaster failed preflight
    assert out["status"] == "verified" and len(out["others"]) == 2

    # Verify _one_other closes popped session if told.matches raises
    closed: list[str] = []

    class BoomTab:
        def close(self):
            closed.append("tab")

    class BoomWeb:
        def close(self):
            closed.append("web")

    def fake_start_driving(self, task, start_url="", **kw):
        s = SimpleNamespace(sid="s1", tab=BoomTab(), web=BoomWeb(), obs={"text": ""})
        self._sessions["s1"] = s
        return {"ok": True, "status": "driving", "session_id": "s1"}

    with patch.object(AgentActions, "_start", fake_start_driving), patch("compass.act_agent.told.matches", side_effect=RuntimeError("boom")):
        row, sess, rec = agent._one_other({"thing": {"product": "Toaster"}, "task": "t", "url": "https://example.test", "values": {}}, "price", time.monotonic(), defer_session=True)
    assert sess is None and rec is None and "boom" in row["error"] and closed == ["tab", "web"]
    eng.close()


def test_mixed_each_batch_does_not_starve_seed_and_unblocks_tail(tmp_path):
    """With at_once=2 and 2 slow covered jobs + 2 uncovered jobs, the seed starts immediately without starvation and the tail runs alongside slow covered work."""
    eng = _eng(tmp_path, Actor([]))
    seed_started = threading.Event()
    tail_started = threading.Event()
    covered_can_finish = threading.Event()
    active = 0
    peak = 0
    lock = threading.Lock()

    def fake_has(engine, task, url):
        return "Kettle" in task or "Blue Lamp" in task

    def fake_run(self, task, start_url, **kw):
        nonlocal active, peak
        with lock:
            active += 1
            peak = max(peak, active)
        try:
            thing = (kw.get("given") or {}).get("product", "")
            if thing == "Kettle":
                # Must NOT starve the seed (Toaster) or block the uncovered tail (Mixer)
                assert seed_started.wait(timeout=3.0), "covered item starved the serial seed!"
                assert tail_started.wait(timeout=3.0), "uncovered tail waited for slow covered item!"
                covered_can_finish.set()
            elif thing == "Blue Lamp":
                assert seed_started.wait(timeout=3.0)
            elif thing == "Toaster":
                seed_started.set()
            elif thing == "Mixer":
                tail_started.set()
                covered_can_finish.wait(timeout=3.0)
            return CompassResult(status="verified", answer=PRICES[thing], source="action_cold")
        finally:
            with lock:
                active -= 1

    with patch.object(each, "_has_saved_route", fake_has), patch.object(ActionRunner, "run", fake_run):
        got = each.run(eng, SAY, ["Kettle", "Blue Lamp", "Toaster", "Mixer"], "https://example.test/goods", at_once=2)

    assert [r.metadata["thing"] for r in got] == ["Kettle", "Blue Lamp", "Toaster", "Mixer"]
    assert all(r.ok for r in got), [(r.metadata["thing"], r.status, r.reason) for r in got]
    assert peak <= 2
    assert seed_started.is_set() and tail_started.is_set()
    eng.close()


def test_discarded_mcp_speculation_leaves_store_stats_untouched(tmp_path, shop, goods):  # noqa: F811
    """When item 1 enters driving during speculative parallel start, discarded siblings write zero runs/uses/failures to the store."""
    call, store = _mcp_call(tmp_path)
    url = f"{shop.url}/goods"
    one = call("act_start", task=SAY, start_url=url, values={"product": "Kettle"})
    el_line = next(x for x in one["page"].split("\n") if '"Kettle"' in x)
    el_num = int(el_line[1:el_line.index("]")])
    call("act_step", session_id=one["session_id"], steps=[{"verb": "click", "el": el_num, "value": ""}])
    done = call("act_done", session_id=one["session_id"], answer="$31.00", evidence="Price: $31.00")
    assert done["answer"] == "$31.00"

    runs_before = store.stats()["total_runs"]
    # Trigger parallel start where item 1 ("Wardrobe") is missing on /goods -> enters driving, while Toaster succeeds speculatively
    miss = call("act_start", task=SAY, start_url=url, values={"product": "Wardrobe"}, others=[{"product": "Toaster"}])
    assert miss["status"] == "driving" and "others" not in miss
    assert store.stats()["total_runs"] == runs_before  # discarded speculative sibling was NOT recorded!
    assert call("act_close", session_id=miss["session_id"])["closed"]
    store.close()


def test_speculative_replay_filters_non_readonly_alternatives_and_isolates_record_errors(tmp_path):
    """Speculative replay never offers non-read-only same-summary alternatives; recording failures never close registered sessions."""
    eng = _eng(tmp_path, Actor([]))
    agent = AgentActions(eng)
    site = "example.test"
    readonly_skill = {
        "skill_id": "ro1", "site": site, "summary": "check {product}", "start_url": "https://example.test/goods",
        "params": ["product"], "steps": [{"verb": "click", "target": {"role": "link", "name": "{product}"}}],
        "answer": {"kind": "field", "label": "Price"}, "uses": 2, "failures": 0,
    }
    commit_alt = {
        "skill_id": "rw1", "site": site, "summary": "check {product}", "start_url": "https://example.test/goods",
        "params": ["product"], "steps": [{"verb": "click", "target": {"role": "button", "name": "Place order"}}],
        "sends": True, "answer": {"kind": "field", "label": "Price"}, "uses": 1, "failures": 0,
    }
    eng.store.save_action_skill(readonly_skill)
    eng.store.save_action_skill(commit_alt)

    seen_alts: list[list[str]] = []

    def fake_runner_replay(web, skill, values, trace, alts=None, **kw):
        seen_alts.append([a["skill_id"] for a in (alts or [])])
        return None, False, "off_route", None, "", skill

    with patch.object(agent.runner, "_replay", fake_runner_replay), patch.object(agent, "_replayed", return_value={"ok": False, "status": "driving"}):
        web = SimpleNamespace(login=None, held=None, close=lambda: None)
        agent._replay("check Kettle", "https://example.test/goods", site, "k1", False, web, readonly_skill, {"product": "Kettle"}, "template", mutate_store=False)
        agent._replay("check Kettle", "https://example.test/goods", site, "k1", False, web, readonly_skill, {"product": "Kettle"}, "template", mutate_store=True)

    assert seen_alts[0] == []        # speculative replay excluded the non-read-only alternative
    assert seen_alts[1] == ["rw1"]   # normal replay still receives same-summary alternatives

    # If _record raises while accepting a parallel batch, accepted results still return and sibling sessions stay open & registered
    closed: list[str] = []
    sess = SimpleNamespace(sid="s_keep", tab=SimpleNamespace(close=lambda: closed.append("tab")), web=SimpleNamespace(close=lambda: closed.append("web")))
    fake_trace = SimpleNamespace(mode="replay")
    jobs = [
        {"thing": {"product": "Toaster"}, "task": "t1", "url": "https://example.test", "values": {}},
        {"thing": {"product": "Mixer"}, "task": "t2", "url": "https://example.test", "values": {}},
    ]

    def fake_one_other(job, look, began, session="", **kw):
        if job["thing"]["product"] == "Toaster":
            return {"product": "Toaster", "answer": "$24.00"}, None, (site, SimpleNamespace(), fake_trace)
        return {"product": "Mixer", "session_id": "s_keep"}, sess, None

    with patch.object(agent, "_start", return_value={"ok": True, "status": "verified", "answer": "$31.00"}), \
         patch.object(agent, "_one_other", side_effect=fake_one_other), \
         patch.object(agent.runner, "_save_trace"), \
         patch.object(eng, "_record", side_effect=RuntimeError("db busy")):
        out, rows = agent._start_parallel("t0", "https://example.test", {}, jobs, "", time.monotonic(), {})

    assert out["status"] == "verified"
    assert len(rows) == 2
    assert closed == []
    assert "s_keep" in agent._sessions
    eng.close()
