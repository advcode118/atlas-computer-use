"""Record every page an arm really opened, however it opened it.

The runners up to v10 only saw a page when the agent called the navigate tool, or when it was the last page a script left
open. A script that opened six pages was credited with one. This log watches the browser and the plain HTTP calls of the
agent's own code from the outside, so it changes nothing the agent sees:

- Playwright MCP: `--init-page` runs inside the MCP server and listens to its browser context. Node's http(s).request is
  wrapped for `page.request.get`.
- Browser Use: a second DevTools client listens to its Chromium. http.client (urllib, requests) and httpx in its Python
  worker are wrapped.

A page counts as opened when its main document, or a request made by the agent's own code, came back with a status under
400. A "not found" or "forbidden" page is recorded but never counts, for any arm.
"""
from __future__ import annotations

import asyncio
import contextlib
import html
import json
import os
import re
import tempfile
import threading
import time
from pathlib import Path
from typing import Any

TEXT_CAP = 300_000
_SCRIPT = re.compile(r"<(script|style|noscript)\b.*?</\1\s*>", re.S | re.I)
_TAG = re.compile(r"<[^>]+>")

INIT_PAGE = r"""
import fs from 'fs';
import http from 'http';
import https from 'https';
const out = process.env.ATLAS_PAGELOG || '';
const cap = 300000;
const put = (row) => { try { if (out) fs.appendFileSync(out, JSON.stringify({ t: Date.now(), ...row }) + '\n'); } catch {} };
const seen = (globalThis.__atlasSeen ??= new WeakSet());
if (!globalThis.__atlasHttp) {
  globalThis.__atlasHttp = true;
  for (const [scheme, mod] of [['http', http], ['https', https]]) {
    const real = mod.request;
    mod.request = function (...args) {
      const req = real.apply(this, args);
      try {
        req.once('response', (res) => {
          const host = req.getHeader('host') || req.host;
          put({ how: 'script_request', method: req.method, url: `${scheme}://${host}${req.path}`, status: res.statusCode });
        });
      } catch {}
      return req;
    };
  }
}
const watch = (page) => {
  if (seen.has(page)) return;
  seen.add(page);
  const text = async () => { try { const t = await page.evaluate(() => document.body ? document.body.innerText : ''); put({ how: 'text', url: page.url(), text: t.slice(0, cap) }); } catch {} };
  page.on('load', () => { for (const ms of [0, 800, 2500]) setTimeout(text, ms); });
};
export default async ({ page }) => {
  const context = page.context();
  watch(page);
  if (seen.has(context)) return;
  seen.add(context);
  context.on('page', watch);
  const real = context.request.fetch.bind(context.request);
  for (const verb of ['get', 'head', 'fetch']) {
    const call = verb === 'fetch' ? real : context.request[verb].bind(context.request);
    context.request[verb] = async (...args) => {
      const r = await call(...args);
      try { if (r.ok()) put({ how: 'body', url: r.url(), text: (await r.text()).slice(0, cap) }); } catch {}
      return r;
    };
  }
  context.on('response', async (response) => {
    try {
      const request = response.request();
      const type = request.resourceType();
      const main = type === 'document' && request.isNavigationRequest() && !request.frame().parentFrame();
      if (!main && type !== 'fetch' && type !== 'xhr') return;
      const row = { how: main ? 'navigation' : 'in_page_request', method: request.method(), url: response.url(), status: response.status(), from: request.redirectedFrom()?.url() || '' };
      put(row);
      if (response.status() < 300) { const body = await response.text(); put({ how: 'body', url: row.url, text: body.slice(0, cap) }); }
    } catch {}
  });
};
"""

