# Compass

**Compass remembers the way around websites, so your AI agent doesn't have to find it again.**

The first time an agent looks something up on a site, Compass saves the route: which page to open and where the answer sits on it. Next time, even for a different item, it follows that route and reads the answer fresh from the live page. It never saves the answer itself.

There are two ways to use it:

| | Needs | Works with |
|---|---|---|
| **MCP server** | No API key. Your agent does the thinking. | Claude Code, Cursor, Codex, VS Code, Claude Desktop, Antigravity, Devin and other MCP clients |
| **Python package** | An OpenAI key | Your own scripts, the command line, or as a replacement for Browser Use's `Agent` |

## Results

400 paired lookups on 20 websites Compass hadn't been tuned on, against Browser Use 1.0.12 with the same model. One pair is left out because the right answer couldn't be fetched (Compass ran out of time on it, Browser Use answered).

| | Compass | Browser Use |
|---|---:|---:|
| Right answers | 397 of 399 | 397 of 399 |
| Average time on a saved route (268 lookups) | 2.3s | 11.3s |
| Average time learning a route (131 lookups) | 23.8s | 10.9s |
| Average time, everything | 9.4s | 11.2s |
| Cost, everything | $3.30 | $4.37 |

After the first question on each site, Compass was 1.4 times faster on average. That missed the target of 3 we set beforehand. It pays off when you come back to a site with similar questions. These numbers are for the Python version. [Tasks, rules and every result](benchmarks/blind_v3).

## Add it to your agent

1. [Install uv](https://docs.astral.sh/uv/getting-started/installation/) if you don't have it.

2. Download Compass once. A slow first download can make an agent give up waiting.

   ```bash
   uvx --from "compass-browser[mcp] @ https://github.com/advcode118/atlas-computer-use/releases/download/v1.0.1/compass_browser-1.0.1-py3-none-any.whl" python -m compass.mcp_server --help
   ```

3. Add it to your agent.

   **Claude Code**

   ```bash
   claude mcp add compass --scope user -- uvx --from "compass-browser[mcp] @ https://github.com/advcode118/atlas-computer-use/releases/download/v1.0.1/compass_browser-1.0.1-py3-none-any.whl" python -m compass.mcp_server
   ```

   **Cursor** (`~/.cursor/mcp.json`), **Claude Desktop** and most other clients. VS Code uses `"servers"` instead of `"mcpServers"`.

   ```json
   {
     "mcpServers": {
       "compass": {
         "command": "uvx",
         "args": [
           "--from",
           "compass-browser[mcp] @ https://github.com/advcode118/atlas-computer-use/releases/download/v1.0.1/compass_browser-1.0.1-py3-none-any.whl",
           "python",
           "-m",
           "compass.mcp_server"
         ]
       }
     }
   }
   ```

   **Codex** (`~/.codex/config.toml`)

   ```toml
   [mcp_servers.compass]
   command = "uvx"
   args = ["--from", "compass-browser[mcp] @ https://github.com/advcode118/atlas-computer-use/releases/download/v1.0.1/compass_browser-1.0.1-py3-none-any.whl", "python", "-m", "compass.mcp_server"]
   startup_timeout_sec = 60
   ```

4. Restart your agent and ask: *Use Compass to find the latest version of the serde crate on lib.rs.* Then ask about `tokio`, and it follows the saved route.

Compass uses its own Chromium, or Chrome or Edge if you have them. If you have none of these, run `uvx playwright install chromium`.

**Anything else, over HTTP:** add `--http --port 8765 --token choose-a-secret` to the `uvx` command in step 2 (in place of `--help`), then connect to `http://127.0.0.1:8765/mcp` with the header `Authorization: Bearer choose-a-secret`. Add `--enable-llm` to also expose `compass_run`, which needs `OPENAI_API_KEY`.

## Use it from Python

You need Python 3.11 or newer.

```bash
pip install "compass-browser[all] @ https://github.com/advcode118/atlas-computer-use/releases/download/v1.0.1/compass_browser-1.0.1-py3-none-any.whl"
playwright install chromium
export OPENAI_API_KEY="your-key"   # PowerShell: $env:OPENAI_API_KEY="your-key"
```

```python
import compass

first = compass.run("What is the latest version of requests?", "https://pypi.org/")
print(first.answer, first.evidence[0].url)

# Same kind of question, so this follows the saved route
second = compass.run("What is the latest version of httpx?", "https://pypi.org/")
print(second.answer, second.source, second.elapsed_s)
```

If Compass isn't sure of an answer, it hands the question to [Browser Use](https://github.com/browser-use/browser-use) and learns from that run.

### Replace Browser Use's `Agent`

Change one import:

```python
import asyncio
from browser_use import ChatOpenAI
from compass import CompassAgent as Agent  # was: from browser_use import Agent

async def main():
    agent = Agent(
        task="On https://pypi.org/, what is the latest version of requests?",
        llm=ChatOpenAI(model="gpt-6.1-sol"),
    )
    history = await agent.run()
    print(history.final_result())

asyncio.run(main())
```

### Command line

```bash
compass run "What is the latest version of requests?" --url https://pypi.org/
compass stats
compass skills
```

## When to leave it off

- **You'll only ask once.** Learning a route is slower than just looking.
- **The site needs a login.** Compass opens a clean browser with none of your accounts.
- **You want something done, not found.** It only looks things up, and it's built to refuse checkouts, payments and bookings.
- **The site blocks bots.** Compass doesn't try to get past "verify you're human" pages.

## How it works

1. **Purchases, payments and bookings are refused** before any page opens (`approval_required`).
2. **Exact repeat:** the saved route runs live in a separate process and the answer is checked against the page. No model calls.
3. **Similar question:** one cheap model call picks the route and fills in the new item, then the same checks run.
4. **New site or question type:** a solver writes a parameterised route, runs it live, and an auditor checks the evidence before it's saved.
5. **Not sure:** Browser Use takes over, and Compass tries to learn a route from its run.

With the MCP server, your agent does steps 3 and 4 itself using the `find_skill`, `run_skill` and `save_skill` tools.

## What it stores

Routes, page addresses, page titles, and the names of links and headings, in `~/.compass/`. Delete that folder to forget everything, or set `COMPASS_DB` to keep it elsewhere. Compass has no server and sends nothing to us. The Browser Use fallback sends anonymous usage data to Browser Use unless you set `ANONYMIZED_TELEMETRY=false`.

## Work on Compass

```bash
git clone https://github.com/advcode118/atlas-computer-use
cd atlas-computer-use
pip install -e ".[all,dev]"
playwright install chromium
pytest -q tests
```

`web/` holds the website. Build it with `python web/build.py`.
