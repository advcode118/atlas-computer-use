"""Build web/dist/index.html from template.html and the blind_v3 results.

Every benchmark number on the page is computed here from the raw rows, so nothing is typed by hand.
Run: python web/build.py [path/to/paired_*.jsonl]
"""
from __future__ import annotations

import html
import json
import re
import statistics as st
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WEB = Path(__file__).resolve().parent
BENCH = ROOT / "benchmarks" / "blind_v3"
REPO = "https://github.com/advcode118/atlas-computer-use"
VERSION = re.search(r'^version = "(.+)"', (ROOT / "pyproject.toml").read_text(encoding="utf-8"), re.M).group(1)
REF = f"v{VERSION}"
WHEEL = f"{REPO}/releases/download/{REF}/compass_browser-{VERSION}-py3-none-any.whl"  # no Git needed, unlike git+https
SPEC = f"compass-browser[mcp] @ {WHEEL}"
RUN = f'uvx --from "{SPEC}" python -m compass.mcp_server'
CLAUDE = f"claude mcp add compass --scope user -- {RUN}"
ARGS = ["--from", SPEC, "python", "-m", "compass.mcp_server"]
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
    "Set your OpenAI key. Learning a route costs about {{LEARN_USD}} in our test. Following one costs almost nothing.", OS,
    f'<div class="unix">{cmd("export OPENAI_API_KEY=your-key")}</div>',
    f'<div class="win">{cmd(chr(36) + "env:OPENAI_API_KEY = " + chr(34) + "your-key" + chr(34))}</div>',
)
PY = '''import compass

first = compass.run("What is the latest version of requests?", "https://pypi.org/")
print(first.answer, first.evidence[0].url)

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
    ("cursor", "Cursor", mcp(step("Open or create <code>.cursor/mcp.json</code> in your home folder and add this.", cmd(as_json("mcpServers", type="stdio"), "Cursor config")))),
    ("codex", "Codex", mcp(step("Add this to <code>.codex/config.toml</code> in your home folder.", cmd(TOML, "Codex config")))),
    ("vs-code", "VS Code", mcp(step("Press Ctrl+Shift+P (Cmd+Shift+P on a Mac), choose <b>MCP: Open User Configuration</b> and add this.", cmd(as_json("servers", type="stdio"), "VS Code config")))),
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
     "which is how the wrong answers in our test happened, so check the link it gives you when the answer matters."),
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

    def usd(v: float) -> str:
        return f"${v:.2f}" if v >= 0.005 else f"${v:.3f}"

    def tr(name, xs):
        cells = [("Lookups", len(xs)), ("Compass right", right(xs, 1)), ("Browser Use right", right(xs, 2)),
                 ("Compass average", f"{mean(secs(xs, 1)):.1f}s"), ("Browser Use average", f"{mean(secs(xs, 2)):.1f}s"),
                 ("Compass cost", usd(sum(x[1]["usd"] for x in xs))), ("Browser Use cost", usd(sum(x[2]["usd"] for x in xs)))]
        return f"<tr><td>{name}</td>" + "".join(f'<td data-l="{k}">{v}</td>' for k, v in cells) + "</tr>"

    def label(t):
        return f"{t['site_host']}: {t['oracle']['field'].replace('_', ' ')} of {t['oracle']['key']}"

    def pts(xs, arm):
        return [[round(x[arm]["elapsed_s"], 2), int(x[arm]["grade"] == "correct"), label(x[0])] for x in xs]

    med = {"bu": st.median(secs(rows, 2)), "reuse": st.median(secs(reused, 1)), "learn": st.median(secs(learned, 1))}
    longest = max(max(secs(rows, 1)), max(secs(rows, 2)))
    groups = [
        {"name": "Compass, following a route", "sub": f"{len(reused)} lookups", "c": "var(--course)", "med": med["reuse"], "pts": pts(reused, 1)},
        {"name": "Browser Use, every time", "sub": f"{len(rows)} lookups", "c": "var(--soft)", "med": med["bu"], "pts": pts(rows, 2)},
        {"name": "Compass, learning a route", "sub": f"{len(learned)} lookups", "c": "var(--first)", "med": med["learn"], "pts": pts(learned, 1)},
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

    time, money = (lambda v: f"{v:.1f}s"), (lambda v: f"${v:.2f}")
    facts["score"] = (
        line("Right answers", right(rows, 1), right(rows, 2), lambda v: f"{v} of {len(rows)}", low=False)
        + line("Average time on a saved route", mean(secs(reused, 1)), mean(secs(reused, 2)), time)
        + line("Average time learning a route", mean(secs(learned, 1)), mean(secs(learned, 2)), time)
        + line("Average time, everything", mean(secs(rows, 1)), mean(secs(rows, 2)), time)
        + line("Cost of 100 lookups on saved routes", per100(reused, 1), per100(reused, 2), money)
        + line("Cost of 100 lookups, everything", per100(rows, 1), per100(rows, 2), money))
    facts["reuse_mean"] = [mean(secs(reused, 1)), mean(secs(reused, 2))]
    facts["counts"] = [len(reused), len(rows), len(learned)]
    return {"facts": facts, "groups": groups, "max": min(120, int(longest // 15 + 1) * 15),
            "rows": tr("Followed a saved route", reused) + tr("Learned a new route", learned) + tr("Everything", rows)}


def curly(page: str) -> str:
    """Typographic quotes in prose only; code, scripts and attributes keep straight ones."""
    parts = re.split(r"(<(script|style|pre|code)\b.*?</\2>|<[^>]+>)", page, flags=re.S)
    for i in range(0, len(parts), 3):
        for straight, left, right in (('"', "\u201c", "\u201d"), ("'", "\u2018", "\u2019")):
            parts[i] = re.sub(rf"(^|[\s(]){straight}", rf"\1{left}", parts[i]).replace(straight, right)
    return "".join(p for i, p in enumerate(parts) if p and i % 3 != 2)


def main() -> None:
    src = Path(sys.argv[1]) if len(sys.argv) > 1 else sorted((BENCH / "results").glob("paired_*.jsonl"))[-1]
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
    pretext = (WEB / "vendor" / "pretext.js").read_text(encoding="utf-8")
    # The vendored bundle renames its exports; bind the public names so inline code can call them.
    pretext = re.sub(r"export\{([^}]*)\};?\s*$", lambda m: "const " + ",".join(
        "{1}={0}".format(*p.strip().split(" as ")) for p in m.group(1).split(",")) + ";", pretext)
    med = f["med"]
    fill = {
        "TABS": "".join(tabs), "PANELS": "".join(panels), "CLAUDE_CMD": e(CLAUDE), "ROWS": b["rows"],
        "FAQ": "".join(f"<details><summary>{q}</summary><div><p>{a}</p></div></details>" for q, a in FAQ),
        "FAQ_LD": json.dumps(ld).replace("</", "<\\/"),
        "BU_MED": f"{med['bu']:.1f}", "REUSE_MED": f"{med['reuse']:.1f}", "LEARN_MED": f"{med['learn']:.1f}",
        "SCORE": f.pop("score"), "SPEEDUP": f"{f['reuse_speedup_mean']:.1f}", "SITES": str(f["sites"]),
        "REUSE_MEAN": f"{f['reuse_mean'][0]:.1f}", "REUSE_BU_MEAN": f"{f['reuse_mean'][1]:.1f}",
        "ALL_MEAN": f"{f['overall_mean'][0]:.1f}", "ALL_BU_MEAN": f"{f['overall_mean'][1]:.1f}",
        **{k: str(v) for k, v in zip(("N_REUSE", "N_ALL", "N_LEARN"), f["counts"])},
        "LEARN_USD": f"${f['learn_usd']:.2f}",
        "PLOT_ALT": f"Time per lookup. Following a saved route: typically {med['reuse']:.1f} seconds. Browser Use: {med['bu']:.1f}. Learning a route: {med['learn']:.1f}.",
        "DATA": json.dumps({"med": {k: round(v, 1) for k, v in med.items()}, "groups": b["groups"], "max": b["max"]}, separators=(",", ":")).replace("</", "<\\/"),
        "PRETEXT": pretext, **copy, "REPO": REPO, "REF": REF, "VERSION": VERSION,
    }
    (WEB / "dist").mkdir(exist_ok=True)
    for src_html, dest in (("template.html", "index.html"), ("template-v2.html", "v2.html")):
        out = (WEB / src_html).read_text(encoding="utf-8")
        for _ in range(2):  # copy may itself contain placeholders
            for k, v in fill.items():
                out = out.replace("{{" + k + "}}", v)
        left = re.findall(r"\{\{[A-Z_]+\}\}", out)
        if left:
            raise SystemExit(f"unfilled placeholders: {left}")
        (WEB / "dist" / dest).write_text(curly(out), encoding="utf-8", newline="\n")
    print(json.dumps(f, indent=1, ensure_ascii=False))
    print(f"built {WEB / 'dist'} from {src.name}")


if __name__ == "__main__":
    main()
