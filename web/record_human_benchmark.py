"""Record Compass playing the eight tests of humanbenchmark.com: real runs on the real site, in Compass's own browser.

No model is called while it plays. The rules for each game were written beforehand, and there are two kinds of run:

- ``tools``: Chimp, Verbal Memory and Number Memory use only what an agent has, ``act_start`` and ``act_step``. The player
  reads the page text that Compass returns and sends back numbered steps.
- ``reflex``: Reaction Time, Aim, Typing, Sequence and Visual Memory are too fast for those tools, or show tiles that they
  do not list. A short rule written for that game watches the page in Compass's tab and uses the mouse and the keyboard.

Clicks and keys are real browser input; the page logs each with its ``isTrusted`` flag. The one exception is the key event
that Compass's own ``fill`` adds after it fills a box (Number Memory). Only GET requests to humanbenchmark.com are let
through, so there are no adverts and no score is ever sent.

Run: python web/record_human_benchmark.py <output folder> <test>   (one test per process; see GAMES)
It writes <folder>/<test>/ with the frames, their times, the input events and the result as the page shows it.
"""
from __future__ import annotations

import json
import re
import shutil
import sys
import tempfile
import time
from pathlib import Path
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "atlas"), str(ROOT / "web")]

import record_demo  # noqa: E402

VIEW, SCALE = {"width": 1280, "height": 720}, 1.5
HOST = "humanbenchmark.com"
record_demo.SIZE = {"width": int(VIEW["width"] * SCALE), "height": int(VIEW["height"] * SCALE)}

INPUT_LOG = """() => { if (window.__inputs) return; const log = window.__inputs = [];
  const at = e => (performance.timeOrigin + e.timeStamp) / 1000;
  for (const k of ['mousemove', 'mousedown', 'keydown']) addEventListener(k, e => log.push([at(e), k, e.clientX ?? null, e.clientY ?? null, e.isTrusted]), true); }"""
FLASHES = """() => { const level = () => +(document.querySelector('[data-test]').innerText.match(/Level:?\\s*(\\d+)/) || [0, 0])[1];
  const seen = window.__lit = []; new MutationObserver(all => { for (const m of all) { const e = m.target;
  if (e.classList?.contains('active') && !(m.oldValue || '').split(' ').includes('active')) seen.push([level(), [...document.querySelectorAll('[data-test] div[style*=border-radius]')].indexOf(e)]); }
  }).observe(document.body, { subtree: true, attributes: true, attributeFilter: ['class'], attributeOldValue: true }); }"""
CENTRES = "() => [...document.querySelectorAll('[data-test] div[style*=border-radius]')].map(e => { const r = e.getBoundingClientRect(); return [r.x + r.width / 2, r.y + r.height / 2]; })"
LEVEL = "() => +(document.querySelector('[data-test]').innerText.match(/Level:?\\s*(\\d+)/) || [0, 0])[1]"


def tap(pg, x: float, y: float) -> None:
    pg.mouse.move(x, y)
    pg.mouse.down()
    pg.mouse.up()


def reaction(pg, seconds: float) -> None:
    says = "t => new RegExp(t).test(document.querySelector('[data-test]').innerText)"
    tap(pg, 640, 260)
    for n in range(5):
        pg.wait_for_function(says, arg="Click!", polling="raf", timeout=15000)
        pg.evaluate("() => new Promise(done => requestAnimationFrame(() => requestAnimationFrame(done)))")  # only once green is painted
        pg.mouse.down()
        pg.mouse.up()
        pg.wait_for_function(says, arg=r"\d+\s*ms", timeout=5000)
        pg.wait_for_timeout(900)
        if n < 4:
            tap(pg, 640, 260)


def aim(pg, seconds: float) -> None:
    where = """() => new Promise(done => requestAnimationFrame(() => requestAnimationFrame(() => { const e = document.querySelector('[data-aim-target]');
      if (!e) return done(null); const r = e.getBoundingClientRect(); done([r.x + r.width / 2, r.y + r.height / 2]); })))"""  # only once it is painted
    while at := pg.evaluate(where):
        tap(pg, *at)


