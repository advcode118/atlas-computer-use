"""Make the film of web/record_human_benchmark.py's runs: human_benchmark_film.html drawn frame by frame, with sound.

Every score on screen is read from the run itself, and a run that made a mistake is refused. A part that is not at real
speed says so. Each blip in the soundtrack is a real click or key of the run, at the moment it is seen.

Run: python web/render_human_benchmark.py <folder with the runs> <out.mp4> [--stills <seconds> ...]
"""
from __future__ import annotations

import json
import re
import subprocess
import sys
import tempfile
import wave
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

import numpy as np

HERE, FPS, RATE, WORKERS = Path(__file__).resolve().parent, 30, 44100, 12
TOOLS, RULE = "Played with the tools Compass gives any agent", "Played by a rule written for this game, in Compass's browser"
FINE = ("Recorded {} on humanbenchmark.com, adverts blocked, no scores sent. Chimp, Verbal and Number Memory use the tools Compass gives any agent. "
        "The other five use a short rule written beforehand for each game. Levels are where we stopped the recording; nothing had gone wrong.")


def score_of(r: dict) -> str:
    """What the page itself says at the end; stops if the run was not clean."""
    shown, name = r["shown"], r["test"]
    find = {"reaction": r"(\d+)ms", "aim": r"(\d+)ms", "typing": r"([\d,]+)wpm", "sequence": r"Level: ?(\d+)", "memory": r"Level ?(\d+)",
            "verbal": r"Lives \| 3 ?Score \| (\d+)", "number": r"Level (\d+)"}
    if name == "chimp":  # the board of n numbers is up, so n - 1 was cleared; a strike would have cost extra clicks
        n = len(re.findall(r"\b\d+\b", shown)) - 1
        assert r["clicks_and_keys"] == 1 + sum(range(4, n + 1)) + (n - 3), f"chimp: not a clean run: {shown} {r['clicks_and_keys']}"
        return str(n)
    if name == "number":
        said = re.search(r"Number (\d+) Your answer (\d+) Level (\d+)", shown)
        assert said and said[1] == said[2] and len(said[1]) == int(said[3]), f"number: {shown}"
    if name == "memory":  # level n lights n + 2 tiles, and each is clicked once
        n = int(re.search(find[name], shown)[1])
        assert r["clicks_and_keys"] == 1 + sum(k + 2 for k in range(1, n)), f"memory: not a clean run: {shown} {r['clicks_and_keys']}"
    if name == "sequence":
        n = int(re.search(find[name], shown)[1])
        assert r["clicks_and_keys"] == 1 + sum(range(1, n)), f"sequence: not a clean run: {shown} {r['clicks_and_keys']}"
    return re.search(find[name], shown)[1]


def plan(folder: Path) -> dict:
    runs = {p.parent.name: json.loads(p.read_text(encoding="utf-8")) for p in folder.glob("*/run.json")}
    got = {k: score_of(r) for k, r in runs.items()}
    tests = [
        ("reaction", "Reaction Time", "Click the moment the red screen turns green.", got["reaction"] + " ms", "average of five", "Median person: 273 ms", RULE),
        ("aim", "Aim Trainer", "Hit 30 targets, one after another.", got["aim"] + " ms", "per target", "", RULE),
        ("typing", "Typing", "Type the passage without a mistake.", f"{int(got['typing'].replace(',', '')):,}", "words per minute", "", RULE),
        ("sequence", "Sequence Memory", "Repeat a pattern that grows by one each time.", got["sequence"], "level reached", "", RULE),
        ("memory", "Visual Memory", "Remember which tiles flashed.", got["memory"], "level reached", "", RULE),
        ("chimp", "Chimp Test", "Click the numbers in order. After the first click they are hidden.", got["chimp"], "numbers in order", "", TOOLS),
        ("verbal", "Verbal Memory", "Has this word come up before, or is it new?", got["verbal"], "words, none wrong", "", TOOLS),
        ("number", "Number Memory", "Remember a number that gets longer.", got["number"], "digits", "Average person: 7 digits", TOOLS),
    ]
    real, clicks = "Real time", {k: [e[0] for e in r["inputs"] if e[1] == "mousedown"] for k, r in runs.items()}
    part = lambda a, b, v, label: {"from": round(a, 3), "to": round(b, 3), "speed": v, "d": round((b - a) / v, 3), "label": label}  # noqa: E731
    heroes, at = [], 3.6
    for k, *_ in tests:
        s = runs[k]["s"]
        if k == "reaction":
            hits = clicks[k][1::2]
            pieces = [part(t - 0.5, t + 0.45, 1, "Real time, waits trimmed") for t in hits[:4]]
            pieces += [part(hits[4] - 0.06, hits[4] + 0.05, 0.05, "Slowed down 20 times"), part(s - 1.4, s, 1, real)]
            hold = 1.4
        elif k in ("aim", "typing"):
            pieces, hold = [part(0, s, 1, real)], 1.5
        else:
            v, tail = {"sequence": 2, "verbal": 3}.get(k, 4), 4.4
            pieces = [part(0, 1.5, 1, real), part(s - 1.5 - v * tail, s - 1.5, v, f"{v} times speed, skipping ahead"), part(s - 1.5, s, 1, real)]
            hold = 1.5
        d = sum(p["d"] for p in pieces)
        heroes.append({"start": round(at, 3), "d": round(d, 3), "reveal": round(d - hold, 3), "pieces": pieces})
        at += d
    ends = {"reaction": 0.0, "aim": 0.0, "typing": 0.0}
    return {"tests": [{"id": k, "name": n, "what": w, "score": sc, "unit": u, "human": h, "how": how, "finale": max(0, runs[k]["s"] - ends.get(k, 6.0)),
                       "teaser": {"reaction": clicks["reaction"][1] - 1.6, "aim": 0, "typing": 0.2}.get(k, max(0, runs[k]["s"] - 14))}
                      for k, n, w, sc, u, h, how in tests],
            "board": {"typing": " wpm", "sequence": "level ", "memory": "level ", "verbal": " words", "number": " digits", "chimp": " numbers"},
            "plan": {"title": {"words": 0.5, "end": 3.6}, "heroes": heroes, "board": {"start": round(at, 3)}, "end": round(at + 7.0, 3)},
            "fine": FINE.format(runs["aim"]["recorded"]), "runs": folder.resolve().as_uri(), "data": runs}


