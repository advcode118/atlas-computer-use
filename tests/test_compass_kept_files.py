"""Pages load as in an ordinary browser: images too, and a file the site lets everybody keep is not downloaded again by the next task."""
from __future__ import annotations

import threading
from collections import Counter
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace

import pytest

from atlas.compass import pageweb
from atlas.compass.pageweb import BrowserSession, BrowserThread, KeptFiles, Web

pytestmark = pytest.mark.filterwarnings("ignore")

DAY = "public, max-age=86400"
FILES = {  # path: what kind it is, what it says, its headers
    "/a.js": ("text/javascript", "document.title += ' a'", {"Cache-Control": DAY, "Last-Modified": "Wed, 01 Jan 2025 00:00:00 GMT"}),
    "/b.js?v=1.4.2": ("text/javascript", "document.title += ' b'", {"Cache-Control": DAY}),
    "/prices.js": ("text/javascript", "document.title += ' prices'", {"Cache-Control": DAY}),  # good for a day, says the site, but nothing says that it stays the same
    "/a.css": ("text/css", "h1{color:rgb(1,2,3)}", {"Cache-Control": "max-age=600, immutable", "Vary": "Accept-Encoding"}),
    "/a.svg": ("image/svg+xml", "<svg xmlns='http://www.w3.org/2000/svg' width='9' height='9'/>", {"Cache-Control": DAY}),
    "/mine.js?v=1.4.2": ("text/javascript", "document.title += ' mine'", {"Cache-Control": "private, max-age=600"}),
    "/cookie.js?v=1.4.2": ("text/javascript", "document.title += ' cookie'", {"Cache-Control": DAY, "Set-Cookie": "id=7"}),
    "/origin.js?v=1.4.2": ("text/javascript", "document.title += ' origin'", {"Cache-Control": DAY, "Vary": "Origin"}),
    "/soon.js?v=1.4.2": ("text/javascript", "document.title += ' soon'", {"Cache-Control": "max-age=5"}),
    "/old.js?v=1.4.2": ("text/javascript", "document.title += ' old'", {"Cache-Control": "max-age=600", "Age": "590"}),
    "/unsaid.js": ("text/javascript", "document.title += ' unsaid'", {}),
    "/data": ("application/json", '{"price": 5}', {"Cache-Control": DAY}),
}
PAGE = ("<title>p</title><h1>Hello</h1><p>" + "word " * 60 + "</p><img src=/a.svg><link rel=stylesheet href=/a.css>"
        + "".join(f"<script src={p}></script>" for p in FILES if ".js" in p) + "<script>fetch('/data').then(r => r.json()).then(d => document.title += ' ' + d.price)</script>")


@pytest.fixture
def site(monkeypatch):
    asked = Counter()

    class Site(BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            asked[self.path] += 1
            kind, body, more = FILES.get(self.path) or ("text/html", PAGE, {"Cache-Control": DAY})
            self.send_response(200)
            for k, v in {"Content-Type": kind, "Content-Length": str(len(body)), **more}.items():
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(body.encode())

        def log_message(self, *a):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Site)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    monkeypatch.setattr(pageweb, "_FILES", KeptFiles())
    yield SimpleNamespace(url=f"http://localhost:{server.server_port}/", asked=asked)
    server.shutdown()


def _visit(site, **how):
    web = Web(f"read {site.url}", fresh=True, **how)
    tab = BrowserSession(web, site.url)
    try:
        tab._run(lambda _: tab._tab.wait_for_function("document.title.endsWith('5')"))
        return tab._run(lambda _: (tab._tab.title(), tab._tab.evaluate("[getComputedStyle(document.querySelector('h1')).color, document.images[0].naturalWidth]")))
    finally:
        web.close()


def test_the_next_task_downloads_only_what_may_have_changed(site):
    first = _visit(site)
    assert first[1] == ["rgb(1, 2, 3)", 9] and set(site.asked.values()) == {1}, (first, site.asked)
    assert _visit(site) == first
    again = {p for p, n in site.asked.items() if n == 2}
    assert set(FILES) - again == {"/a.js", "/b.js?v=1.4.2", "/a.css", "/a.svg"} and "/" in again, site.asked


def test_a_signed_in_window_neither_keeps_nor_gets(site):
    signed_in = {"state": {"cookies": [], "origins": []}}
    _visit(site, **signed_in)
    assert not pageweb._FILES._files
    _visit(site)
    _visit(site, **signed_in)
    assert site.asked["/a.js"] == 3


def test_a_script_is_kept_only_when_it_stays_the_same():
    yes = lambda url, **h: KeptFiles.settled(url, h)  # noqa: E731
    assert yes("https://x.example/app.3f9ac21b77.js") and yes("https://x.example/jquery-3.7.1.min.js") and yes("https://x.example/a.js", **{"cache-control": "max-age=9, immutable"})
    for url in ("https://x.example/a.js", "https://x.example/20261224.js", "https://x.example/feedback.js", "https://x.example/rates.js?t=1766534400"):
        assert not yes(url, **{"cache-control": "max-age=86400", "last-modified": "never"}), url


def test_another_site_does_not_learn_what_was_loaded_here(site):
    _visit(site)
    asks = lambda page, url: SimpleNamespace(method="GET", resource_type="script", url=url, frame=SimpleNamespace(page=SimpleNamespace(url=page)))  # noqa: E731
    assert pageweb._FILES.get(asks(site.url, site.url + "a.js")) and pageweb._FILES.get(asks("https://other.example/", site.url + "a.js")) is None


def test_what_is_kept_stays_small(site, monkeypatch):
    monkeypatch.setattr(KeptFiles, "MOST", 60)
    _visit(site)
    kept = pageweb._FILES
    assert 0 < kept._size <= 60 and kept._size == sum(len(x[2]) for x in kept._files.values())


def test_a_new_driver_is_started_when_the_old_one_has_died(site):
    thread = BrowserThread()

    def dies(browser):
        browser.close()
        raise RuntimeError("gone")
    with pytest.raises(RuntimeError):
        thread.run(dies)
    start, calls = thread.choice.start, []

    class Choice:
        name, headless = "", True

        def start(self, pw):
            calls.append(pw)
            if len(calls) == 1:
                raise ConnectionError("the driver is dead")
            return start(pw)
    thread.choice = Choice()
    assert thread.run(lambda b: b.is_connected()) and len(calls) == 2 and calls[0] is not calls[1]


def test_a_browser_that_never_starts_fails_each_task_and_does_not_hang():
    class Choice:
        name, headless = "", True

        def start(self, pw):
            raise ConnectionError("no browser")
    thread = BrowserThread(Choice())
    for _ in range(2):
        with pytest.raises(ConnectionError):
            thread.run(lambda b: b, timeout=30)
