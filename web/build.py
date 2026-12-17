"""Build web/dist from template.html, the blind_v4 results and the files in web/public.

Every benchmark number on the page is computed here from the raw rows, so nothing is typed by hand.
web/public holds what AI agents read (install.md, llms.txt, check.py), the link preview image and the hosting rules.
Run: python web/build.py [path/to/paired_*.jsonl]
To try a build at another address, set COMPASS_SITE=https://that-address so the instructions point at it.
"""
from __future__ import annotations

import base64
import html
import json
import os
import re
import shutil
import statistics as st
import sys
from pathlib import Path
from urllib.parse import quote

ROOT = Path(__file__).resolve().parents[1]
WEB = Path(__file__).resolve().parent
BENCH = ROOT / "benchmarks" / "blind_v4"
REPO = "https://github.com/advcode118/atlas-computer-use"
LIVE = "https://compass-browser.vercel.app"
SITE = os.environ.get("COMPASS_SITE", LIVE).rstrip("/")
VERSION = re.search(r'^version = "(.+)"', (ROOT / "pyproject.toml").read_text(encoding="utf-8"), re.M).group(1)
REF = f"v{VERSION}"
WHEEL = f"{REPO}/releases/download/{REF}/compass_browser-{VERSION}-py3-none-any.whl"  # no Git needed, unlike git+https
RUN = f"uvx --from {WHEEL} compass-browser"
CLAUDE = f"claude mcp add compass --scope user -- {RUN}"
ARGS = ["--from", WHEEL, "compass-browser"]
PROMPT = f"Install Compass for me by following {SITE}/install.md"
SERVER = {"type": "stdio", "command": "uvx", "args": ARGS}
CURSOR_LINK = ("cursor://anysphere.cursor-deeplink/mcp/install?name=compass&config="
               + quote(base64.b64encode(json.dumps(SERVER, separators=(",", ":")).encode()).decode(), safe=""))
VSCODE_LINK = "vscode:mcp/install?" + quote(json.dumps({"name": "compass", **SERVER}, separators=(",", ":")), safe="")
e = html.escape


def cmd(text: str, label: str = "Command") -> str:
    return (f'<div class="cmd"><pre tabindex="0" aria-label="{e(label)}"><code>{e(text)}</code></pre>'
            '<button class="copy" type="button" data-copy>Copy</button></div>')


def step(text: str, *blocks: str) -> str:
    return f"<li><div><p>{text}</p>{''.join(blocks)}</div></li>"


OS = ('<div class="os" role="group" aria-label="Your computer"><button type="button" data-os="unix">Mac or Linux</button>'
      '<button type="button" data-os="win">Windows</button></div>')
UV = step(
    "Install uv, which runs Python tools. Skip this if you have it.", OS,
    f'<div class="unix">{cmd("curl -LsSf https://astral.sh/uv/install.sh | sh")}</div>',
    f'<div class="win">{cmd("winget install --id=astral-sh.uv -e")}</div>',
)
WARM = step("Open a new terminal and download Compass. This takes about a minute, once.", cmd(f"{RUN} --help"))
ASK = step(
    "Restart your agent and ask something about a website. Ask again about a different item and it'll use the saved route.",
    cmd("Use Compass to find the latest version of the serde crate on lib.rs", "Example question"),
)
BROWSER = ('<p class="note">Compass uses its own Chromium, or Chrome or Edge if you have them. '
           "If you have none of these, run <code>uvx playwright install chromium</code>.</p>")


def mcp(*how: str) -> str:
    return f"<ol>{UV}{WARM}{''.join(how)}{ASK}</ol>{BROWSER}"


def as_json(root: str, **extra: str) -> str:
    return json.dumps({root: {"compass": {**extra, "command": "uvx", "args": ARGS}}}, indent=2)


TOML = f"""[mcp_servers.compass]
command = "uvx"
args = {json.dumps(ARGS)}
startup_timeout_sec = 60"""

