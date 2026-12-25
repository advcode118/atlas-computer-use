"""How long a run waited for pages to load, measured the same way for both tools and outside of both.

A load begins when Chrome asks for a new document for the tab itself (not a frame) and ends when that document's content
is there (DOMContentLoaded) or the request fails. Both ends come from Chrome's own events. Loads at the same time count once.
Where the tool was also waiting for its model, the time is the model's: ``alone`` leaves that out, so that a page opened
while the model thinks is not taken off twice. Nothing here may change or stop a run: every error is swallowed.
"""
from __future__ import annotations

import contextlib
import contextvars
import json
import threading
import time

NOW: contextvars.ContextVar["PageTime | None"] = contextvars.ContextVar("page_time", default=None)


def union(spans: list[tuple[float, float]]) -> list[tuple[float, float]]:
    out: list[tuple[float, float]] = []
    for a, b in sorted(spans):
        if out and a <= out[-1][1]:
            out[-1] = (out[-1][0], max(b, out[-1][1]))
        elif b > a:
            out.append((a, b))
    return out


class PageTime:
    def __init__(self) -> None:
        self.pages: list[tuple[float, float]] = []
        self.model: list[tuple[float, float]] = []
        self._open: dict[object, float] = {}
        self._lock = threading.Lock()

    def begin(self, tab: object) -> None:
        with self._lock:
            self._open.setdefault(tab, time.monotonic())

    def end(self, tab: object) -> None:
        with self._lock:
            if tab in self._open:
                self.pages.append((self._open.pop(tab), time.monotonic()))

    def result(self, begun: float, ended: float) -> dict[str, float]:
        with self._lock:
            pages = union([(max(a, begun), min(b, ended)) for a, b in [*self.pages, *((a, ended) for a in self._open.values())]])
            model = union([(max(a, begun), min(b, ended)) for a, b in self.model])
        both = sum(max(0.0, min(b, d) - max(a, c)) for a, b in pages for c, d in model)
        whole = sum(b - a for a, b in pages)
        return {"page_s": round(whole, 2), "page_alone_s": round(whole - both, 2), "model_s": round(sum(b - a for a, b in model), 2),
                "pages": len(self.pages)}


@contextlib.contextmanager
def _asking():
    me, t0 = NOW.get(), time.monotonic()
    try:
        yield
    finally:
        if me is not None:
            me.model.append((t0, time.monotonic()))


def _watch_chrome(ws_url: str, me: PageTime) -> None:
    """Listen beside Browser Use on the Chrome it started, until that closes."""
    from websockets.sync.client import connect
    with contextlib.suppress(Exception), connect(ws_url, max_size=None) as ws:
        n, main = 0, {}

        def send(method: str, session: str = "", **params) -> None:
            nonlocal n
            n += 1
            ws.send(json.dumps({"id": n, "method": method, "params": params, **({"sessionId": session} if session else {})}))
        send("Target.setAutoAttach", autoAttach=True, waitForDebuggerOnStart=False, flatten=True)
        for raw in ws:
            m = json.loads(raw)
            kind, p, s = m.get("method"), m.get("params") or {}, m.get("sessionId")
            if kind == "Target.attachedToTarget" and p["targetInfo"]["type"] == "page":
                main[p["sessionId"]] = p["targetInfo"]["targetId"]
                send("Page.enable", p["sessionId"])
                send("Network.enable", p["sessionId"])
            elif kind == "Network.requestWillBeSent" and p.get("type") == "Document" and p.get("frameId") == main.get(s):
                me.begin(s)
            elif kind == "Page.domContentEventFired" or kind == "Network.loadingFailed" and p.get("type") == "Document" or kind == "Target.detachedFromTarget":
                me.end(p.get("sessionId") if kind == "Target.detachedFromTarget" else s)


def install() -> None:
    """Listen in on both tools. Called by the benchmark's runner alone."""
    import atlas.compass.pageweb as pageweb
    from compass import spend

    make, webs = pageweb._open_tab, {}
    web_init = pageweb.Web.__init__

    def init(self, *a, **k):
        webs[id(self)] = NOW.get()
        web_init(self, *a, **k)

    def open_tab(browser, thread, web, *a, **k):
        tab, own = make(browser, thread, web, *a, **k)
        me = webs.get(id(web))
        if me is not None:
            with contextlib.suppress(Exception):
                mine = lambda r: r.is_navigation_request() and r.frame == tab.main_frame  # noqa: E731

                def asked(r):
                    with contextlib.suppress(Exception):
                        if mine(r):
                            me.begin(tab)

                def failed(r):
                    with contextlib.suppress(Exception):
                        if mine(r):
                            me.end(tab)
                tab.on("request", asked)
                tab.on("requestfailed", failed)
                tab.on("domcontentloaded", lambda _p: me.end(tab))
        return tab, own
    pageweb.Web.__init__, pageweb._open_tab = init, open_tab

    client = spend._http_client

    class Timed:
        def __init__(self, inner):
            self._inner = inner

        def __getattr__(self, name):
            return getattr(self._inner, name)

        def post(self, *a, **k):
            with _asking():
                return self._inner.post(*a, **k)
    spend._http_client = lambda *a, **k: Timed(client(*a, **k))

    handle = spend.BudgetedOpenAITransport.handle_async_request

    async def handle_timed(self, request):
        with _asking():
            return await handle(self, request)
    spend.BudgetedOpenAITransport.handle_async_request = handle_timed

    with contextlib.suppress(Exception):
        from browser_use.browser.local import LocalBrowser
        start = LocalBrowser.start

        def started(self, *a, **k):
            ws, me = start(self, *a, **k), NOW.get()
            if me is not None:
                threading.Thread(target=_watch_chrome, args=(ws, me), daemon=True).start()
            return ws
        LocalBrowser.start = started
