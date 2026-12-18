"""Record the website's demo: real runs of one task in a real browser, with what happened when.

Three runs, each recorded once: Compass meets the task for the first time, Compass does it again for another product,
and Browser Use does that second task. Nothing is sped up, cut or redrawn. Compass normally skips pictures; here it
loads them, so the shop looks as it does to a person, which can only make it slower. Frames come from the browser's own
screencast with its timestamps; "model" spans are the actual model calls and everything else is the browser working.

Run: python web/record_demo.py <output folder>   (needs OPENAI_API_KEY or the usual key file, Chromium and ffmpeg)
It writes <name>.mp4, <name>.jpg (the last frame) and demo.json, which web/build.py reads from web/demo/.
"""
from __future__ import annotations

import asyncio
import base64
import json
import logging
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "atlas")]
SIZE = {"width": 1440, "height": 900}  # the window Browser Use 1.0 opens by itself
START = "https://bstackdemo.com/"
TASK = "On https://bstackdemo.com/ show only {} phones, add the {} to the bag and tell me the bag's subtotal"
FIRST, SECOND = TASK.format("Samsung", "Galaxy S20+"), TASK.format("Google", "Pixel 4")
EXPECT = {FIRST: "1199", SECOND: "899"}


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class Camera(threading.Thread):
    """Collects (time, jpeg) for every page of the browser listening on ``port``, over the plain DevTools protocol."""

    def __init__(self, port: int):
        super().__init__(daemon=True)
        self.port, self.frames, self.stop = port, [], threading.Event()

    def run(self) -> None:
        asyncio.run(self._film())

    def done(self, wait: float) -> None:
        if self.is_alive() and not self.stop.is_set():
            time.sleep(wait)  # let the last frame arrive
        self.stop.set()
        self.join(5)

    async def _film(self) -> None:
        import websockets

        while not self.stop.is_set():
            try:
                with urllib.request.urlopen(f"http://127.0.0.1:{self.port}/json/version", timeout=1) as r:
                    url = json.load(r)["webSocketDebuggerUrl"]
                break
            except OSError:
                await asyncio.sleep(0.05)
        else:
            return
        async with websockets.connect(url, max_size=None) as ws:
            n = 0

            async def send(method: str, params: dict | None = None, session: str = "") -> None:
                nonlocal n
                n += 1
                msg = {"id": n, "method": method, "params": params or {}}
                await ws.send(json.dumps({**msg, "sessionId": session} if session else msg))

            await send("Target.setAutoAttach", {"autoAttach": True, "waitForDebuggerOnStart": False, "flatten": True})
            await send("Target.setDiscoverTargets", {"discover": True})
            seen = set()
            while not self.stop.is_set():
                try:
                    m = json.loads(await asyncio.wait_for(ws.recv(), 0.2))
                except asyncio.TimeoutError:
                    continue
                except websockets.ConnectionClosed:
                    return
                kind, p = m.get("method"), m.get("params") or {}
                if kind == "Target.targetCreated" and p["targetInfo"]["type"] == "page" and p["targetInfo"]["targetId"] not in seen:
                    seen.add(p["targetInfo"]["targetId"])
                    await send("Target.attachToTarget", {"targetId": p["targetInfo"]["targetId"], "flatten": True})
                elif kind == "Target.attachedToTarget" and p["targetInfo"]["type"] == "page":
                    await send("Page.startScreencast", {"format": "jpeg", "quality": 92, "maxWidth": SIZE["width"],
                                                        "maxHeight": SIZE["height"], "everyNthFrame": 1}, p["sessionId"])
                elif kind == "Page.screencastFrame":
                    self.frames.append((p["metadata"]["timestamp"], base64.b64decode(p["data"])))
                    await send("Page.screencastFrameAck", {"sessionId": p["sessionId"]}, m["sessionId"])


def size_of(jpeg: bytes) -> tuple[int, int]:
    """Width and height from the picture's frame header, rounded down to even numbers, as H.264 needs."""
    i = 2
    while jpeg[i + 1] not in (0xC0, 0xC1, 0xC2):
        i += 2 + int.from_bytes(jpeg[i + 2:i + 4], "big")
    h, w = (int.from_bytes(jpeg[i + k:i + k + 2], "big") for k in (5, 7))
    return w // 2 * 2, h // 2 * 2