PIP = f'pip install "compass-browser[all] @ {WHEEL}"\nplaywright install chromium'
KEY = step(
    "Set your OpenAI key. A new kind of question cost about {{LEARN_USD}} in our test. Following a saved route costs almost nothing.", OS,
    f'<div class="unix">{cmd("export OPENAI_API_KEY=your-key")}</div>',
    f'<div class="win">{cmd(chr(36) + "env:OPENAI_API_KEY = " + chr(34) + "your-key" + chr(34))}</div>',
)
PY = '''from compass import Compass

compass = Compass()
first = compass.run("What is the latest version of requests?", "https://pypi.org/")
print(first.answer, first.evidence[0].url)

compass.wait_learning()  # you have the answer; this lets it finish saving the route

# Same kind of question, so this follows the saved route
second = compass.run("What is the latest version of httpx?", "https://pypi.org/")
print(second.answer, second.source, second.elapsed_s)'''
BU = '''import asyncio
from browser_use import ChatOpenAI
from compass import CompassAgent as Agent  # was: from browser_use import Agent

async def main():
    agent = Agent(
        task="On https://pypi.org/, what is the latest version of requests?",
        llm=ChatOpenAI(model="gpt-6.1-sol"),
    )
    history = await agent.run()
    print(history.final_result())

asyncio.run(main())'''

CLIENTS = [
    ("claude-code", "Claude Code", mcp(step("Add it to Claude Code, for all your projects.", cmd(CLAUDE)))),
    ("cursor", "Cursor", mcp(step(f'<a href="{e(CURSOR_LINK)}">Add it to Cursor in one click</a>, or open or create <code>.cursor/mcp.json</code> in your home folder and add this.', cmd(as_json("mcpServers", type="stdio"), "Cursor config")))),
    ("codex", "Codex", mcp(step("Add this to <code>.codex/config.toml</code> in your home folder.", cmd(TOML, "Codex config")))),
    ("vs-code", "VS Code", mcp(step(f'<a href="{e(VSCODE_LINK)}">Add it to VS Code in one click</a>, or press Ctrl+Shift+P (Cmd+Shift+P on a Mac), choose <b>MCP: Open User Configuration</b> and add this.', cmd(as_json("servers", type="stdio"), "VS Code config")))),
    ("claude-desktop", "Claude Desktop", mcp(step("Go to Settings, Developer, <b>Edit Config</b> and add this. Then quit Claude fully and open it again.", cmd(as_json("mcpServers"), "Claude Desktop config")))),
    ("antigravity", "Antigravity", mcp(step("Add it from your terminal.", cmd(f"agy mcp add compass -- {RUN}")))),
    ("devin", "Devin", mcp(step("Add it from your terminal.", cmd(f"devin mcp add -s user compass -- {RUN}")))),
    ("python", "Python", "<ol>" + step("Install Compass with Python 3.11 or newer.", cmd(PIP)) + KEY
     + step("Ask two similar questions.", cmd(PY, "Python example")) + "</ol>"
     '<p class="note">If Compass isn\'t sure, it hands the question to Browser Use and learns from that run.</p>'),
    ("browser-use", "Browser Use", "<ol>" + step("Install both together.", cmd(PIP)) + KEY
     + step("Change one import in your script. Everything else stays the same.", cmd(BU, "Browser Use example")) + "</ol>"),
    ("terminal", "Terminal", "<ol>" + step("Install Compass with Python 3.11 or newer.", cmd(PIP)) + KEY
     + step("Ask a question, then see what you've saved.", cmd('compass run "What is the latest version of requests?" --url https://pypi.org/\ncompass stats\ncompass skills')) + "</ol>"),
    ("http", "Anything else", "<ol>" + UV + step(
        "Start Compass as a local web service. Choose your own token.", cmd(f"{RUN} --http --port 8765 --token choose-a-secret"))
     + step("Point any MCP client at this address, with the header <code>Authorization: Bearer choose-a-secret</code>.", cmd("http://127.0.0.1:8765/mcp", "Address")) + "</ol>"
     '<p class="note">Any client that can start a local MCP server can also use the Cursor settings.</p>'),
]