def typing(pg, seconds: float) -> None:
    box = pg.locator(".letters")
    text = box.evaluate("e => [...e.querySelectorAll('span')].map(s => s.textContent).join('')")
    box.click()
    pg.wait_for_timeout(400)
    pg.keyboard.type(text)


def sequence(pg, seconds: float) -> None:
    pg.evaluate(FLASHES)
    pg.get_by_role("button", name="Start").click()
    end = time.monotonic() + seconds
    level = 1
    while time.monotonic() < end:
        pg.wait_for_function("n => window.__lit.filter(x => x[0] === n).length >= n && !document.querySelector('[data-test] .active')", arg=level, polling="raf", timeout=60000)
        order, spots = pg.evaluate("n => window.__lit.filter(x => x[0] === n).map(x => x[1])", level), pg.evaluate(CENTRES)
        for i in order[:level]:
            tap(pg, *spots[i])
            pg.wait_for_timeout(45)
        pg.wait_for_function(f"n => ({LEVEL})() > n", arg=level, timeout=5000)
        level += 1


def memory(pg, seconds: float) -> None:
    pg.evaluate(FLASHES)
    pg.get_by_role("button", name="Start").click()
    end = time.monotonic() + seconds
    level = 1
    while time.monotonic() < end:
        pg.wait_for_function("n => window.__lit.some(x => x[0] === n) && !document.querySelector('[data-test] .active')", arg=level, polling="raf", timeout=8000)
        pg.wait_for_timeout(350)  # the tiles turn back before they can be clicked
        lit, spots = sorted(set(pg.evaluate("n => window.__lit.filter(x => x[0] === n).map(x => x[1])", level))), pg.evaluate(CENTRES)
        for i in lit:
            tap(pg, *spots[i])
            pg.wait_for_timeout(25)
        pg.wait_for_function(f"n => ({LEVEL})() > n", arg=level, polling="raf", timeout=5000)
        level += 1


class Player:
    """An agent's side of ``act_step``: it knows nothing but the text that Compass gives back."""

    def __init__(self, agent, sid: str, page: str):
        self.agent, self.sid, self.page = agent, sid, page

    def el(self, name: str, role: str = "button") -> int | None:
        return next((i for i, r, n in self.els() if r == role and n == name), None)

    def els(self) -> list[tuple[int, str, str]]:
        return [(int(i), r, n) for i, r, n in re.findall(r'^\[(\d+)\] (\S+) "([^"]*)"', self.page, re.M)]

    def step(self, *steps: tuple) -> None:
        got = self.agent.step(self.sid, [{"verb": v, "el": e, "value": x} for v, e, x in steps])
        if not got.get("ok"):
            raise SystemExit(f"act_step: {got.get('error')} {got.get('did')}")
        self.page = self.agent.step(self.sid, [])["page"]


def chimp(p: Player, seconds: float) -> None:
    end = time.monotonic() + seconds
    p.step(("click", p.el("Start Test"), ""))
    while time.monotonic() < end:
        cells = sorted((int(n), i) for i, r, n in p.els() if r == "button" and n.isdigit())
        for k in range(0, len(cells), 20):  # act_step takes 20 steps at most
            p.step(*[("click", i, "") for _, i in cells[k:k + 20]])
        p.step(("click", p.el("Continue"), ""))


def verbal(p: Player, seconds: float) -> None:
    end, known = time.monotonic() + seconds, set()
    p.step(("click", p.el("Start"), ""))
    while time.monotonic() < end:
        word = re.search(r"Score \| \d+\s+(\S+)\s+SEENNEW", p.page)[1]
        p.step(("click", p.el("SEEN" if word in known else "NEW"), ""))
        known.add(word)


def number(p: Player, seconds: float) -> None:
    end = time.monotonic() + seconds
    p.step(("click", p.el("Start"), ""))
    while time.monotonic() < end:
        shown = next(n for _, r, n in p.els() if r == "button" and n.isdigit())
        while p.el("Submit") is None:
            p.step(("wait", -1, "1"))
        box = next(i for i, r, _ in p.els() if r == "textbox")
        p.step(("fill", box, shown), ("click", p.el("Submit"), ""))
        p.step(("wait", -1, "0.4"))
        if time.monotonic() < end:
            p.step(("click", p.el("NEXT") if p.el("NEXT") is not None else p.el("Next"), ""))


