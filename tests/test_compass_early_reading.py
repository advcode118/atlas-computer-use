"""While Compass still watches the page for the answer line, it already asks the model to read it: the reply counts only for the very same page."""
from __future__ import annotations

import time

import pytest

from tests.test_compass_actions import Actor, _eng
from tests.test_compass_several import _go, page, shop  # noqa: F401

pytestmark = pytest.mark.filterwarnings("ignore")
FIRST = {"steps": [("click", ("link", "Oak"), "")], "expect": "Height {answer}", "answer": "1 m", "params": {"tree": "Oak"}}


def _trees(page, beech: str):  # noqa: F811
    page("/trees", "<h1>Trees</h1><p><a href='/oak'>Oak</a></p><p><a href='/beech'>Beech</a></p>")
    page("/oak", "<h1>Oak</h1><p>Height 20 m</p>", "Oak")
    page("/beech", f"<h1>Beech</h1>{beech}", "Beech")


def _ask(eng, shop, tree):  # noqa: F811
    return _go(eng, shop, "/trees", f"open the page of {tree} and tell me its height")


def test_the_page_is_read_while_it_is_still_watched(tmp_path, shop, page):  # noqa: F811
    _trees(page, "<p>It grows to 31 m.</p>")
    actor = Actor([FIRST, {"read": {"sleep": 0.5, "answer": "31 m", "evidence": "It grows to 31 m."}}])
    eng = _eng(tmp_path, actor)
    assert _ask(eng, shop, "Oak").answer == "20 m" and not actor.reads
    r = _ask(eng, shop, "Beech")
    look = next(t for t in r.metadata["trace"]["turns"] if t.get("read"))
    assert r.answer == "31 m" and len(actor.reads) == 1 and look["early"] and look["s"] < 0.4, look
    eng.close()


def test_a_reply_about_a_page_that_has_changed_since_does_not_count(tmp_path, shop, page):  # noqa: F811
    _trees(page, "<p id=h>It grows to 0 m.</p><script>setTimeout(() => h.textContent = 'It grows to 31 m.', 900)</script>")
    actor = Actor([FIRST, {"read": {"answer": "0 m", "evidence": "It grows to 0 m."}}, {"read": {"answer": "31 m", "evidence": "It grows to 31 m."}}])
    eng = _eng(tmp_path, actor)
    _ask(eng, shop, "Oak")
    r = _ask(eng, shop, "Beech")
    assert r.answer == "31 m" and r.model_calls == len(actor.reads) == 2 and "0 m" in actor.reads[0] and "31 m" in actor.reads[1]
    eng.close()


def test_a_question_nobody_waited_for_is_counted(tmp_path, shop, page):  # noqa: F811
    _trees(page, "<p id=h>One moment</p><script>setTimeout(() => h.textContent = 'Height 31 m', 1000)</script>")
    actor = Actor([FIRST, {"read": {"sleep": 4}}])
    eng = _eng(tmp_path, actor)
    _ask(eng, shop, "Oak")
    t0 = time.monotonic()
    r = _ask(eng, shop, "Beech")
    assert r.answer == "31 m" and time.monotonic() - t0 < 4  # the line came after all
    assert len(actor.reads) == 1 and r.model_calls >= 1 and 0 < r.usd < 0.01, (r.model_calls, r.usd)
    eng.close()