FAQ = [
    ("Can it give me an out-of-date answer?",
     "It opens the live page every time and only returns text that's on that page now. It can still read the wrong thing on the right page, "
     "which is how the wrong answers in our earlier tests happened, so check the link it gives you when the answer matters."),
    ("What does it store, and where?",
     "Routes, page addresses, page titles, and the names of links and headings, in a folder called <code>.compass</code> in your home folder. "
     "Delete that folder to forget everything."),
    ("Does anything leave my computer?",
     "Compass has no server and sends us nothing. Your agent's model sees the pages it reads, as with any browsing tool. "
     "The Python version sends page content to OpenAI, and its Browser Use fallback sends anonymous usage data to Browser Use unless you set "
     "<code>ANONYMIZED_TELEMETRY=false</code>."),
    ("What does it cost?",
     "Compass itself is free. In a chat agent it uses your existing plan. In Python you pay OpenAI for the model calls."),
    ("My agent isn't using it. What do I do?",
     "Say \"use Compass\" in your question. If your agent can't see it, run the download step again in a terminal, since a slow first download can make the agent give up waiting."),
    ("How do I remove it?",
     "In Claude Code, run <code>claude mcp remove compass -s user</code>. In other agents, delete the Compass entry you added. Then delete the <code>.compass</code> folder."),
    ("Which setups have you tried?",
     "We ran full sessions in Claude Code on Windows, and the Python version on Windows. We tested that the Compass server starts and answers on its own. "
     "The steps for other agents follow their own documentation, so <a href=\"{{REPO}}/issues\">tell us</a> if one doesn't work."),
]


def load(path: Path) -> list[tuple[dict, dict, dict]]:
    """Paired rows where both arms got a fair attempt (outages and blocks are left out and counted)."""
    tasks = {t["id"]: t for t in json.loads((BENCH / "tasks.json").read_text(encoding="utf-8"))}
    pairs: dict[tuple, dict] = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        r = json.loads(line)
        pairs.setdefault((r["replicate"], r["task_id"]), {})[r["arm"]] = r
    return [(tasks[k[1]], p["compass"], p["browser_use"]) for k, p in sorted(pairs.items()) if len(p) == 2]


def replay_data(rows) -> list[dict]:
    """Use the first replicate for each store version task, not the fastest run."""
    runs = {}
    for task, compass, browser in rows:
        if compass["replicate"] != 1 or not compass["reused"] or task["site_host"] != "snapcraft.io":
            continue
        if compass["grade"] != "correct" or browser["grade"] != "correct":
            continue
        runs[task["id"]] = {
            "name": task["oracle"]["key"],
            "answer": compass["answer"],
            "times": [round(row["elapsed_s"] * 1000) for row in (compass, browser)],
        }
    tasks = ("v4_07_snapcraft_sib_2", "v4_07_snapcraft_sib_1", "v4_07_snapcraft_sib_5")
    return [runs[key] for key in tasks if key in runs]


