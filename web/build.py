"""Build web/dist from template.html, the benchmark results, the demo recording and the files in web/public.

Every benchmark number on the page is computed here from the raw rows, so nothing is typed by hand: lookups from
benchmarks/blind_v4, tasks from every paired blind set in benchmarks/actions_v1 since set 19, with the older sets beside them. The demo in web/demo is made by record_demo.py.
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
from datetime import date
from pathlib import Path
from urllib.parse import quote

ROOT = Path(__file__).resolve().parents[1]
WEB = Path(__file__).resolve().parent
BENCH = ROOT / "benchmarks" / "blind_v4"
TASKS = ROOT / "benchmarks" / "actions_v1" / "results"
SINCE = 19  # the page leads with every paired task set from this one on, never one picked out; the older ones are in the full table
HARD = re.compile(r"j(6|7|8|9|10)_")  # the half of set 27 that was written to be hard, by its preregistration; no other set here has one
LAUNCH_S = 2.0  # what Browser Use 1.0.12 takes to start and close its browser here: six runs of 1.8 to 2.2 s, 23 December 2026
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
    "Restart your agent and give it a lookup or a task. Then ask for a similar one, and it'll use the saved steps.",
    cmd("Use Compass to find the latest version of the serde crate on lib.rs", "Example lookup"),
    cmd("Use Compass to log in to saucedemo.com as standard_user with password secret_sauce, add the backpack to the cart "
        "and tell me its price. You can submit the login and add to the cart.", "Example task"),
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
    "Set your OpenAI key. In our tests a new lookup cost about {{LEARN_USD}} and a new task about {{TASK_FIRST_USD}}. Repeating saved steps needs no model.", OS,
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
ACT = '''from compass import Compass

compass = Compass()
shop = "https://bstackdemo.com/"
task = "Show only {} phones, add the {} to the bag and tell me the bag's subtotal"

first = compass.act(task.format("Samsung", "Galaxy S20+"), shop)
print(first.answer, first.elapsed_s)

# Same task, another phone, so this repeats the saved steps
again = compass.act(task.format("Google", "Pixel 4"), shop)
print(again.answer, again.model_calls, again.elapsed_s)'''
BU = '''import asyncio
from browser_use import ChatOpenAI
from compass import CompassAgent as Agent  # was: from browser_use import Agent

async def main():
    agent = Agent(
        task="On https://pypi.org/, what is the latest version of requests?",
        llm=ChatOpenAI(model="gpt-6.2-sol"),
    )
    history = await agent.run()
    print(history.final_result())

asyncio.run(main())'''

CLIENTS = [
    ("claude-code", "Claude Code", mcp(step("Add it to Claude Code, for all your projects.", cmd(CLAUDE)))),
    ("antigravity", "Antigravity", mcp(step("Add it from your terminal.", cmd(f"agy mcp add compass -- {RUN}")))),
    ("codex", "Codex", mcp(step("Add this to <code>.codex/config.toml</code> in your home folder.", cmd(TOML, "Codex config")))),
    ("vs-code", "VS Code", mcp(step(f'<a href="{e(VSCODE_LINK)}">Add it to VS Code in one click</a>, or press Ctrl+Shift+P (Cmd+Shift+P on a Mac), choose <b>MCP: Open User Configuration</b> and add this.', cmd(as_json("servers", type="stdio"), "VS Code config")))),
    ("claude-desktop", "Claude Desktop", mcp(step("Go to Settings, Developer, <b>Edit Config</b> and add this. Then quit Claude fully and open it again.", cmd(as_json("mcpServers"), "Claude Desktop config")))),
    ("grok-build", "Grok Build", mcp(step("Add it from your terminal.", cmd(f"grok mcp add compass -- {RUN}")))),
    ("devin", "Devin", mcp(step("Add it from your terminal.", cmd(f"devin mcp add -s user compass -- {RUN}")))),
    ("cursor", "Cursor", mcp(step(f'<a href="{e(CURSOR_LINK)}">Add it to Cursor in one click</a>, or open or create <code>.cursor/mcp.json</code> in your home folder and add this.', cmd(as_json("mcpServers", type="stdio"), "Cursor config")))),
    ("python", "Python", "<ol>" + step("Install Compass with Python 3.11 or newer.", cmd(PIP)) + KEY
     + step("Do a task, then do it again for something else.", cmd(ACT, "Python task example"))
     + step("Or look something up.", cmd(PY, "Python lookup example")) + "</ol>"
     '<p class="note">If Compass gets stuck, it hands over to Browser Use, unless it has already sent something.</p>'),
    ("browser-use", "Browser Use", "<ol>" + step("Install both together.", cmd(PIP)) + KEY
     + step("Change one import in your script. Everything else stays the same.", cmd(BU, "Browser Use example")) + "</ol>"),
    ("terminal", "Terminal", "<ol>" + step("Install Compass with Python 3.11 or newer.", cmd(PIP)) + KEY
     + step("Ask a question, then see what you've saved.", cmd('compass run "What is the latest version of requests?" --url https://pypi.org/\ncompass stats\ncompass skills')) + "</ol>"),
    ("http", "Anything else", "<ol>" + UV + step(
        "Start Compass as a local web service. Choose your own token.", cmd(f"{RUN} --http --port 8765 --token choose-a-secret"))
     + step("Point any MCP client at this address, with the header <code>Authorization: Bearer choose-a-secret</code>.", cmd("http://127.0.0.1:8765/mcp", "Address")) + "</ol>"
     '<p class="note">Any client that can start a local MCP server can also use the Claude Desktop JSON settings.</p>'),
]

FAQ = [
    ("Can it buy something or send a form by mistake?",
     "It stops before any step that sends something, such as a form, an order or a booking, unless you approved sending. Before it buys, posts, books or "
     "deletes anything, Compass asks you itself and shows what would be sent. Your agent can't answer for you. It tells these steps apart by their "
     "names and the requests they send, so it can miss one with a vague name. It only carries on if you approve, "
     "and once something has been sent it never starts the task again, so nothing is sent twice. Give approval for the task you mean, not in general."),
    ("Why did it refuse to buy, post, book or delete something?",
     "Your app may not be able to show Compass's question (it needs \"MCP elicitation\"). Compass then doesn't do the step, and says so. You can do that step yourself, "
     "use an app that can ask, such as Claude Code, or add <code>--trust-agent-confirm</code> to the end of Compass's arguments. With that setting your agent "
     "tells Compass that you said yes, and Compass takes its word for it, so only use it with an agent you trust to ask. This is new in version 1.3.0."),
    ("What happens when the website changes?",
     "Compass checks every step: it must be on the same page, find exactly one match, and see the page change the way it did before. "
     "If a check fails, the model takes over from that point and Compass saves the new way."),
    ("Can it give me an out-of-date answer?",
     "It opens the live page every time and only returns text that's on that page now. It can still read the wrong thing on the right page, "
     "which is how the wrong answers in our earlier tests happened, so check the link it gives you when the answer matters."),
    ("What does it store, and where?",
     "For lookups: routes, page addresses, page titles, and the names of links and headings, never the answer. For tasks: the steps, and short pieces "
     "of page text it uses to check them, which can include the last result. If you save a sign-in with <code>compass login</code>, that site's cookies "
     "stay in <code>.compass/sessions</code>. It never saves passwords. Everything is in <code>.compass</code> in your home folder—delete that folder to forget it all."),
    ("Does anything leave my computer?",
     "Compass has no server and sends us nothing. Your agent's model sees the pages it reads, as with any browsing tool. "
     "The Python version sends page content to OpenAI, and its Browser Use fallback sends anonymous usage data to Browser Use unless you set "
     "<code>ANONYMIZED_TELEMETRY=false</code>."),
    ("What does it cost?",
     "Compass itself is free. In a chat agent it uses your existing plan. In Python you pay OpenAI for the model calls."),
    ("My agent isn't using it. What do I do?",
     "Say \"use Compass\" in your message. If your agent can't see it, run the download step again in a terminal, since a slow first download can make the agent give up waiting."),
    ("How do I remove it?",
     "In Claude Code, run <code>claude mcp remove compass -s user</code>. In other agents, delete the Compass entry you added. Then delete the <code>.compass</code> folder."),
    ("Which setups have you tried?",
     "We ran full lookup sessions in Claude Code on Windows, and lookups and tasks with the Python version on Windows. We tested that the Compass server starts and answers on its own. "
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


def task_pairs() -> dict[tuple, tuple[dict, dict]]:
    """Every blind set of browser tasks, the ones that went badly included: (set, replicate, task) -> both runs."""
    runs: dict[tuple, dict] = {}
    for d in sorted([*TASKS.glob("blind*/"), *TASKS.glob("next10*/")]):
        name, rep, arm = re.match(r"((?:blind|next)\d*)_(r\d+)_(compass|browser_use)_", d.name).groups()
        for text in (d / "rows.jsonl").read_text(encoding="utf-8").splitlines():
            r = json.loads(text)
            runs.setdefault((name, rep, r["id"]), {})[arm] = r
    # The marking is frozen and refuses some right answers, mostly long ones and mostly Browser Use's. Those were read by hand.
    for x in json.loads((TASKS / "read_by_hand.json").read_text(encoding="utf-8")):
        runs[x["set"], "r1", x["id"]][x["arm"]].update(grade=x.get("grade", "correct"), by_hand=True)
    return {k: (p["compass"], p["browser_use"]) for k, p in runs.items() if len(p) == 2}


def p90(times: list[float]) -> float:
    return sorted(times)[(9 * len(times) - 1) // 10]  # nearest rank


def sums(pairs: list) -> dict:
    """Compass and Browser Use on the same runs. Cost is for 100 of them, in dollars."""
    out: dict = {"n": len(pairs)}
    for k, f in (("s", lambda xs: st.mean(x["s"] for x in xs)), ("p90", lambda xs: p90([x["s"] for x in xs])),
                 ("usd", lambda xs: 100 * st.mean(x["usd"] for x in xs)),
                 ("right", lambda xs: sum(x["grade"] == "correct" for x in xs)),
                 ("wrong", lambda xs: sum(x["grade"] == "wrong" for x in xs))):
        out[k] = [f([p[arm] for p in pairs]) for arm in (0, 1)]
    return out


def set_no(name: str) -> int:
    return int(re.sub(r"\D", "", name) or 1)


def results(source: Path) -> dict:
    """First time and second time on, for tasks and for lookups. A first task is the first of its kind on a site; a first
    lookup is the first question on a site. Runs left out because the site was down or blocked are counted in "dropped"."""
    found = task_pairs()
    main = {k: p for k, p in found.items() if set_no(k[0]) >= SINCE}
    tasks = [*main.values()]
    old = [p for k, p in found.items() if k not in main]
    again = [p for p in tasks if p[0]["role"] != "learn"]
    every = load(source)
    skip = {"oracle_error", "blocked_external"}
    kept = [(t, {**c, "s": c["elapsed_s"]}, {**b, "s": b["elapsed_s"]}) for t, c, b in every
            if c["grade"] not in skip and b["grade"] not in skip]
    new = lambda t: t["id"].endswith("_learn_1")  # noqa: E731
    return {
        "sets": len({k[0] for k in main}), "old_sets": len({k[0] for k in found} - {k[0] for k in main}), "kinds": len({(k[0], p[0]["family"]) for k, p in main.items()}),
        "by_hand": sum(p[1].get("by_hand", False) for p in tasks), "dropped": len(every) - len(kept), "sites": len({t["site_id"] for t, _, _ in kept}),
        "task_first": sums([p for p in tasks if p[0]["role"] == "learn"]), "task_again": sums(again),
        "task_same": sums([p for p in again if p[0]["role"] == "exact"]), "task_plain": sums([p for p in again if p[0]["role"] == "exact" and not HARD.match(p[0]["id"])]), "task_other": sums([p for p in again if p[0]["role"] != "exact"]),
        "task_saved": sums([p for p in again if not p[0]["calls"] and p[0]["status"] == "verified"]), "task_all": sums(tasks),
        "old_first": sums([p for p in old if p[0]["role"] == "learn"]), "old_again": sums([p for p in old if p[0]["role"] != "learn"]),
        "old_all": sums(old),
        "look_first": sums([(c, b) for t, c, b in kept if new(t)]), "look_again": sums([(c, b) for t, c, b in kept if not new(t)]),
        "look_all": sums([(c, b) for _, c, b in kept]),
    }


def compared(r: dict, k: str) -> tuple[str, str]:
    """Compass against Browser Use as a number and a word, worked out from the averages."""
    c, b = r[k]
    if abs(c / b - 1) < 0.03:
        return "Same", "speed" if k == "s" else "cost"
    if k == "s" and b / c >= 1.3:
        return f"{b / c:.1f}&times;", "faster"
    return f"{abs(100 * (c / b - 1)):.0f}%", {"s": ("faster", "slower"), "usd": ("cheaper", "more expensive")}[k][c > b]


def board(title: str, what: str, first: dict, again: dict, note: str, top: dict) -> str:
    """Keep the two measures on consistent scales across tasks and lookups."""
    show = {"s": lambda v: f"{v:.1f}s", "usd": lambda v: f"${v:.2f}"}
    label = {"s": "Average time", "usd": "Cost per 100 runs"}
    out = [f'<div class="bench"><div class="subject"><h3>{title}</h3><p>{what}</p><p class="cap">{note}</p></div>',
           '<div class="measure" aria-hidden="true">' + "".join(f"<span>{metric}</span>" for metric in label.values()) + "</div>"]
    for name, r in (("First run", first), ("Repeats", again)):
        out.append(f'<div class="when"><h4>{name}</h4>')
        for k, metric in label.items():
            out.append(f'<div><span class="sr">{metric}</span>')
            for arm, who in enumerate(("Compass", "Browser Use")):
                v = r[k][arm]
                out.append(f'<div class="meter{"" if arm else " us"}" style="--v:{v / top[k]:.3f}"><span class="sr">{who}</span><em><i></i></em><b>{show[k](v)}</b></div>')
            out.append("</div>")
        out.append("</div>")
    out.append('<div class="verdict">')
    for k in label:
        big, word = compared(again, k)
        out.append(f'<p><span class="sr">Compass on repeats: </span><b>{big}</b> {word}</p>')
    return "".join(out) + "</div></div>"


def full_table(r: dict) -> str:
    rows = [("Tasks, first time", "task_first"), ("Tasks, same one again", "task_same"), ("&ndash; without the hard ones", "task_plain"), ("Tasks, same kind, different item", "task_other"),
            ("Tasks, everything", "task_all"), ("Earlier tasks, first time", "old_first"), ("Earlier tasks, after that", "old_again"),
            ("Earlier tasks, everything", "old_all"), ("Lookups, first on a site", "look_first"), ("Lookups, after that", "look_again"),
            ("Lookups, everything", "look_all")]
    sec, usd = (lambda v: f"{v:.1f}s"), (lambda v: f"${v:.2f}")
    out = []
    for name, key in rows:
        x = r[key]
        cells = "".join(f"<td>{show(x[k][arm])}</td>" for k, show in (("s", sec), ("p90", sec), ("usd", usd), ("right", str)) for arm in (0, 1))
        out.append(f'<tr{" class=all" if key.endswith("_all") else ""}><th scope="row">{name}</th><td>{x["n"]}</td>{cells}</tr>')
    return "".join(out)


# What each recorded step did, in words. Browser Use writes code, so its steps are described by what the film shows.
SAID = {"check": "Tick {}", "click": "Click {}"}
BU_STEPS = {"goto_url": "Open the shop", "wait_for_load": "Wait for the page", "def": "Tick Google",
            "print": "List the phones on the page", "click_node": "Click Add to cart"}
TITLES = {"again": ("Compass, second time", "Google Pixel 4"), "first": ("Compass, first time", "Samsung Galaxy S20+"),
          "browser_use": ("Browser Use", "Google Pixel 4")}


def demo() -> dict:
    """The recorded runs as the page shows them: when the model was thinking, and what was done when."""
    film = json.loads((WEB / "demo" / "demo.json").read_text(encoding="utf-8"))
    runs = []
    for r in sorted(film["runs"], key=lambda r: list(TITLES).index(r["name"])):
        acts = [[a, SAID[verb].format(name) if r["who"] == "Compass" else BU_STEPS[verb]] for a, _, verb, name, _ in r["steps"]]
        if r["who"] == "Compass":
            acts.insert(0, [0, "Open the shop"])
            acts.append([r["s"], "Read the subtotal"])
        name, phone = TITLES[r["name"]]
        runs.append({"id": r["name"], "name": name, "phone": phone, "s": r["s"], "calls": r["calls"], "usd": r["usd"],
                     "think": r["model"], "task": r["task"], "acts": acts,
                     "answer": re.search(r"\$ ?([\d,.]+\d)", r["answer"]).group(1)})
    return {"recorded": film["recorded"], "runs": runs}


def timelines(runs: list[dict]) -> str:
    """One button per run; its bar shows, on a shared scale, when the model was thinking and when the browser was working."""
    longest = max(r["s"] for r in runs)
    out = []
    for r in runs:
        calls = f"{r['calls']} model calls" if r["calls"] else "no model calls"
        think = "".join(f'<i style="left:{100 * a / r["s"]:.2f}%;width:{100 * (b - a) / r["s"]:.2f}%"></i>' for a, b in r["think"])
        out.append(f'<button type="button" class="run" data-run="{r["id"]}" aria-pressed="false"><span class="who"><b>{r["name"]}</b>'
                   f'<small>{r["phone"]}, {calls}</small></span><span class="track"><span class="bar" style="width:{100 * r["s"] / longest:.2f}%">'
                   f'{think}<em></em></span></span><span class="took">{r["s"]:.1f}s</span></button>')
    return "".join(out)


def curly(page: str) -> str:
    """Typographic quotes in prose only; code, scripts and attributes keep straight ones."""
    parts = re.split(r"(<(script|style|pre|code)\b.*?</\2>|<[^>]+>)", page, flags=re.S)
    for i in range(0, len(parts), 3):
        for straight, left, right in (('"', "\u201c", "\u201d"), ("'", "\u2018", "\u2019")):
            parts[i] = re.sub(rf"(^|[\s(]){straight}", rf"\1{left}", parts[i]).replace(straight, right)
    return "".join(p for i, p in enumerate(parts) if p and i % 3 != 2)


def render(src: Path, destination: Path) -> None:
    tabs, panels = [], []
    for i, (key, name, body) in enumerate(CLIENTS):
        tabs.append(f'<button type="button" role="tab" id="{key}" aria-controls="p-{key}" aria-selected="{str(not i).lower()}">{name}</button>')
        panels.append(f'<div class="panel" role="tabpanel" id="p-{key}" aria-labelledby="{key}">{body}</div>')
    plain = lambda s: re.sub(r"<[^>]+>", "", s)  # noqa: E731
    ld = {"@context": "https://schema.org", "@type": "FAQPage", "mainEntity": [
        {"@type": "Question", "name": q, "acceptedAnswer": {"@type": "Answer", "text": plain(a)}} for q, a in FAQ]}
    r, film = results(src), demo()
    by_id = {run["id"]: run for run in film["runs"]}
    groups = ("task_first", "task_again", "look_first", "look_again")
    top = {k: max(max(r[g][k]) for g in groups) for k in ("s", "usd")}
    day = date.fromisoformat(film["recorded"])
    fill = {
        "TABS": "".join(tabs), "PANELS": "".join(panels), "PROMPT_CMD": cmd(PROMPT, "Message for your agent"), "SITE": SITE,
        "FAQ": "".join(f"<details><summary>{q}</summary><div><p>{a}</p></div></details>" for q, a in FAQ),
        "FAQ_LD": json.dumps(ld).replace("</", "<\\/"),
        "BOARDS": board("Browser tasks", "Use a calculator, search a site or find a fact on one of its pages.", r["task_first"], r["task_again"],
                        f"Right out of {r['task_all']['n']}: <br>Compass {r['task_all']['right'][0]}, Browser Use {r['task_all']['right'][1]}.", top)
        + board("Lookups", "Find a package's version or licence.", r["look_first"], r["look_again"],
                f"Both got all {r['look_all']['n']} right.", top),
        "FULL_TABLE": full_table(r), "LEARN_USD": f"${r['look_first']['usd'][0] / 100:.2f}", "TASK_FIRST_USD": f"${r['task_first']['usd'][0] / 100:.2f}",
        **{f"{k.upper()}{arm}": f"{r[k]['s'][i]:.{d}f}" for k, d in (("task_saved", 1),) for i, arm in enumerate(("", "_BU"))},
        **{f"N_{k.upper()}": str(r[k]["n"]) for k in ("task_all", "task_again", "task_saved", "look_all", "old_all")},
        "SITES": str(r["sites"]), "SETS": str(r["sets"]), "OLD_SETS": str(r["old_sets"]), "KINDS": str(r["kinds"]), "BY_HAND": str(r["by_hand"]),
        "WRONG": str(r["task_all"]["wrong"][0]), "NO_ANSWER": str(r["task_all"]["n"] - r["task_all"]["right"][0] - r["task_all"]["wrong"][0]), "RIGHT_PCT": f"{100 * r['task_all']['right'][0] / r['task_all']['right'][1]:.1f}",
        "BU_WRONG": str(r["task_all"]["wrong"][1] or "none"), "FASTER": f"{r['task_again']['s'][1] / r['task_again']['s'][0]:.1f}",
        "SAME": f"{r['task_plain']['s'][1] / r['task_plain']['s'][0]:.1f}", "N_SAME": str(r["task_plain"]["n"]), "SAME_S": f"{r['task_plain']['s'][0]:.1f}", "SAME_BU_S": f"{r['task_plain']['s'][1]:.1f}",
        "SAME_OPEN": f"{(r['task_plain']['s'][1] - LAUNCH_S) / r['task_plain']['s'][0]:.1f}", "FASTER_OPEN": f"{(r['task_again']['s'][1] - LAUNCH_S) / r['task_again']['s'][0]:.1f}",
        "CHEAPER_PCT": f"{abs(100 * (r['task_again']['usd'][0] / r['task_again']['usd'][1] - 1)):.0f}",
        "DEMO_FIRST_S": f"{by_id['first']['s']:.1f}",
        "DEMO_AGAIN_S": f"{by_id['again']['s']:.1f}", "DEMO_BU_S": f"{by_id['browser_use']['s']:.1f}",
        "DEMO_FIRST_TOTAL": e(by_id["first"]["answer"].replace("$ ", "$")),
        "DEMO_AGAIN_TOTAL": e(by_id["again"]["answer"].replace("$ ", "$")),
        "DEMO_SAVED_S": f"{by_id['browser_use']['s'] - by_id['again']['s']:.1f}",
        "DEMO_BU_CALLS": str(by_id["browser_use"]["calls"]), "DEMO_BU_USD": f"${by_id['browser_use']['usd']:.2f}",
        "DEMO_RATIO": f"{by_id['browser_use']['s'] / by_id['again']['s']:.0f}",
        "TIMELINES": timelines(film["runs"]), "DEMO_DAY": f"{day.day} {day:%B %Y}",
        "DATA": json.dumps({"demo": film["runs"]}, separators=(",", ":")).replace("</", "<\\/"),
        "ROUTES": (WEB / "public" / "routes.svg").read_text(encoding="utf-8"),
        "REPO": REPO, "REF": REF, "VERSION": VERSION,
    }
    destination.mkdir(exist_ok=True)
    out = (WEB / "template.html").read_text(encoding="utf-8")
    for k, v in fill.items():
        out = out.replace("{{" + k + "}}", v)
    left = re.findall(r"\{\{[A-Z_]+\}\}", out)
    if left:
        raise SystemExit(f"unfilled placeholders: {left}")
    (destination / "index.html").write_text(curly(out), encoding="utf-8", newline="\n")
    for src_file in [*(WEB / "public").iterdir(), *(x for x in (WEB / "demo").iterdir() if x.suffix != ".json")]:
        dst = destination / src_file.name
        if src_file.suffix in (".md", ".txt", ".py"):
            dst.write_text(src_file.read_text(encoding="utf-8").replace(LIVE, SITE), encoding="utf-8", newline="\n")
        else:
            shutil.copyfile(src_file, dst)
    print(json.dumps(r, indent=1))
    print(f"built {destination} from {src.name}")


if __name__ == "__main__":
    source = Path(sys.argv[1]) if len(sys.argv) > 1 else sorted((BENCH / "results").glob("paired_*.jsonl"))[-1]
    render(source, WEB / "dist")
