"""Lazy package and MCP server startup: avoid loading heavy or legacy modules until needed."""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from compass.mcp_server import build_mcp
from compass.store import CompassStore

ROOT = Path(__file__).resolve().parents[1]


def test_import_compass_is_lazy():
    env = {**os.environ, "PYTHONPATH": os.pathsep.join([str(ROOT), str(ROOT / "atlas")])}
    code = (
        "import json, sys, compass; "
        "loaded = [m for m in ('compass.engine', 'compass.evidence', 'compass.visual', 'compass.browser_use', 'bs4') if m in sys.modules]; "
        "assert hasattr(compass, 'Compass') and hasattr(compass, 'parse_money') and hasattr(compass, 'BrowserChoice'); "
        "print(json.dumps(loaded))"
    )
    out = subprocess.check_output([sys.executable, "-c", code], env=env, text=True)
    assert json.loads(out) == []


def test_build_mcp_works_without_legacy_connector(tmp_path: Path):
    store = CompassStore(tmp_path / "c.db")
    try:
        mcp = build_mcp(None, store)
        tool_names = set(mcp._tool_manager._tools.keys()) if hasattr(mcp, "_tool_manager") else set()
        if tool_names:
            assert {"act_start", "act_step", "act_done", "act_close", "act_forget", "compass_stats"} <= tool_names
            assert "find_skill" not in tool_names
        with pytest.raises(ValueError, match="lookup_tools requires a connector"):
            build_mcp(None, store, lookup_tools=True)
    finally:
        store.close()
