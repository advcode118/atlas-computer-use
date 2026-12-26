"""The site, README, agent instructions and registry entry must all give the same, current install commands."""
from __future__ import annotations

import base64
import importlib.util
import json
import re
import tomllib
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlsplit

ROOT = Path(__file__).resolve().parents[1]
PUBLIC = ROOT / "web" / "public"
_spec = importlib.util.spec_from_file_location("site_build", ROOT / "web" / "build.py")
build = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(build)
INSTALL = (PUBLIC / "install.md").read_text(encoding="utf-8")


def test_every_wheel_url_is_the_current_release():
    for path in (ROOT / "README.md", PUBLIC / "install.md", PUBLIC / "llms.txt", PUBLIC / "check.py"):
        urls = set(re.findall(r"https://github\.com/\S+?\.whl", path.read_text(encoding="utf-8")))
        assert urls == {build.WHEEL}, path.name
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    assert build.SERVER == json.loads(base64.b64decode(re.search(r"config=([\w+/=]+)\)", readme).group(1)))
    assert build.WHEEL in unquote(unquote(unquote(re.search(r"https://vscode\.dev/\S+", readme).group(0))))


def test_agent_instructions_use_the_site_commands():
    for command in (f"{build.RUN} --help", build.CLAUDE, f"agy mcp add compass -- {build.RUN}",
                    f"devin mcp add -s user compass -- {build.RUN}", f"grok mcp add compass -- {build.RUN}"):
        assert command in INSTALL
    assert build.PROMPT in (ROOT / "README.md").read_text(encoding="utf-8")


def test_agent_config_blocks_parse_to_the_same_server():
    blocks = [json.loads(b) for b in re.findall(r"```json\n(.*?)```", INSTALL, re.S)]
    assert [next(iter(b)) for b in blocks] == ["mcpServers", "servers", "mcpServers"]
    codex = tomllib.loads(re.search(r"```toml\n(.*?)```", INSTALL, re.S).group(1))
    for servers in [next(iter(b.values())) for b in blocks] + [codex["mcp_servers"]]:
        assert servers["compass"]["command"] == "uvx"
        assert servers["compass"]["args"] == build.ARGS


def test_one_click_links_carry_the_same_server():
    query = parse_qs(urlsplit(build.CURSOR_LINK).query)
    assert query["name"] == ["compass"]
    assert json.loads(base64.b64decode(query["config"][0])) == build.SERVER
    assert json.loads(unquote(build.VSCODE_LINK.split("?", 1)[1])) == {"name": "compass", **build.SERVER}


def test_built_site_has_working_install_targets_and_local_assets(tmp_path):
    source = sorted((build.BENCH / "results").glob("paired_*.jsonl"))[-1]
    build.render(source, tmp_path)
    page = (tmp_path / "index.html").read_text(encoding="utf-8")
    assert build.PROMPT in page
    assert build.LIVE + "/install.md" in (tmp_path / "llms.txt").read_text(encoding="utf-8")
    assert build.CURSOR_LINK.replace("&", "&amp;") in page
    assert build.VSCODE_LINK in page
    for asset in re.findall(r'(?:src|href)="/([^"]+)"', page):
        assert (tmp_path / urlsplit(asset).path).is_file(), asset
    data = json.loads(re.search(r'<script type="application/json" id="data">(.*?)</script>', page, re.S).group(1))
    film = {run["name"]: run for run in json.loads((build.WEB / "demo" / "demo.json").read_text(encoding="utf-8"))["runs"]}
    assert [run["id"] for run in data["demo"]] == ["again", "first", "browser_use"]
    for run in data["demo"]:  # the page tells what was recorded, and the recording is there
        assert (run["s"], run["calls"], run["think"]) == tuple(film[run["id"]][k] for k in ("s", "calls", "model"))
        assert all(0 <= a < b <= run["s"] for a, b in run["think"]) and run["answer"] in film[run["id"]]["answer"]
        assert (tmp_path / f"{run['id']}.mp4").is_file() and (tmp_path / f"{run['id']}.jpg").is_file()
        assert f'data-run="{run["id"]}"' in page
    anchors = re.findall(r'\bid="([^"]+)"', page)
    assert len(anchors) == len(set(anchors))
    for target in re.findall(r'href="#([^"]+)"', page):
        assert target in anchors
    for key, _, _ in build.CLIENTS:
        assert f'aria-controls="p-{key}"' in page
        assert f'id="p-{key}" aria-labelledby="{key}"' in page