def film(frames: list[tuple[float, bytes]], start: float, end: float, out: Path) -> None:
    """The frames at their own times, start to end, as a constant 30 frames a second."""
    frames = sorted(f for f in frames if f[0] <= end)
    if not frames:
        raise SystemExit("no frames were recorded")
    before = [f for f in frames if f[0] <= start][-1:]
    shown = [(start, f[1]) for f in before] + [f for f in frames if f[0] > start]
    w, h = size_of(shown[-1][1])  # every frame must have one size: ffmpeg loses time where the size changes
    with tempfile.TemporaryDirectory() as td:
        lines = []
        if shown[0][0] > start + 0.02:  # nothing painted yet: a blank page, as the browser shows
            subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i",
                            f"color=white:s={w}x{h}", "-frames:v", "1", f"{td}/blank.jpg"], check=True)
            lines += ["file 'blank.jpg'", f"duration {shown[0][0] - start:.4f}"]
        for i, (t, data) in enumerate(shown):
            (Path(td) / f"{i:05d}.jpg").write_bytes(data)
            until = shown[i + 1][0] if i + 1 < len(shown) else end
            lines += [f"file '{i:05d}.jpg'", f"duration {max(0.001, until - t):.4f}"]
        lines.append(f"file '{len(shown) - 1:05d}.jpg'")
        (Path(td) / "list.txt").write_text("\n".join(lines), encoding="utf-8")
        subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "concat", "-safe", "0", "-i", f"{td}/list.txt",
                        "-vf", f"scale={w}:{h},fps=30,format=yuv420p", "-t", f"{end - start:.3f}",
                        "-c:v", "libx264", "-crf", "24", "-preset", "slow", "-g", "15", "-movflags", "+faststart", "-an",
                        str(out)], check=True)
        shutil.copyfile(Path(td) / f"{len(shown) - 1:05d}.jpg", out.with_suffix(".jpg"))


def save(name: str, out: Path, camera: Camera, start: float, end: float, **facts) -> dict:
    camera.done(0.4)
    film(camera.frames, start, end, out / f"{name}.mp4")
    rel = lambda spans: [[round(a - start, 3), round(b - start, 3), *rest] for a, b, *rest in spans]  # noqa: E731
    facts["model"], facts["steps"] = rel(facts["model"]), rel(facts["steps"])
    run = {"name": name, "s": round(end - start, 3), **facts}
    print(json.dumps(run, indent=1), flush=True)
    return run


def compass_runs(out: Path) -> list[dict]:
    from playwright.sync_api import Browser, BrowserType

    from atlas.compass import pageweb
    from compass.actions import Tab
    from compass.engine import Compass
    from compass.spend import SpendLedger

    port = free_port()
    launch, context, act, call = BrowserType.launch, Browser.new_context, Tab.act, Compass._call_llm
    BrowserType.launch = lambda self, **kw: launch(self, **{**kw, "args": [*kw.get("args", []), f"--remote-debugging-port={port}"]})
    Browser.new_context = lambda self, **kw: context(self, **{**kw, "viewport": SIZE})
    guard_for = pageweb._guard_for

    def with_pictures(*a, **kw):
        guard = guard_for(*a, **kw)
        return lambda route: route.continue_() if route.request.resource_type in ("image", "font") else guard(route)

    pageweb._guard_for = with_pictures
    model, steps = [], []

    def timed_call(self, *a, **kw):
        t = time.time()
        try:
            return call(self, *a, **kw)
        finally:
            model.append((t, time.time()))

    def timed_act(self, verb, sel, value="", sel2=""):
        t = time.time()
        name = self.on(lambda tab: tab.locator(sel).first.evaluate(
            "e => (e.getAttribute('aria-label') || e.placeholder || e.innerText || e.value || e.id || '').trim().slice(0, 60)")) if sel else ""
        secret = bool(sel) and self.on(lambda tab: tab.locator(sel).first.get_attribute("type")) == "password"
        try:
            return act(self, verb, sel, value, sel2)
        finally:
            steps.append((t, time.time(), verb, name, "(secret)" if secret else str(value or "")))

    Compass._call_llm, Tab.act = timed_call, timed_act
    runs = []
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
        eng = Compass(db_path=Path(td) / "c.sqlite", ledger=SpendLedger(Path.home() / ".cu-optimisation" / "openai-spend-compass-v1.json", cap_usd=100.0))
        for name, task in (("first", FIRST), ("again", SECOND)):
            model.clear(), steps.clear()
            camera = Camera(port)
            camera.start()
            start = time.time()
            r = eng.act(task, START, fallback=False)
            end = start + r.elapsed_s
            if EXPECT[task] not in str(r.answer):
                raise SystemExit(f"{name}: {r.status} {r.answer!r} {r.reason}")
            trace = r.metadata["trace"]
            runs.append(save(name, out, camera, start, end, who="Compass", task=task, answer=str(r.answer), source=r.source,
                             calls=r.model_calls, usd=r.usd, model=list(model), steps=list(steps),
                             checks=[[s["verb"], s["check"]] for s in trace["steps"]]))
        eng.close()
    BrowserType.launch, Browser.new_context, Tab.act, Compass._call_llm = launch, context, act, call
    pageweb._guard_for = guard_for
    return runs