def build(path: Path) -> dict:
    every = load(path)
    skip = {"oracle_error", "blocked_external"}
    rows = [x for x in every if x[1]["grade"] not in skip and x[2]["grade"] not in skip]
    mean = lambda xs: st.mean(xs) if xs else 0.0  # noqa: E731
    reused = [x for x in rows if x[1]["reused"]]
    learned = [x for x in rows if not x[1]["reused"]]
    later = [x for x in rows if not x[0]["id"].endswith("_learn_1")]

    def secs(xs, arm):
        return [x[arm]["elapsed_s"] for x in xs]

    def right(xs, arm):
        return sum(x[arm]["grade"] == "correct" for x in xs)

    def label(t):
        return f"{t['site_host']}: {t['oracle']['field'].replace('_', ' ')} of {t['oracle']['key']}"

    def pts(xs, arm):
        return [[round(x[arm]["elapsed_s"], 2), int(x[arm]["grade"] == "correct"), label(x[0])] for x in xs]

    med = {"bu": st.median(secs(rows, 2)), "reuse": st.median(secs(reused, 1)), "learn": st.median(secs(learned, 1))}
    longest = max(max(secs(rows, 1)), max(secs(rows, 2)))
    groups = [
        {"name": "Compass, following a route", "sub": f"{len(reused)} lookups", "c": "var(--course)", "med": med["reuse"], "pts": pts(reused, 1)},
        {"name": "Browser Use, every time", "sub": f"{len(rows)} lookups", "c": "var(--soft)", "med": med["bu"], "pts": pts(rows, 2)},
        {"name": "Compass, no route yet", "sub": f"{len(learned)} lookups", "c": "var(--first)", "med": med["learn"], "pts": pts(learned, 1)},
    ]
    wrong = [(n, t, r) for t, c, b in rows for n, r in (("Compass", c), ("Browser Use", b)) if r["grade"] == "wrong"]
    unsure = [(n, t, r) for t, c, b in rows for n, r in (("Compass", c), ("Browser Use", b)) if r["grade"] == "unsure"]
    facts = {
        "n": len(rows), "dropped": len(every) - len(rows), "sites": len({x[0]["site_id"] for x in rows}),
        "compass_right": right(rows, 1), "bu_right": right(rows, 2),
        "compass_wrong": sum(w[0] == "Compass" for w in wrong), "bu_wrong": sum(w[0] != "Compass" for w in wrong),
        "compass_unsure": sum(w[0] == "Compass" for w in unsure), "bu_unsure": sum(w[0] != "Compass" for w in unsure),
        "med": med, "reuse_share": len(reused) / len(rows),
        "reuse_speedup_mean": mean(secs(reused, 2)) / mean(secs(reused, 1)),
        "overall_mean": [mean(secs(rows, 1)), mean(secs(rows, 2))], "later_mean": [mean(secs(later, 1)), mean(secs(later, 2))],
        "learn_usd": mean([x[1]["usd"] for x in learned]), "reuse_usd": mean([x[1]["usd"] for x in reused]),
        "wrong": [(n, t["id"], r["answer"], r["expected"]) for n, t, r in wrong],
    }
    def cell(v, best):
        return f'<td class="best">{v}</td>' if best else f"<td>{v}</td>"

    def line(name, c, b, show, low=True):
        a, z = show(c), show(b)
        return f'<tr><th scope="row">{name}</th>{cell(a, a != z and (c < b) == low)}{cell(z, a != z and (b < c) == low)}</tr>'

    def per100(xs, arm):
        return 100 * mean([x[arm]["usd"] for x in xs])

    def p90(xs, arm):
        times = sorted(secs(xs, arm))
        return times[(9 * len(times) - 1) // 10]  # nearest rank

    time, money = (lambda v: f"{v:.1f}s"), (lambda v: f"${v:.2f}")
    facts["score"] = (
        line("Right answers", right(rows, 1), right(rows, 2), lambda v: f"{v} of {len(rows)}", low=False)
        + line("Average time on a saved route", mean(secs(reused, 1)), mean(secs(reused, 2)), time)
        + line("Average time with no route yet", mean(secs(learned, 1)), mean(secs(learned, 2)), time)
        + line("Average time, everything", mean(secs(rows, 1)), mean(secs(rows, 2)), time)
        + line("90th percentile time, everything", p90(rows, 1), p90(rows, 2), time)
        + line("Cost of 100 lookups on saved routes", per100(reused, 1), per100(reused, 2), money)
        + line("Cost of 100 lookups, everything", per100(rows, 1), per100(rows, 2), money))
    facts["reuse_mean"] = [mean(secs(reused, 1)), mean(secs(reused, 2))]
    first, helped = [x for x in rows if x not in later], secs([x for x in rows if x[1]["source"] == "browser_use_fallback"], 1)
    facts["first_mean"] = [mean(secs(first, 1)), mean(secs(first, 2))]
    facts["usd"] = [sum(x[a]["usd"] for x in rows) for a in (1, 2)]
    facts["fallbacks"] = [len(helped), min(helped, default=0), max(helped, default=0)]
    facts["counts"] = [len(reused), len(rows), len(learned)]
    return {"facts": facts, "groups": groups, "max": min(60, int(longest // 10 + 1) * 10), "replays": replay_data(rows)}


def curly(page: str) -> str:
    """Typographic quotes in prose only; code, scripts and attributes keep straight ones."""
    parts = re.split(r"(<(script|style|pre|code)\b.*?</\2>|<[^>]+>)", page, flags=re.S)
    for i in range(0, len(parts), 3):
        for straight, left, right in (('"', "\u201c", "\u201d"), ("'", "\u2018", "\u2019")):
            parts[i] = re.sub(rf"(^|[\s(]){straight}", rf"\1{left}", parts[i]).replace(straight, right)
    return "".join(p for i, p in enumerate(parts) if p and i % 3 != 2)


def render(src: Path, destination: Path) -> None:
    b = build(src)
    f = b["facts"]
    copy = json.loads((WEB / "results_copy.json").read_text(encoding="utf-8"))
    tabs, panels = [], []
    for i, (key, name, body) in enumerate(CLIENTS):
        tabs.append(f'<button type="button" role="tab" id="{key}" aria-controls="p-{key}" aria-selected="{str(not i).lower()}">{name}</button>')
        panels.append(f'<div class="panel" role="tabpanel" id="p-{key}" aria-labelledby="{key}">{body}</div>')
    plain = lambda s: re.sub(r"<[^>]+>", "", s)  # noqa: E731
    ld = {"@context": "https://schema.org", "@type": "FAQPage", "mainEntity": [
        {"@type": "Question", "name": q, "acceptedAnswer": {"@type": "Answer", "text": plain(a)}} for q, a in FAQ]}
    med = f["med"]
    fill = {
        "TABS": "".join(tabs), "PANELS": "".join(panels), "PROMPT_CMD": cmd(PROMPT, "Message for your agent"), "SITE": SITE,
        "FAQ": "".join(f"<details><summary>{q}</summary><div><p>{a}</p></div></details>" for q, a in FAQ),
        "FAQ_LD": json.dumps(ld).replace("</", "<\\/"),
        "BU_MED": f"{med['bu']:.1f}", "REUSE_MED": f"{med['reuse']:.1f}", "LEARN_MED": f"{med['learn']:.1f}",
        "SCORE": f.pop("score"), "SPEEDUP": f"{f['reuse_speedup_mean']:.1f}", "SITES": str(f["sites"]),
        "REUSE_MEAN": f"{f['reuse_mean'][0]:.1f}", "REUSE_BU_MEAN": f"{f['reuse_mean'][1]:.1f}",
        "ALL_MEAN": f"{f['overall_mean'][0]:.1f}", "ALL_BU_MEAN": f"{f['overall_mean'][1]:.1f}",
        **{k: str(v) for k, v in zip(("N_REUSE", "N_ALL", "N_LEARN"), f["counts"])},
        "LATER_X": f"{f['later_mean'][1] / f['later_mean'][0]:.1f}",
        "SAVING": str(round(100 * (1 - f["usd"][0] / f["usd"][1]))), "FIRST_MEAN": f"{f['first_mean'][0]:.1f}", "FIRST_BU_MEAN": f"{f['first_mean'][1]:.1f}",
        "N_BU_HELP": str(f["fallbacks"][0]), "BU_HELP_MIN": f"{f['fallbacks'][1]:.0f}", "BU_HELP_MAX": f"{f['fallbacks'][2]:.0f}",
        "LEARN_USD": f"${f['learn_usd']:.2f}",
        "PLOT_ALT": f"Time per lookup. Following a saved route: typically {med['reuse']:.1f} seconds. Browser Use: {med['bu']:.1f}. No route yet: {med['learn']:.1f}.",
        "DATA": json.dumps({k: b[k] for k in ("groups", "max", "replays")}, separators=(",", ":")).replace("</", "<\\/"),
        "ROUTES": (WEB / "public" / "routes.svg").read_text(encoding="utf-8"),
        **copy, "REPO": REPO, "REF": REF, "VERSION": VERSION,
    }
    destination.mkdir(exist_ok=True)
    out = (WEB / "template.html").read_text(encoding="utf-8")
    for _ in range(2):  # copy may itself contain placeholders
        for k, v in fill.items():
            out = out.replace("{{" + k + "}}", v)
    left = re.findall(r"\{\{[A-Z_]+\}\}", out)
    if left:
        raise SystemExit(f"unfilled placeholders: {left}")
    (destination / "index.html").write_text(curly(out), encoding="utf-8", newline="\n")
    for src_file in (WEB / "public").iterdir():
        dst = destination / src_file.name
        if src_file.suffix in (".md", ".txt", ".py"):
            dst.write_text(src_file.read_text(encoding="utf-8").replace(LIVE, SITE), encoding="utf-8", newline="\n")
        else:
            shutil.copyfile(src_file, dst)
    print(json.dumps(f, indent=1, ensure_ascii=False))
    print(f"built {destination} from {src.name}")


if __name__ == "__main__":
    source = Path(sys.argv[1]) if len(sys.argv) > 1 else sorted((BENCH / "results").glob("paired_*.jsonl"))[-1]
    render(source, WEB / "dist")