SITECUSTOMIZE = r'''
import os
_out = os.environ.get("BU_ATLAS_PAGELOG")
if _out:
    import http.client, importlib.abc, importlib.util, json, sys, time
    def _put(method, url, status):
        try:
            with open(_out, "a", encoding="utf-8") as f:
                f.write(json.dumps({"t": time.time() * 1000, "how": "script_request", "method": method, "url": url, "status": status}) + chr(10))
        except Exception:
            pass
    _real = http.client.HTTPConnection.getresponse
    _req = http.client.HTTPConnection.putrequest
    def putrequest(self, method, url, *a, **k):
        self._atlas = (method, url)
        return _req(self, method, url, *a, **k)
    def getresponse(self, *a, **k):
        r = _real(self, *a, **k)
        try:
            method, path = getattr(self, "_atlas", ("GET", "/"))
            if self.host not in ("127.0.0.1", "localhost"):
                scheme = "https" if isinstance(self, http.client.HTTPSConnection) else "http"
                url = path if path.startswith("http") else f"{scheme}://{self.host}{path}"
                with open(_out, "a", encoding="utf-8") as f:
                    f.write(json.dumps({"t": time.time() * 1000, "how": "script_request", "method": method, "url": url, "status": r.status}) + "\n")
        except Exception:
            pass
        return r
    http.client.HTTPConnection.putrequest = putrequest
    http.client.HTTPConnection.getresponse = getresponse

    class _Httpx(importlib.abc.MetaPathFinder):  # httpx has its own HTTP stack: wrap it when, and only if, it is imported
        def find_spec(self, name, path=None, target=None):
            if name != "httpx":
                return None
            sys.meta_path.remove(self)
            spec = importlib.util.find_spec(name)
            if spec and spec.loader:
                run = spec.loader.exec_module
                def exec_module(module):
                    run(module)
                    one, many = module.Client._send_single_request, module.AsyncClient._send_single_request
                    def send(self, request):
                        r = one(self, request)
                        _put(request.method, str(request.url), r.status_code)
                        return r
                    async def asend(self, request):
                        r = await many(self, request)
                        _put(request.method, str(request.url), r.status_code)
                        return r
                    module.Client._send_single_request = send
                    module.AsyncClient._send_single_request = asend
                spec.loader.exec_module = exec_module
            return spec
    sys.meta_path.insert(0, _Httpx())
'''


def visible(body: str) -> str:
    """Text of an HTML page without its scripts and styles; other bodies as they are."""
    if "<" not in body[:2000]:
        return body
    return re.sub(r"\s+", " ", html.unescape(_TAG.sub(" ", _SCRIPT.sub(" ", body))))


class PageLog:
    """One log file per task. `rows()` can be read at any time."""

    def __init__(self) -> None:
        self.dir = Path(tempfile.mkdtemp(prefix="atlas-pagelog-"))
        self.file = self.dir / "pages.jsonl"
        self._lock = threading.Lock()

    def put(self, **row: Any) -> None:
        with self._lock, self.file.open("a", encoding="utf-8") as f:
            f.write(json.dumps({"t": time.time() * 1000, **row}, ensure_ascii=False) + "\n")

    def rows(self) -> list[dict[str, Any]]:
        out = []
        for line in self.file.read_bytes().split(b"\n") if self.file.exists() else []:
            with contextlib.suppress(ValueError):
                if line.strip():
                    out.append(json.loads(line))
        return out

    # ---- Playwright MCP ------------------------------------------------------------------------------------------
    def mcp_args(self, args: list[str]) -> list[str]:
        page = self.dir / "pagelog.ts"
        page.write_text(INIT_PAGE, encoding="utf-8")
        os.environ["ATLAS_PAGELOG"] = str(self.file)
        return [*args, "--init-page", str(page)]

    # ---- Browser Use ---------------------------------------------------------------------------------------------
    def worker_env(self) -> dict[str, str]:
        (self.dir / "sitecustomize.py").write_text(SITECUSTOMIZE, encoding="utf-8")
        return {"PYTHONPATH": os.pathsep.join(x for x in (str(self.dir), os.environ.get("PYTHONPATH", "")) if x),
                "BU_ATLAS_PAGELOG": str(self.file)}

    async def watch_cdp(self, ws_url: str) -> None:
        """Listen to a Chromium until cancelled. Own connection, own sessions: the agent's are untouched."""
        import websockets

        async with websockets.connect(ws_url, max_size=None, ping_interval=None, compression=None) as ws:
            number, asked, main, texts = 0, {}, {}, set()

            async def send(method: str, session: str | None = None, note: Any = None, **params: Any) -> None:
                nonlocal number
                number += 1
                if note:
                    asked[number] = note
                await ws.send(json.dumps({"id": number, "method": method, "params": params, **({"sessionId": session} if session else {})}))

            async def read_text(session: str) -> None:
                for wait in (0, 0.8, 1.7):
                    await asyncio.sleep(wait)
                    await send("Runtime.evaluate", session, ("text", session), returnByValue=True,
                               expression="[location.href, document.body ? document.body.innerText.slice(0,300000) : '']")

            await send("Target.setAutoAttach", autoAttach=True, waitForDebuggerOnStart=False, flatten=True)
            async for raw in ws:
                m = json.loads(raw)
                s, p = m.get("sessionId"), m.get("params") or {}
                method = m.get("method")
                if method == "Target.attachedToTarget":
                    info = p["targetInfo"]
                    if info["type"] == "page":
                        main[p["sessionId"]] = info["targetId"]
                        for domain in ("Network.enable", "Page.enable"):
                            await send(domain, p["sessionId"])
                        job = asyncio.create_task(read_text(p["sessionId"]))
                        texts.add(job)
                        job.add_done_callback(texts.discard)
                elif method == "Network.requestWillBeSent" and p.get("redirectResponse") and p.get("type") == "Document" and p.get("frameId") == main.get(s):
                    self.put(how="navigation", method="GET", url=p["redirectResponse"]["url"], status=p["redirectResponse"]["status"])
                elif method == "Network.responseReceived" and p.get("type") in ("Document", "Fetch", "XHR"):
                    top = p["type"] == "Document" and p.get("frameId") == main.get(s)
                    if top or p["type"] != "Document":
                        self.put(how="navigation" if top else "in_page_request", url=p["response"]["url"], status=p["response"]["status"])
                elif method == "Page.loadEventFired":
                    job = asyncio.create_task(read_text(s))
                    texts.add(job)
                    job.add_done_callback(texts.discard)
                elif m.get("id") in asked:
                    asked.pop(m["id"])
                    value = ((m.get("result") or {}).get("result") or {}).get("value")
                    if isinstance(value, list) and str(value[0]).startswith("http"):
                        self.put(how="text", url=value[0], text=value[1])


