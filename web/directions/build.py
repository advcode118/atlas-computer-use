"""Build the five design directions next to today's page, from the same copy, recordings and benchmark rows.

Run: python web/directions/build.py   Then open web/directions/dist/index.html (works from disk, no server needed).
Each direction is <letter>.html (which sections, in what order, and its own first screen) plus <letter>.css.
"""
from __future__ import annotations

import colorsys
import contextlib
import io
import json
import re
import shutil
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
import build as site  # noqa: E402

DIST = HERE / "dist"
PUBLIC = HERE.parent / "public"
LETTERS = "abcde"


def themeable(css: str) -> str:
    """Turn today's fixed colours into a scale between --paper and --ink, so a direction can be light, dark or one colour."""
    def swap(m: re.Match) -> str:
        raw = m.group(1)
        full = "".join(c * 2 for c in raw) if len(raw) in (3, 4) else raw
        r, g, b = (int(full[i:i + 2], 16) for i in (0, 2, 4))
        alpha = int(full[6:8], 16) / 255 if len(full) == 8 else 1
        h, _, sat = colorsys.rgb_to_hsv(r / 255, g / 255, b / 255)[0], 0, (max(r, g, b) - min(r, g, b))
        light = (r + g + b) / 3
        if alpha < 1 and max(r, g, b) < 12:
            return m.group(0)  # shadows stay shadows
        if sat < 22:
            out = f"color-mix(in srgb,var(--ink) {max(0, min(100, (light - 9) / 2.39)):.0f}%,var(--paper))"
        elif h < .12 or h > .95:
            out = ("var(--on-course)" if light < 14 else "color-mix(in srgb,var(--course) 16%,var(--paper))" if light < 45
                   else "color-mix(in srgb,var(--course) 55%,var(--paper))" if light < 95 else "var(--course)" if r == 255 and g < 0x80 else "var(--course-text)")
        elif .25 < h < .45:
            out = "color-mix(in srgb,var(--good) 18%,var(--paper))" if light < 60 else "var(--good)"
        else:
            out = "color-mix(in srgb,var(--first) 14%,var(--paper))" if light < 60 else "color-mix(in srgb,var(--first) 60%,var(--paper))" if light < 125 else "var(--first)"
        return out if alpha == 1 else f"color-mix(in srgb,{out} {alpha * 100:.0f}%,transparent)"
    root = css.index("}", css.index(":root")) + 1
    return css[:root] + re.sub(r"#([0-9a-fA-F]{8}|[0-9a-fA-F]{6}|[0-9a-fA-F]{3,4})\b", swap, css[root:]).replace("color: white", "color: var(--ink)")


def relative(text: str) -> str:
    """Site-root addresses become relative ones, so the pages work in any folder."""
    text = re.sub(r'((?:src|href|poster)=")/(?!/)', r"\1", text)
    return re.sub(r"url\(/", "url(", text)


def between(page: str, start: str, end: str) -> str:
    i = page.index(start)
    return page[i:page.index(end, i) + len(end)]


def pieces(page: str) -> dict[str, str]:
    """Today's page cut into the parts a direction can rearrange."""
    out = {"head": between(page, "<header", "</header>"), "symbols": between(page, '<svg class="symbols"', "</svg>\n<header").removesuffix("\n<header"),
           "footer": between(page, "<footer", "</footer>"), "planet": between(page, '<div class="planet"', "</button>"),
           "compat": between(page, '<div class="compat">', "</div>\n</div>"), "prompt": between(page, '<div class="cmd"><pre tabindex="0" aria-label="Message', "</button></div>"),
           "race": between(page, '<div class="race-stage"', '<div class="stage"').removesuffix('<div class="stage"').rstrip(),
           "single": between(page, '<div class="stage"', '<div class="runs"').rsplit("</div>", 1)[0],
           "runs": between(page, '<div class="runs"', "</p>\n</div></section>").removesuffix("\n</div></section>"),
           "switch": between(page, '<div class="mode-switch"', "</div>"), "boards": between(page, '<div class="boards">', '<details class="more">').removesuffix('<details class="more">'),
           "more": between(page, '<details class="more">', "</div></details>"), "board": between(page, '<div class="board">\n<div class="tabs"', "</div></section>").removesuffix("\n</div></section>"),
           "faq": between(page, "<details><summary>Can it buy", "</div></div></section>").removesuffix("</div></div></section>"),
           "tail": between(page, '<div class="sr" role="status"', "</script>")}
    out["foot_short"] = re.sub(r'<li><a href="#(uses|workflow|limits)">.*?</li>', "", out["footer"])
    for m in re.finditer(r'<section[^>]*\bid="(\w+)".*?</section>', page, re.S):
        out[m.group(1)] = m.group(0)
    return out


def dots() -> str:
    """Every task of the newest blind set, both tools, for the chart in D."""
    rows = []
    for (name, _, task), (c, b) in sorted(site.task_pairs().items()):
        if name == site.MAIN:
            label = re.sub(r"^[a-z]\d*_", "", c["family"]).replace("_", " ")
            rows.append([label, int(c["role"] != "learn"), c["s"], b["s"], int(c["grade"] == "correct"), int(b["grade"] == "correct")])
    return json.dumps(rows, separators=(",", ":"))


