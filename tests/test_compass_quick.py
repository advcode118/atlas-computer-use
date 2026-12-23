"""Answer first, learn afterwards."""
from __future__ import annotations

import json
import threading
from pathlib import Path

import compass.engine as engine
from compass.engine import Compass
from tests.test_compass_v1 import _good_item_skill, local_site  # noqa: F401


def _reply(**said):
    said = {"action": "open", "urls": [], "quote": "", "source_url": "", "answer": "", **said}
    return {"text": json.dumps(said), "json": said, "usd": 0.001, "attempts": 1}


def _model(site, answers, *, gate=None, learn_item="apple"):
    """`answers`: what the model says after its first turn, in order."""
    left, calls = list(answers), []

    def complete(*, tag, **kw):
        calls.append(tag)
        if tag == "compass_quick":
            if len(kw["messages"]) == 1:
                return _reply(urls=[{"url": f"{site.url}item/apple", "render": False}])
            return _reply(**left.pop(0))
        if tag == "compass_learn":
            if gate:
                assert gate.wait(20)
            return {"text": _good_item_skill(site.url, learn_item), "usd": 0.002, "attempts": 1}
        if tag == "compass_cold":
            return {"text": "CANNOT_ANSWER: no", "usd": 0.001, "attempts": 1}
        raise AssertionError(tag)

    return complete, calls


def _right(site):
    return {"action": "answer", "answer": "$1.50", "quote": "Price: $1.50", "source_url": f"{site.url}item/apple"}


def test_answer_returns_before_the_skill_is_written(tmp_path: Path, local_site):  # noqa: F811
    gate = threading.Event()
    complete, calls = _model(local_site, [_right(local_site)], gate=gate)
    eng = Compass(db_path=tmp_path / "c.db", complete=complete)
    r = eng.run("What is the price of apple?", local_site.url, fallback=False)
    assert (r.answer, r.source, r.learned) == ("$1.50", "live_read", False)
    assert r.evidence[0].url.endswith("/item/apple")
    before = r.usd
    gate.set()
    eng.wait_learning()
    assert r.learned and r.skill_id and r.usd > before  # the learning cost is counted too
    calls.clear()
    again = eng.run("What is the price of banana?", local_site.url, fallback=False)
    assert (again.answer, again.source, calls) == ("$0.95", "sibling_replay", [])
    eng.close()


def test_close_still_saves_the_skill(tmp_path: Path, local_site):  # noqa: F811
    gate = threading.Event()
    complete, _ = _model(local_site, [_right(local_site)], gate=gate)
    eng = Compass(db_path=tmp_path / "c.db", complete=complete)
    eng.run("What is the price of apple?", local_site.url, fallback=False)
    eng.close()
    gate.set()
    engine._join_learners()
    eng = Compass(db_path=tmp_path / "c.db", complete=complete)
    assert len(eng.store.all_skills()) == 1
    eng.close()


def test_made_up_quote_or_value_is_never_returned(tmp_path: Path, local_site):  # noqa: F811
    bad = [{**_right(local_site), "answer": "$9.99"}, {**_right(local_site), "quote": "Price today: $1.50"}, {**_right(local_site), "answer": "$7.00", "quote": "Price: $7.00"}]
    complete, calls = _model(local_site, bad)
    eng = Compass(db_path=tmp_path / "c.db", complete=complete)
    r = eng.run("What is the price of apple?", local_site.url, fallback=False)
    assert r.answer is None and not r.ok
    assert calls.count("compass_quick") == 4
    eng.close()


def test_two_items_with_the_same_answer_still_replay(tmp_path: Path, local_site):  # noqa: F811
    local_site.items["banana"]["price"] = "$1.50"
    complete, calls = _model(local_site, [_right(local_site)])
    eng = Compass(db_path=tmp_path / "c.db", complete=complete)
    eng.run("What is the price of apple?", local_site.url, fallback=False)
    eng.wait_learning()
    calls.clear()
    r = eng.run("What is the price of banana?", local_site.url, fallback=False)
    assert (r.answer, r.source, calls) == ("$1.50", "sibling_replay", [])
    eng.close()


def test_same_answer_needs_the_page_to_tie_it_to_the_new_item():
    from atlas.compass.pagedoc import Page
    from compass.verify import PageEvidence, _answer_is_about

    def about(new, old, url, text="MIT"):
        ev = [PageEvidence(url=url, title="", status=200, opened_with="http", snippet="", captured_at=0)]
        return _answer_is_about("MIT", new, old, ev, [Page(url, url, 200, "text/plain", text)])

    new, old = {"item": "banana"}, {"item": "apple"}
    assert about(new, old, "http://x.test/item/banana")
    assert about({"pkg": "a/banana"}, {"pkg": "a/apple"}, "http://x.test/p/a/banana")
    assert about(new, old, "http://x.test/all", "apple | MIT\nbanana | MIT")
    assert not about(new, old, "http://x.test/item/apple")
    assert not about(new, old, "http://x.test/all", "apple | MIT\nbanana | GPL")
    assert not about(new, old, "http://x.test/item/banana-split")
    assert not about({"item": "banana", "col": "origin"}, {"item": "apple", "col": "price"}, "http://x.test/item/banana")


def test_the_server_starts_without_the_old_engine():
    """The package ``atlas.compass`` also holds an engine that Compass does not use; importing it took a sixth of the start."""
    import subprocess
    import sys
    said = subprocess.run([sys.executable, "-c", "import sys, compass.mcp_server, compass.act_agent; print('atlas.compass.engine' in sys.modules); from atlas.compass import CompassEngine; print(CompassEngine.__name__)"],
                          capture_output=True, text=True, stdin=subprocess.DEVNULL, timeout=60).stdout.split()
    assert said == ["False", "CompassEngine"], said
