"""Which browser opens the pages: the default, one on this machine, or one that is already running; and what pages see of it."""
from __future__ import annotations

import argparse
import socket

import pytest

from atlas.compass.pageweb import BrowserChoice, BrowserThread, PageError
from benchmarks.actions_v1 import fixture
from compass.browser_flags import add_browser_flags, browser_from
from compass.engine import Compass
from tests.test_compass_actions import Actor

pytestmark = pytest.mark.filterwarnings("ignore")
ABOUT = """<p id=a></p><p id=b></p><p id=c></p><script>a.textContent = 'Language: ' + navigator.language; b.textContent = 'Zone: ' + Intl.DateTimeFormat().resolvedOptions().timeZone;
  navigator.geolocation.getCurrentPosition(p => c.textContent = 'Near: ' + p.coords.latitude + ' / ' + p.coords.longitude, () => c.textContent = 'Near: unknown');</script>"""


class Playwright:
    """Stands in for Playwright: only the browsers in ``have`` are installed."""

    def __init__(self, *have):
        self.have, self.asked = have, []
        self.chromium = self

    def launch(self, *, headless, channel):
        self.asked.append((channel, headless))
        if channel not in self.have:
            raise RuntimeError("BrowserType.launch: Executable doesn't exist at C:/x")
        return channel or "own"


def _ask(tmp_path, monkeypatch, browser, answer):
    monkeypatch.setitem(fixture.EXTRA_PAGES, "/about", ("About", ABOUT))
    fx = fixture.ShopFixture()
    names = [a.partition(":")[0] for a in answer]
    eng = Compass(db_path=tmp_path / "c.sqlite", browser=browser, complete=Actor([{"steps": [("wait", None, "1")]}, {"done": True, "evidence": "\n".join(answer), "table": {
        "names": names, "rows": [[a.partition(": ")[2] for a in answer]]}}]))
    try:
        return eng.act(f"On {fx.url}/about tell me the language, the zone and the place", f"{fx.url}/about", fallback=False)
    finally:
        eng.close()
        fx.close()


def test_language_zone_and_location_are_what_was_asked_for(tmp_path, monkeypatch):
    choice = BrowserChoice(locale="fr-FR", timezone="America/New_York", location=(48.85, 2.35))
    r = _ask(tmp_path, monkeypatch, choice, ["Language: fr-FR", "Zone: America/New_York", "Near: 48.85 / 2.35"])
    assert r.ok and r.metadata["data"]["Near"] == "48.85 / 2.35", r.metadata


def test_a_running_browser_is_used_in_a_window_of_its_own(tmp_path, monkeypatch):
    from playwright.sync_api import sync_playwright
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    with sync_playwright() as pw:
        theirs = pw.chromium.launch(args=[f"--remote-debugging-port={port}"])
        page = theirs.new_context().new_page()
        page.set_content("<h1>Mine</h1>")
        r = _ask(tmp_path, monkeypatch, f"http://127.0.0.1:{port}", ["Language: en-GB", "Near: unknown"])
        assert r.ok and page.inner_text("h1") == "Mine", r.metadata  # the user's own tab is as it was
        theirs.close()


def test_the_default_takes_what_this_machine_has():
    pw = Playwright("msedge")
    assert BrowserChoice().start(pw) == "msedge" and [c for c, _ in pw.asked] == ["chromium", None, "chrome", "msedge"]
    assert BrowserChoice().start(Playwright(None, "chrome")) == "own"
    with pytest.raises(PageError, match="no chrome on this machine"):
        BrowserChoice("chrome").start(Playwright(None, "msedge"))  # what was asked for, or nothing
    with pytest.raises(PageError, match="playwright install chromium"):
        BrowserChoice().start(Playwright())


def test_a_shown_window_is_really_shown():
    pw = Playwright(None)
    BrowserChoice(headless=False).start(pw)
    assert pw.asked == [(None, False)] and Compass(db_path=":memory:", headless=False).browser == BrowserChoice(headless=False)


def test_each_kind_of_browser_has_its_own_pool(monkeypatch):
    monkeypatch.setattr(BrowserThread, "_pool", [])
    monkeypatch.setattr(BrowserThread, "_loop", lambda self: self._jobs.get())
    a, b, c = BrowserThread.shared(), BrowserThread.shared(BrowserChoice("chrome")), BrowserThread.shared(BrowserChoice("chrome", locale="de-DE"))
    b.done()
    assert a.choice.name == "" and b.choice.name == c.choice.name == "chrome" and BrowserThread.shared(BrowserChoice("chrome")) is b
    for t in (a, b, c):
        t._jobs.put(None)


def test_the_options():
    parser = argparse.ArgumentParser()
    add_browser_flags(parser)
    got = lambda *a: browser_from(parser, parser.parse_args(a))  # noqa: E731
    assert got() == BrowserChoice() and got("--browser", "chrome", "--show") == BrowserChoice("chrome", headless=False)
    assert got("--location=51.5,-0.12", "--timezone", "Europe/London").location == (51.5, -0.12)
    for bad in (["--browser", "netscape"], ["--location", "London"], ["--location", "151,0"], ["--location", "5"]):
        with pytest.raises(SystemExit):
            got(*bad)