def browser_use_run(out: Path) -> dict:
    from browser_use import Agent, Browser, ChatOpenAI  # noqa: F401 - loaded here, so loading them is not on the clock
    from playwright.sync_api import sync_playwright

    import compass.browser_use as bu
    from compass.spend import SpendLedger

    port = free_port()
    model, send = [], bu.BudgetedOpenAITransport.handle_async_request

    async def timed_send(self, request):  # it reads the whole reply before it returns
        t = time.time()
        try:
            return await send(self, request)
        finally:
            model.append((t, time.time()))

    bu.BudgetedOpenAITransport.handle_async_request = timed_send
    with sync_playwright() as pw:
        chromium = pw.chromium.executable_path
    profile = tempfile.mkdtemp()
    # started before the clock, so Browser Use is not charged for opening its browser
    shell = subprocess.Popen([chromium, "--headless=new", f"--remote-debugging-port={port}", f"--user-data-dir={profile}",
                              f"--window-size={SIZE['width']},{SIZE['height']}", "--no-first-run", "about:blank"],
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    for _ in range(100):
        try:
            urllib.request.urlopen(f"http://127.0.0.1:{port}/json/version", timeout=1).close()
            break
        except OSError:
            time.sleep(0.1)
    browser = Browser(cdp_url=f"http://127.0.0.1:{port}", keep_alive=True)
    log = []  # its own step log: what it ran, and when
    ears = logging.Handler()
    ears.emit = lambda rec: log.append((rec.created, rec.getMessage()))
    logging.getLogger("browser_use.agent.loop").addHandler(ears)
    logging.getLogger("browser_use.agent.loop").setLevel(logging.INFO)
    camera = Camera(port)
    camera.start()
    clock, scope = [], bu.SpendScope  # made right after it starts its own clock, so the film starts with that clock

    def timed_scope(*a, **kw):
        clock.append(time.time())
        return scope(*a, **kw)

    bu.SpendScope = timed_scope
    r = bu.run_browser_use_sync(SECOND, START, model="gpt-6.1-sol", effort="medium", headless=True, browser=browser,
                                timeout_s=180, ledger=SpendLedger(Path.home() / ".cu-optimisation" / "openai-spend-compass-v1.json", cap_usd=100.0))
    start = clock[0]
    end = start + r.elapsed_s
    bu.BudgetedOpenAITransport.handle_async_request, bu.SpendScope = send, scope
    camera.done(0.4)
    shell.kill()
    if EXPECT[SECOND] not in str(r.answer):
        raise SystemExit(f"browser use: {r.answer!r} {r.error}")
    steps = [(t, t, *re.match(r"step \d+: (\w*)(.*)", line, re.S).groups(), "") for t, line in log if re.match(r"step \d+: ", line)]
    return save("browser_use", out, camera, start, end, who="Browser Use", task=SECOND, answer=r.answer, source="browser_use",
                calls=r.model_calls, usd=r.usd, model=list(model), steps=steps, checks=[])


if __name__ == "__main__":
    folder = Path(sys.argv[1])
    folder.mkdir(parents=True, exist_ok=True)
    only = sys.argv[2:] or ["compass", "browser_use"]
    found = json.loads((folder / "demo.json").read_text(encoding="utf-8"))["runs"] if (folder / "demo.json").exists() else []
    fresh = (compass_runs(folder) if "compass" in only else []) + ([browser_use_run(folder)] if "browser_use" in only else [])
    names = {r["name"] for r in fresh}
    runs = [r for r in found if r["name"] not in names] + fresh
    runs.sort(key=lambda r: ["first", "again", "browser_use"].index(r["name"]))
    (folder / "demo.json").write_text(json.dumps({"recorded": time.strftime("%Y-%m-%d"), "size": SIZE, "runs": runs}, indent=1) + "\n",
                                      encoding="utf-8", newline="\n")