def opened(rows: list[dict[str, Any]], agent_code: str = "") -> dict[str, Any]:
    """What the log proves: pages opened, pages that came back as errors, and the text of the opened ones.

    A request made inside a page counts only when the agent's own code fetches and names its path: pages make requests of
    their own.
    """
    good: list[str] = []
    bad: dict[str, int] = {}
    moved: dict[str, str] = {}
    for r in rows:
        url, how, status = str(r.get("url") or ""), r.get("how"), int(r.get("status") or 0)
        if not url.startswith(("http://", "https://")) or how in ("text", "body"):
            continue
        if str(r.get("method") or "GET").upper() not in ("GET", "HEAD"):
            continue
        if how == "in_page_request":
            words = [w for w in re.sub(r"^https?://[^/]+", "", url).split("?")[0].split("/") if len(w) > 2 and not w.isdigit()]
            if not words or not all(w in agent_code for w in words) or not re.search(r"fetch\(|XMLHttpRequest|axios", agent_code):
                continue
        if r.get("from"):
            moved[url] = str(r["from"])
        if 200 <= status < 300 or status == 304:
            if url in moved:
                good.append(moved[url])
            good.append(url)
        elif status >= 400:
            bad[url] = status
    good = list(dict.fromkeys(good))
    ok = {_key(u) for u in good}
    texts = [visible(str(r["text"])) if r["how"] == "body" else str(r["text"])
             for r in rows if r.get("how") in ("text", "body") and r.get("text") and _key(str(r.get("url"))) in ok]
    return {"opened": good, "errors": {u: s for u, s in bad.items() if _key(u) not in ok}, "texts": texts}


def fill_texts(log: dict[str, Any], rows: list[dict[str, Any]], limit: int = 40) -> None:
    """Read the text of proven pages that a plain request opened: the log has their status, not always their body.

    Runs after the arm's clock has stopped and only feeds the evidence-word check."""
    from concurrent.futures import ThreadPoolExecutor
    from urllib.request import urlopen

    have = {_key(str(r.get("url"))) for r in rows if r.get("how") in ("text", "body") and r.get("text")}

    def read(url: str) -> str:
        try:
            with urlopen(url, timeout=10) as r:  # noqa: S310 - http(s) only, checked by opened()
                return visible(r.read(TEXT_CAP * 4).decode("utf-8", "replace"))[:TEXT_CAP]
        except (OSError, ValueError):
            return ""

    missing = [u for u in log["opened"] if _key(u) not in have][:limit]
    with ThreadPoolExecutor(8) as pool:
        log["texts"] += [t for t in pool.map(read, missing) if t]


def merge(visited: list[str], log: dict[str, Any]) -> list[str]:
    """Pages the old runner saw plus the ones the log proves, minus every page that only ever came back as an error."""
    failed = {_key(u) for u in log["errors"]}
    return [u for u in dict.fromkeys([*visited, *log["opened"]]) if _key(u) not in failed]


def _key(url: str) -> str:
    return re.sub(r"^https?://", "", url).split("#")[0].rstrip("/")
