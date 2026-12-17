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
    pairs = {task["oracle"]["key"]: (compass, browser) for task, compass, browser in build.load(source)
             if task["site_host"] == "snapcraft.io" and compass["replicate"] == 1 and compass["reused"]}
    assert {run["name"] for run in data["replays"]} == {"gimp", "firefox", "thunderbird"}
    for run in data["replays"]:
        compass, browser = pairs[run["name"]]
        assert run["answer"] == compass["answer"] == browser["answer"]
        assert run["times"] == [round(1000 * row["elapsed_s"]) for row in (compass, browser)]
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
