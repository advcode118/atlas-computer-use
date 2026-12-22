# /// script
# requires-python = ">=3.11"
# dependencies = [
#   "compass-browser @ https://github.com/advcode118/atlas-computer-use/releases/download/v1.2.0/compass_browser-1.2.0-py3-none-any.whl",
# ]
# ///
"""Check that Compass works on this computer. Run: uv run https://compass-browser.vercel.app/check.py

1. Makes sure there is a browser: Chrome, Edge or Playwright's Chromium. Downloads Chromium if there is none.
2. Starts the Compass MCP server with the same command your agent uses, and lists its tools.
3. Opens one public page through it.

It doesn't change your agent's settings, and it uses a temporary database, so it saves no routes.
"""
import asyncio
import json
import subprocess
import sys
import tempfile
from pathlib import Path

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from playwright.sync_api import sync_playwright

WHEEL = "https://github.com/advcode118/atlas-computer-use/releases/download/v1.2.0/compass_browser-1.2.0-py3-none-any.whl"
PAGE = "https://lib.rs/crates/serde"
NEEDED = {"act_start", "act_step", "act_done", "act_close"}


def find_browser() -> tuple[str, str]:
    """The browser Compass will use (it tries them in this order), or "" and the last error."""
    error = ""
    with sync_playwright() as pw:
        for channel, name in ((None, "Chromium"), ("chrome", "Chrome"), ("msedge", "Edge")):
            try:
                pw.chromium.launch(headless=True, channel=channel).close()
                return name, ""
            except Exception as exc:  # noqa: BLE001 - try the next one
                error = error or str(exc)
    return "", error


def ensure_browser() -> str:
    name, error = find_browser()
    if not name and "Executable doesn't exist" in error:
        print("No browser found. Downloading Chromium...", flush=True)
        subprocess.run([sys.executable, "-m", "playwright", "install", "chromium"], check=False)
        name, error = find_browser()
    if not name:
        fix = ("Chromium needs some system libraries. Run this, then run the check again:\n"
               "  sudo env \"PATH=$PATH\" uvx playwright install-deps chromium"
               if sys.platform == "linux" else
               "Install Chrome, or run this, then run the check again:\n  uvx playwright install chromium")
        sys.exit(f"COMPASS CHECK FAILED: no working browser.\n{fix}\n\nDetails: {error[:600]}")
    return name


async def check_server() -> str:
    """Start the server like an agent would and read one page. Returns what went wrong, or ""."""
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        server = StdioServerParameters(
            command="uvx", args=["--from", WHEEL, "compass-browser", "--db", str(Path(tmp) / "check.db")])
        async with stdio_client(server) as (read, write), ClientSession(read, write) as session:
            await session.initialize()
            tools = {t.name for t in (await session.list_tools()).tools}
            if missing := NEEDED - tools:
                return f"the server started but these tools are missing: {sorted(missing)}"
            print(f"Server: started, {len(tools)} tools ({', '.join(sorted(tools))})", flush=True)
            said = (await session.call_tool("act_start", {"task": "Tell me the latest version", "start_url": PAGE})).content[0].text
            try:
                result, end = json.JSONDecoder().raw_decode(said)
            except ValueError:
                result, end = {}, 0
            page = result.get("observation") or result.get("page") or said[end:].strip()  # part of the result, or after it
            if not (result.get("session_id") and "serde" in str(page)):
                return (f"the server works but couldn't open {PAGE}. Check the internet connection, then try again."
                        f"\n\nDetails: {said[:600]}")
            print(f"Page: opened {PAGE} and read {len(str(page))} characters", flush=True)
            await session.call_tool("act_close", {"session_id": result["session_id"]})
    return ""


def main() -> None:
    print(f"Browser: {ensure_browser()}", flush=True)
    if problem := asyncio.run(asyncio.wait_for(check_server(), 180)):
        sys.exit(f"COMPASS CHECK FAILED: {problem}")
    print("COMPASS CHECK PASSED")


if __name__ == "__main__":
    main()