def main() -> None:
    whole = HERE.parent / "dist"
    source = sorted((site.BENCH / "results").glob("paired_*.jsonl"))[-1]
    with contextlib.redirect_stdout(io.StringIO()):
        site.render(source, whole)
    page = relative((whole / "index.html").read_text(encoding="utf-8"))
    r = site.results(source)
    film = {run["id"]: run for run in site.demo()["runs"]}
    again = r["task_again"]
    slots = {**pieces(page), "dots": dots(), "map": (HERE / "assets" / "map.svg").read_text(encoding="utf-8"),
             "n_again": str(again["n"]), "n_all": str(r["task_all"]["n"]), "wrong": str(r["task_all"]["wrong"][0]), "sites": str(r["kinds"]),
             "again_s": f"{again['s'][0]:.1f}", "again_bu": f"{again['s'][1]:.1f}", "faster": f"{again['s'][1] / again['s'][0]:.1f}",
             "first_s": f"{r['task_first']['s'][0]:.1f}", "first_bu": f"{r['task_first']['s'][1]:.1f}",
             "again_usd": f"${again['usd'][0]:.2f}", "again_usd_bu": f"${again['usd'][1]:.2f}", "right": str(r["task_all"]["right"][0]), "right_bu": str(r["task_all"]["right"][1]),
             "cheaper": f"{100 * (1 - again['usd'][0] / again['usd'][1]):.0f}", "saved_s": f"{r['task_saved']['s'][0]:.1f}", "saved_n": str(r["task_saved"]["n"]),
             "demo_again": f"{film['again']['s']:.1f}", "demo_bu": f"{film['browser_use']['s']:.1f}", "bu_calls": str(film["browser_use"]["calls"]), "repo": site.REPO, "version": site.VERSION}

    if DIST.exists():
        shutil.rmtree(DIST)
    DIST.mkdir()
    for f in [*PUBLIC.iterdir(), *(HERE.parent / "demo").iterdir(), *(HERE / "assets").iterdir()]:
        if f.suffix in {".svg", ".webp", ".woff2", ".jpg", ".mp4", ".ico"} and f.name not in {"routes.svg", "map.svg"}:
            shutil.copyfile(f, DIST / f.name)
    demo_js = (PUBLIC / "demo.js").read_text(encoding="utf-8").replace("export function", "function").replace("'/again.mp4'", "'again.mp4'").replace(
        "'/browser_use.mp4'", "'browser_use.mp4'").replace("`/${id}", "`${id}")
    main_js = (PUBLIC / "site.js").read_text(encoding="utf-8").replace("import { setupDemo } from './demo.js';", "")
    globe = between(main_js, "motion.onclick", "/* copy buttons */").removesuffix("/* copy buttons */")
    main_js = main_js.replace(globe, "if (motion) {\n" + globe + "}\n").replace("stars.observe($('#end'));", "if ($('#stars')) stars.observe($('#stars').parentElement);")
    (DIST / "site.js").write_text("const setupDemo = (() => {\n" + demo_js + "\nreturn setupDemo;\n})();\n{\n" + main_js + "\n}\n", encoding="utf-8", newline="\n")
    css = "".join((PUBLIC / n).read_text(encoding="utf-8") for n in ("site.css", "demo.css"))
    (DIST / "today.css").write_text(relative(css), encoding="utf-8", newline="\n")
    fix = "\n@media (max-width: 740px) { .legal { flex-wrap: wrap } }\n"  # today's footer runs 8px off a phone screen
    (DIST / "base.css").write_text(relative(themeable(css)) + fix, encoding="utf-8", newline="\n")

    now = page.replace('<link rel="stylesheet" href="site.css">\n<link rel="stylesheet" href="demo.css">', '<link rel="stylesheet" href="today.css">')
    now = re.sub(r'<link rel="preload"[^>]+>\n', "", now)  # a cross-origin preload can't work from disk
    now = now.replace('<script type="module" src="site.js"></script>', '<script src="site.js"></script>')
    (DIST / "now.html").write_text(now, encoding="utf-8", newline="\n")
    mark = re.sub(r"<defs>.*?</defs>", "", (PUBLIC / "compass.svg").read_text(encoding="utf-8"), flags=re.S)
    mark = re.sub(r'fill="[^"]+"', 'fill="currentColor" stroke="none"', mark).replace("<svg", '<svg class="glyph" aria-hidden="true"')
    for x in LETTERS:
        body = (HERE / f"{x}.html").read_text(encoding="utf-8")
        for _ in range(2):  # a slot may hold another
            body = re.sub(r"\{\{(\w+)\}\}", lambda m: slots[m.group(1)], body)
        if x != "a":  # one-colour mark, so it takes the direction's colour
            body = re.sub(r'<img width="36" height="36" src="compass.svg" alt="">', lambda _: mark, body)
        title = re.search(r"<h1[^>]*>(.*?)</h1>", body, re.S).group(1)
        html = (f'<!DOCTYPE html>\n<html lang="en">\n<head>\n<meta charset="utf-8">\n<meta name="viewport" content="width=device-width, initial-scale=1">\n'
                f'<title>Compass {x.upper()}: {re.sub("<[^>]+>", " ", title).strip()}</title>\n<link rel="icon" href="compass.svg">\n'
                f'<link rel="stylesheet" href="base.css">\n<link rel="stylesheet" href="{x}.css">\n</head>\n<body>\n<a class="skip" href="#main">Skip to content</a>\n'
                f'{slots["symbols"]}\n{body}\n{slots["tail"]}\n<script src="site.js"></script>\n</body>\n</html>\n')
        ids = re.findall(r'\bid="([^"]+)"', html)
        dead = {h for h in re.findall(r'href="#([^"]+)"', html)} - set(ids)
        twice = {i for i in ids if ids.count(i) > 1}
        if dead or twice:
            raise SystemExit(f"{x}: links to nothing {sorted(dead)}, repeated ids {sorted(twice)}")
        (DIST / f"{x}.html").write_text(html, encoding="utf-8", newline="\n")
        shutil.copyfile(HERE / f"{x}.css", DIST / f"{x}.css")
    shutil.copyfile(HERE / "index.html", DIST / "index.html")
    print("built", DIST)


if __name__ == "__main__":
    main()