GAMES = {  # name: (address, how it is played, the player, seconds to play when the game has no end of its own)
    "reaction": ("reactiontime", "reflex", reaction, 0), "aim": ("aim", "reflex", aim, 0), "typing": ("typing", "reflex", typing, 0),
    "sequence": ("sequence", "reflex", sequence, 45), "memory": ("memory", "reflex", memory, 45),
    "chimp": ("chimp", "tools", chimp, 50), "verbal": ("verbal-memory", "tools", verbal, 45), "number": ("number-memory", "tools", number, 50),
}


def record(out: Path, name: str, seconds: float | None) -> None:
    from playwright.sync_api import Browser, BrowserType

    from atlas.compass import pageweb
    from compass.act_agent import AgentActions
    from compass.engine import Compass

    address, how, play, usual = GAMES[name]
    port, launch, context, guard_for, held = record_demo.free_port(), BrowserType.launch, Browser.new_context, pageweb._guard_for, []
    BrowserType.launch = lambda self, **kw: launch(self, **{**kw, "args": [*kw.get("args", []), f"--remote-debugging-port={port}"]})
    Browser.new_context = lambda self, **kw: context(self, **{**kw, "viewport": VIEW, "device_scale_factor": SCALE})

    def only_the_game(*a, **kw):
        guard = guard_for(*a, **kw)

        def handle(route):
            q = route.request
            ours = urlsplit(q.url).hostname == HOST
            if ours and q.method == "GET":
                return route.continue_() if q.resource_type in ("image", "font") else guard(route)
            if ours:
                held.append(f"{q.method} {urlsplit(q.url).path}")
            return route.abort()
        return handle

    pageweb._guard_for = only_the_game
    folder = out / name
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
        agent = AgentActions(Compass(db_path=Path(td) / "c.sqlite"))
        camera = record_demo.Camera(port)
        camera.start()
        got = agent.start(f"Play the {address} test", f"https://{HOST}/tests/{address}")
        sid = got["session_id"]
        tab = agent._sessions[sid].tab
        tab.on(lambda pg: (pg.evaluate(INPUT_LOG), pg.wait_for_timeout(900)))
        start = time.time()
        if how == "tools":
            play(Player(agent, sid, got["page"]), seconds or usual)
        else:
            tab.on(lambda pg: play(pg, seconds or usual), 300)
        tab.on(lambda pg: pg.wait_for_timeout(1500))
        end = time.time()
        shown = tab.on(lambda pg: pg.evaluate("() => document.querySelector('[data-test]').innerText"))
        inputs = tab.on(lambda pg: pg.evaluate("() => window.__inputs"))
        camera.done(0.3)
        agent.close(sid)
    if folder.exists():
        shutil.rmtree(folder)
    folder.mkdir(parents=True)
    frames = sorted(camera.frames)
    first = max([i for i, f in enumerate(frames) if f[0] <= start], default=0)
    times = []
    for t, data in frames[first:]:
        (folder / f"{len(times):05d}.jpg").write_bytes(data)
        times.append(round(max(0.0, t - start), 4))
    acts = [e for e in inputs if e[1] != "mousemove"]
    facts = {"test": name, "how": how, "s": round(end - start, 3), "shown": re.sub(r"\s+", " ", shown).strip(), "times": times,
             "inputs": [[round(t - start, 4), k, x, y] for t, k, x, y, _ in inputs], "clicks_and_keys": len(acts),
             "untrusted": sorted({k for _, k, _, _, real in inputs if not real}), "held_back": held, "model_calls": 0, "recorded": time.strftime("%Y-%m-%d")}
    (folder / "run.json").write_text(json.dumps(facts) + "\n", encoding="utf-8", newline="\n")
    print(name, {k: v for k, v in facts.items() if k not in ("times", "inputs", "test")}, "frames", len(times), flush=True)


if __name__ == "__main__":
    record(Path(sys.argv[1]), sys.argv[2], float(sys.argv[3]) if len(sys.argv) > 3 else None)