def shoot(job: tuple[dict, list[int], str]) -> None:
    from playwright.sync_api import sync_playwright

    film, numbers, out = job
    with sync_playwright() as pw:
        browser = pw.chromium.launch(args=["--allow-file-access-from-files"])
        page = browser.new_page(viewport={"width": 1920, "height": 1080})
        page.goto((HERE / film.get("page", "human_benchmark_film.html")).as_uri())
        page.evaluate("async film => { setup(film); await document.fonts.load('600 40px Geist'); await document.fonts.ready }", film)
        for n in numbers:
            page.evaluate("t => draw(t)", n / FPS)
            page.screenshot(path=f"{out}/{n:05d}.jpg", type="jpeg", quality=95)
        browser.close()


def sound(film: dict, out: Path) -> None:
    total = film["plan"]["end"]
    mix = np.zeros(int(total * RATE) + RATE)
    scale = [0, 3, 5, 7, 10, 12, 15, 17, 19, 22]

    def note(t: float, semitone: float, loud: float, length: float) -> None:
        x = np.arange(int(length * RATE)) / RATE
        f = 220 * 2 ** (semitone / 12)
        tone = (np.sin(2 * np.pi * f * x) + 0.35 * np.sin(4 * np.pi * f * x)) * np.exp(-x * 5 / length) * np.minimum(1, x * 400)
        i = int(t * RATE)
        n = min(len(tone), len(mix) - i)
        mix[i:i + n] += loud * tone[:n]

    for test, hero in zip(film["tests"], film["plan"]["heroes"]):
        at = hero["start"]
        for p in hero["pieces"]:
            for k, e in enumerate(film["data"][test["id"]]["inputs"]):
                if e[1] != "mousemove" and p["from"] <= e[0] < p["to"]:
                    key = e[1] == "keydown"
                    step = scale[k % 7] if key else scale[int(((e[2] or 0) / 1280 + 1 - (e[3] or 0) / 720) / 2 * 9.99) % 10]
                    note(at + (e[0] - p["from"]) / p["speed"], 12 + step, (0.05 if key else 0.13) / max(1, p["speed"] / 5), 0.12 if key else 0.3)
            at += p["d"]
        for k, semitone in enumerate((0, 7, 12, 16)):
            note(hero["start"] + hero["reveal"] + 0.05 * k, semitone, 0.12, 1.3)
    x = np.arange(len(mix)) / RATE
    for n, chord in enumerate([(-12, -5, 3), (-16, -4, 0), (-14, -2, 5), (-17, -5, 2)] * 6):  # a quiet pad, four seconds a chord
        w = np.clip(np.minimum(x - 4 * n + 0.5, 4 * n + 4.5 - x), 0, 1)
        mix += 0.028 * w * sum(np.sin(2 * np.pi * 220 * 2 ** (s / 12) * x) for s in chord)
    mix = np.tanh(1.5 * mix[:int(total * RATE)])
    fade = int(1.2 * RATE)
    mix[-fade:] *= np.linspace(1, 0, fade)
    with wave.open(str(out), "wb") as w:
        w.setparams((1, 2, RATE, 0, "NONE", ""))
        w.writeframes((mix / max(1e-9, abs(mix).max()) * 0.8 * 32767).astype("<i2").tobytes())


def render(film: dict, out: Path) -> None:
    total = int(film["plan"]["end"] * FPS)
    with tempfile.TemporaryDirectory() as td:
        step = -(-total // WORKERS)
        with ProcessPoolExecutor(WORKERS) as pool:
            list(pool.map(shoot, [(film, list(range(a, min(total, a + step))), td) for a in range(0, total, step)]))
        sound(film, Path(td) / "sound.wav")
        subprocess.run(["ffmpeg", "-y", "-v", "error", "-framerate", str(FPS), "-i", f"{td}/%05d.jpg", "-i", f"{td}/sound.wav", "-c:v", "libx264",
                        "-crf", "17", "-preset", "medium", "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart", "-shortest", str(out)],
                       check=True)


def main() -> None:
    folder, out = Path(sys.argv[1]), Path(sys.argv[2])
    film = plan(folder)
    print({t["name"]: t["score"] for t in film["tests"]}, "length", film["plan"]["end"], "s", flush=True)
    if "--stills" in sys.argv:
        shoot((film, [round(float(x) * FPS) for x in sys.argv[sys.argv.index("--stills") + 1:]], str(out)))
        return
    render(film, out)


if __name__ == "__main__":
    main()
