"""Google's linker adds "_gl=1*1ghextv*..." to an address when a link is clicked, another one each time. The page is the same, and a repeat took it for another."""
import pytest

from benchmarks.actions_v1 import fixture
from compass.actions import _path_key, _path_matches, untracked
from tests.test_compass_keep_facts import _eng, _go, site  # noqa: F401

LINK = """<h1>Games</h1><a id=a href='/medals'>Medals</a><script>a.addEventListener('click', () => {
    a.href = '/medals?' + %r + '_gl=1*' + Math.random().toString(36).slice(2) + '*_up*MQ..*_ga*' + Date.now(); });</script>"""
ASK = "how many medals did Norway win in Sochi and Rio together?"


@pytest.mark.parametrize("address, want", [
    ("https://a.org/r?_gl=1*1gh*_up*MQ..*_ga*MT", "https://a.org/r"), ("https://a.org/r?q=1&_gl=1*a&p=2", "https://a.org/r?q=1&p=2"),
    ("https://a.org/r?utm_source=x&utm_medium=y#top", "https://a.org/r#top"), ('{"url": "https://a.org/r?q=1&fbclid=Iw", "x": 1}', '{"url": "https://a.org/r?q=1", "x": 1}'),
    ("https://a.org/r?gl=us&my_gl=3&ref=7", "https://a.org/r?gl=us&my_gl=3&ref=7"), ("who? & why?", "who? & why?"), ("https://a.org/?q=why?&x=1", "https://a.org/?q=why?&x=1")])
def test_only_what_tells_where_somebody_came_from_is_left_out(address, want):
    assert untracked(address) == want


def test_addresses_are_the_same_without_it():
    assert _path_key("https://a.org/r?p=2&_gl=1*a") == "/r?p=2"
    assert _path_matches("/r?p=2&_gl=1*a", "https://a.org/r?p=2&_gl=1*b", {}) and not _path_matches("/r?p=2&_gl=1*a", "https://a.org/r?p=3&_gl=1*a", {})


@pytest.mark.parametrize("more", ["", "g=rio&"])
def test_a_repeat_knows_the_page_again(tmp_path, site, monkeypatch, more):  # noqa: F811
    """A sum over two pages is no route: only the pages that still say the same settle it without a model."""
    monkeypatch.setitem(fixture.EXTRA_PAGES, "/games", ("Games", "<p>Norway in Sochi: 11</p>" + LINK % more))
    monkeypatch.setitem(fixture.EXTRA_PAGES, "/medals", ("Medals", "<h1>Medals</h1><p>Norway in Rio: 14</p>"))
    eng, actor = _eng(tmp_path, [{"steps": [("click", ("link", "Medals"), "")], "keep": ["Norway in Sochi = 11"]},
                                 {"done": True, "worked": "25", "how": "total", "of": ["11", "14"], "evidence": ""}])
    r = _go(eng, site, ASK, "/games")
    assert r.answer == "25" and not r.learned and "_gl" not in "\n".join(actor.seen), r.reason
    r = _go(eng, site, ASK, "/games")
    assert (r.answer, r.model_calls, r.metadata.get("replay_failed")) == ("25", 0, None)
    eng.close()