def test_registry_entry_matches_the_package():
    server = json.loads((ROOT / "server.json").read_text(encoding="utf-8"))
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    package = server["packages"][0]
    assert server["version"] == package["version"] == project["version"]
    assert package["identifier"] == project["name"] and project["name"] in project["scripts"]
    assert f"mcp-name: {server['name']} " in (ROOT / "README.md").read_text(encoding="utf-8")
    assert len(server["description"]) <= 100


def test_readme_gives_the_results_worked_out_from_every_run():
    r = build.results(sorted((build.BENCH / "results").glob("paired_*.jsonl"))[-1])
    tasks, lookups = (ROOT / "README.md").read_text(encoding="utf-8").split("### Tasks", 1)[1].split("## Add it", 1)[0].split("### Lookups", 1)
    assert f"{r['task_all']['n']} paired browser tasks" in tasks and f"on {r['kinds']} websites" in tasks and f"our last {['', '', 'two', 'three', 'four', 'five', 'six', 'seven', 'eight'][r['sets']]} sets" in tasks
    old = r["old_all"]
    assert (f"In the {r['old_sets']} earlier sets ({old['n']:,} tasks), read the same way, Compass got {old['right'][0]:,} right and {old['wrong'][0]} wrong, "
            f"and Browser Use {old['right'][1]:,} right and {old['wrong'][1]} wrong") in tasks
    assert "| Wrong answers | {} | {} |".format(*r["task_all"]["wrong"]) in tasks
    assert f"right answers is {100 * r['task_all']['right'][0] / r['task_all']['right'][1]:.1f}%" in tasks
    speed = lambda off: (r["task_again"]["s"][1] - off) / r["task_again"]["s"][0]  # noqa: E731
    assert f"repeats were {speed(0):.1f} times faster" in tasks and f"repeats would be about {speed(build.LAUNCH_S):.1f} times faster" in tasks
    same = r["task_plain"]
    assert "word for word ({}) | {:.1f}s | {:.1f}s |".format(same["n"], *same["s"]) in tasks and f"was {same['s'][1] / same['s'][0]:.1f} times faster on everyday tasks" in tasks
    assert "Compass got {} right, none wrong".format(same["right"][0]) in tasks and same["wrong"][0] == 0 and same["right"][1] == same["n"]
    assert f"With those 5 it is {r['task_same']['s'][1] / r['task_same']['s'][0]:.1f} times" in tasks and r["task_same"]["n"] - same["n"] == 5
    for table, kind, parts in ((tasks, "task", ("first", "again", "saved")), (lookups, "look", ("first", "again"))):
        every = r[f"{kind}_all"]
        assert "| Right answers{3} | {0} of {2} | {1} of {2} |".format(*every["right"], every["n"], ", read by hand" if kind == "task" else "") in table
        assert "everything | {:.1f}s | {:.1f}s |".format(*every["p90"]) in table
        for part in parts:
            assert "{}) | {:.1f}s | {:.1f}s |".format({"saved": f"{r['task_saved']['n']} of the {r['task_again']['n']}"}.get(part, r[f"{kind}_{part}"]["n"]), *r[f"{kind}_{part}"]["s"]) in table
        for part in ("first", "again"):
            assert "| ${:.2f} | ${:.2f} |".format(*r[f"{kind}_{part}"]["usd"]) in table
