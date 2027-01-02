"""Pages read beside the steps with ``peek``: all at once also where a script draws them, and read again by an exact repeat without a model."""
from __future__ import annotations

import time

import pytest

from atlas.compass.pageweb import Web
from tests.test_compass_actions import _eng
from tests.test_compass_several import page, shop  # noqa: F401

pytestmark = pytest.mark.filterwarnings("ignore")
KINDS = {"Mashed": 95, "Autumn": 80, "Starry": 90}


def _drawn(text: str, after_ms: int = 900) -> str:
    return f"<div id=x></div><script>setTimeout(() => {{ x.innerHTML = `{text}` }}, {after_ms})</script>"


def _squashes(page, draw, **days):  # noqa: F811
    page("/squash", "<h1>Squash</h1>" + "".join(f"<p><a href='/sq/{k.lower()}'>{k}</a></p>" for k in KINDS))
    for k, d in {**KINDS, **days}.items():
        page(f"/sq/{k.lower()}", draw(f"<h1>{k}</h1><p>Days to maturity: {d} days</p><p>{'A fine squash for the garden. ' * 9}</p>"))


def _model(answers: list[str], before=()):
    """Peeks into all three, then answers."""
    seen: list[str] = []

    def complete(**kw):
        prompt = kw["messages"][0]["content"]
        seen.append(prompt)
        if "PEEKED PAGES" in prompt:
            then = {"answer": answers[0], "evidence": f"Days to maturity: {answers[0]}", "params": []}
        else:
            ids = [next(x for x in prompt.split("\n") if f'"{k}"' in x).split("]")[0].strip("[") for k in KINDS]
            then = {"steps": [*before, {"verb": "peek", "el": -1, "value": ",".join(ids)}], "expect": "", "answer": "", "last": False, "params": []}
        return {"json": {"note": "", "then": then}, "attempts": 1, "usd": 0.0}
    return complete, seen


def test_pages_that_a_script_draws_load_side_by_side(page, shop):  # noqa: F811
    for n in range(6):
        page(f"/drawn/{n}", _drawn(f"<h1>Thing {n}</h1><p>{'Words about it. ' * 20}</p>", 1500))
    page("/plain", "<h1>Plain</h1><p>" + "It needs no script at all. " * 9 + "</p>")
    urls = [*(f"{shop.url}/drawn/{n}" for n in range(6)), f"{shop.url}/plain", "http://127.0.0.1:9/gone"]
    web = Web(f"{shop.url} http://127.0.0.1:9/", commit_approved=False, fresh=True)
    web.side_by_side(urls[:1])  # the browser is up
    t0 = time.monotonic()
    got = web.side_by_side(urls)
    took = time.monotonic() - t0
    web.close()
    assert got[-1] is None and all(w in g.text for g, w in zip(got, [*(f"Thing {n}" for n in range(6)), "no script at all"]))
    assert took < 6 * 1.5, took  # one after another they would need that for the scripts alone


@pytest.mark.parametrize("draw", [str, _drawn])
def test_an_exact_repeat_reads_the_pages_beside_again_without_a_model(tmp_path, page, shop, draw):  # noqa: F811
    _squashes(page, draw)
    complete, seen = _model(["80 days"])
    eng, url = _eng(tmp_path, complete), f"{shop.url}/squash"
    say = f"On {url} which variety has the fewest days to maturity? Give the days."
    assert eng.act(say, url, fallback=False).answer == "80 days"
    for _ in range(2):
        r = eng.act(say, url, fallback=False)
        assert (r.status, r.answer, r.model_calls, r.source) == ("verified", "80 days", 0, "action_exact_replay"), r.metadata
        assert r.evidence[0].url.endswith("/sq/autumn") and "80 days" in r.evidence[0].snippet
    assert len(seen) == 2
    eng.close()


@pytest.mark.parametrize("draw", [str, _drawn])
def test_one_page_beside_that_changed_and_the_model_looks_again(tmp_path, page, shop, draw):  # noqa: F811
    """The list and the page with the old answer stay: only another of the pages that were compared says something new."""
    _squashes(page, draw)
    answers = ["80 days"]
    complete, seen = _model(answers)
    eng, url = _eng(tmp_path, complete), f"{shop.url}/squash"
    say = f"On {url} which variety has the fewest days to maturity? Give the days."
    assert eng.act(say, url, fallback=False).answer == "80 days"
    _squashes(page, draw, Starry=71)
    answers[0] = "71 days"
    r = eng.act(say, url, fallback=False)
    assert r.answer == "71 days" and r.model_calls == 2 and r.metadata["replay_failed"]["why"] == "page_changed", r.metadata
    eng.close()


def test_a_wait_on_the_way_is_no_reason_to_ask_the_model_again(tmp_path, page, shop):  # noqa: F811
    _squashes(page, str)
    complete, _ = _model(["80 days"], before=[{"verb": "wait", "el": -1, "value": "3"}])
    eng, url = _eng(tmp_path, complete), f"{shop.url}/squash"
    say = f"On {url} which variety has the fewest days to maturity? Give the days."
    assert eng.act(say, url, fallback=False).answer == "80 days"
    r = eng.act(say, url, fallback=False)
    assert r.answer == "80 days" and r.model_calls == 0, r.metadata
    eng.close()


def test_a_page_beside_is_read_to_its_end_while_its_data_comes_in(tmp_path, page, shop):  # noqa: F811
    """A museum's page shows its picture's name at once, and the number that was asked for after two more rounds of data."""
    _squashes(page, str)
    for k, d in KINDS.items():
        page(f"/sq/{k.lower()}", f"<div id=x></div><script>const more = t => {{ x.innerHTML += t }}; more(`<h1>{k}</h1><p>{'A fine squash. ' * 20}</p>`);"
             f"(async () => {{ await fetch('/slow-page?wait=2.1'); more('<p>It likes the sun.</p>'); await fetch('/slow-page?wait=2.1'); more('<p>Days to maturity: {d} days</p>') }})()</script>")
    complete, seen = _model(["80 days"])
    eng, url = _eng(tmp_path, complete), f"{shop.url}/squash"
    r = eng.act(f"On {url} which variety has the fewest days to maturity? Give the days.", url, fallback=False)
    assert all(f"Days to maturity: {d} days" in seen[1] for d in KINDS.values()) and r.answer == "80 days", r.reason
    eng.close()
