"""A list whose every item has a saved route runs side by side from the start, without the first item going alone."""
from __future__ import annotations

import threading
import time
from unittest.mock import patch

import pytest

from compass import each
from compass.act_runner import ActionRunner
from compass.engine import CompassResult
from tests.test_compass_actions import Actor, _eng
from tests.test_compass_several import page, shop  # noqa: F401

pytestmark = pytest.mark.filterwarnings("ignore")

PRICES = {"Kettle": "$31.00", "Toaster": "$22.50", "Blue Lamp": "$9.99", "Mixer": "$60.00"}
WAY = {"steps": [{"verb": "click"}]}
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

    with patch.object(each, "_saved_route", return_value=WAY), patch.object(ActionRunner, "run", fake_run):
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

    with patch.object(each, "_saved_route", return_value=None), patch.object(ActionRunner, "run", fake_run):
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

    with patch.object(each, "_saved_route", return_value=WAY), patch.object(ActionRunner, "run", fake_run):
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

    with patch.object(each, "_saved_route", return_value=WAY), patch.object(ActionRunner, "run", fake_run):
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
    assert each._saved_route(eng, SAY.format(product="Toaster"), url)
    assert each._saved_route(eng, SAY.format(product="Mixer"), url)
    # Warm batch runs without model calls and returns exact answers in order
    got = eng.act_each(SAY, ["Toaster", "Blue Lamp", "Mixer"], url, at_once=3)
    assert [(r.metadata["thing"], r.answer) for r in got] == [
        ("Toaster", "$22.50"), ("Blue Lamp", "$9.99"), ("Mixer", "$60.00"),
    ]
    assert sum(r.model_calls for r in got) == 0
    eng.close()


def test_preflight_malformed_url_does_not_abort_batch(tmp_path):
    """Malformed port in one item's URL must fall through to per-item error handling instead of aborting the batch."""
    eng = _eng(tmp_path, Actor([]))
    assert each._saved_route(eng, "open Kettle", "https://example.test:99999/bad") is None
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
        return WAY if "Kettle" in task or "Blue Lamp" in task else None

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

    with patch.object(each, "_saved_route", fake_has), patch.object(ActionRunner, "run", fake_run):
        got = each.run(eng, SAY, ["Kettle", "Blue Lamp", "Toaster", "Mixer"], "https://example.test/goods", at_once=2)

    assert [r.metadata["thing"] for r in got] == ["Kettle", "Blue Lamp", "Toaster", "Mixer"]
    assert all(r.ok for r in got), [(r.metadata["thing"], r.status, r.reason) for r in got]
    assert peak <= 2
    assert seed_started.is_set() and tail_started.is_set()
    eng.close()
