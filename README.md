# Compass v1

**Make your browser agents faster and cheaper on websites they've seen before — without adding wrong answers.**

Compass learns **how** to find information on a site (a reusable, parameterised navigation & extraction skill stored locally in SQLite), **never** the information itself. On repeat, reworded, or different-input (sibling) tasks, it runs the skill fresh against the live page, verifies the answer against live page evidence, and automatically falls back to stock [Browser Use](https://github.com/browser-use/browser-use) whenever it is unsure — learning from fallback runs too.

---

## Zero to working in under 5 minutes

### 1. Install

```bash
pip install -e ".[all]"
playwright install chromium
```

### 2. Set your OpenAI key

```bash
export OPENAI_API_KEY="sk-..."   # PowerShell: $env:OPENAI_API_KEY="sk-..."
```

*(Using the MCP server only? No API key needed — `compass-mcp` is 100% model-free by default.)*

### 3. Run in Python (one call)

```python
import compass

# First visit: learns a parameterised skill for rubygems.org
res = compass.run("What is the latest version of the 'rails' gem?", "https://rubygems.org/")
print(res.answer)          # e.g. "8.1.4.1"
print(res.source)          # "cold_skill"
print(res.evidence[0].url) # live page URL + snippet

# Sibling task (different input, same site): reuses the learned skill in ~2s!
res2 = compass.run("What is the latest version of the 'sidekiq' gem?", "https://rubygems.org/")
print(res2.answer, res2.source, f"{res2.elapsed_s:.2f}s")  # "sibling_replay"

# Exact repeat on live/changing pages: 0 model calls, $0.00!
res3 = compass.run("What is the latest version of the 'rails' gem?", "https://rubygems.org/")
print(res3.answer, res3.source, f"{res3.elapsed_s:.2f}s")  # "exact_replay"

# See reuse hits, time & cost saved
print(compass.format_stats())
```

### 4. Drop-in wrapper around Browser Use's `Agent`

Swap **one import line** to accelerate any existing Browser Use script:

```python
import asyncio
from browser_use import ChatOpenAI
from compass import CompassAgent as Agent  # drop-in replacement for browser_use.Agent

async def main():
    llm = ChatOpenAI("gpt-6.1-sol")
    agent = Agent(
        task="On https://www.kernel.org/, what is the latest stable kernel version?",
        llm=llm,
    )
    history = await agent.run()
    print(history.final_result())

asyncio.run(main())
```

If Compass has a verified answer from the live page, it returns immediately. If Compass is unsure, it hands off automatically to stock `browser_use.Agent` and compiles a reusable skill from the successful run for next time.

### 5. CLI & Stats

```bash
compass run "What is the #1 story title right now?" --url https://lobste.rs/
compass stats
compass skills
```

---

## Add Compass as an MCP Server (model-free by default)

`compass-mcp` lets any MCP-capable agent open pages, save reusable site skills to local SQLite (`~/.compass/compass.db`), and replay them live with zero extra LLM keys.

### Claude Code

```bash
claude mcp add compass -- compass-mcp
```

### Cursor (`.cursor/mcp.json`)

```json
{
  "mcpServers": {
    "compass": {
      "command": "compass-mcp"
    }
  }
}
```

### Codex (`~/.codex/config.toml`)

```toml
[mcp_servers.compass]
command = "compass-mcp"
```

### Grok Bot / Streamable HTTP clients

```bash
COMPASS_MCP_TOKEN="choose-a-secret-token" compass-mcp --http --host 127.0.0.1 --port 8765
```

Connect to `http://127.0.0.1:8765/mcp` with `Authorization: Bearer <token>`. Add `--enable-llm` if you also want the MCP server to expose the autonomous `compass_run` tool (requires `OPENAI_API_KEY`).

---

## How it works

1. **Safety first (read-only by default):** Requests or URLs involving purchases, payments, bookings, or checkouts return `approval_required` before opening pages or calling fallback.
2. **Exact repeat ($0, 0 model calls):** Runs the saved Python skill live in an isolated worker process (`progworker`), verifies the fresh answer against live page evidence, and works even when page content changes.
3. **Reworded & sibling router (1 cheap call):** Ranks learned skills for the site from local SQLite, binds changed parameters via a strict-schema router, runs live, and checks live-page grounding + entity presence + one-way fingerprint anti-leak checks.
4. **Single cold solver + lightweight auditor:** On a new site or workflow, one solver writes a parameterised `solve(web, params)` skill, verifies it live, audits the evidence, and saves the method (never the answer) to SQLite.
5. **Automatic Browser Use fallback + learning:** Whenever Compass is unsure, it falls back to stock `browser_use.Agent` and compiles a live-verified parameterised skill from the completed visit.

---

## Local Storage

All skills and anonymized run stats live locally in `~/.compass/compass.db` (override with `COMPASS_DB=/path/to/db.sqlite`). No hosted backend, no answer caching, no telemetry leaves your machine.
