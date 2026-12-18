# Compass

<!-- mcp-name: io.github.advcode118/compass-browser -->

**Compass remembers the way around websites, so your AI agent doesn't have to find it again.**

The first time an agent looks something up on a site, Compass saves the route: which page to open and where the answer sits on it. Next time, even for a different item, it follows that route and reads the answer fresh from the live page. It never saves the answer itself.

There are two ways to use it:

| | Needs | Works with |
|---|---|---|
| **MCP server** | No API key. Your agent does the thinking. | Claude Code, Cursor, Codex, VS Code, Claude Desktop, Antigravity, Devin and other MCP clients |
| **Python package** | An OpenAI key | Your own scripts, the command line, or as a replacement for Browser Use's `Agent` |

## Results

400 paired lookups on 20 websites Compass hadn't been tuned on, against Browser Use 1.0.12 with the same model. The questions, marking and targets were fixed before the first run.

| | Compass | Browser Use |
|---|---:|---:|
| Right answers | 400 of 400 | 400 of 400 |
| Average time on a saved route (300 lookups) | 1.5s | 9.2s |
| Average time, all but the first question on each site (360) | 2.9s | 9.3s |
| Average time, everything | 3.5s | 9.2s |
| Average time, first question on a site (40) | 8.8s | 8.2s |
| Cost, everything | $2.35 | $4.13 |

It pays off when you come back to a site with similar questions; the first one is no faster and costs more. Compass saves the route after it has answered, typically in another 7 seconds. The test waited for that before the next question and counted its cost. These numbers are for the Python version.

This was the fourth test of this kind. The first was stopped early when it went badly, the second passed on easier questions, and the third missed our speed target (1.4 times faster after the first question, against a target of 3). This one reached 3.2. [Tasks, rules and every result](benchmarks/blind_v4).

## Add it to your agent

**The easy way:** paste this into Claude Code, Cursor, Codex or any agent that can run commands. It [installs Compass, checks it works](https://compass-browser.vercel.app/install.md) and tells you what to do next.

```text
Install Compass for me by following https://compass-browser.vercel.app/install.md
```

**One click**, once you've done steps 1 and 2 below: [add to Cursor](https://cursor.com/install-mcp?name=compass&config=eyJ0eXBlIjoic3RkaW8iLCJjb21tYW5kIjoidXZ4IiwiYXJncyI6WyItLWZyb20iLCJodHRwczovL2dpdGh1Yi5jb20vYWR2Y29kZTExOC9hdGxhcy1jb21wdXRlci11c2UvcmVsZWFzZXMvZG93bmxvYWQvdjEuMS4wL2NvbXBhc3NfYnJvd3Nlci0xLjEuMC1weTMtbm9uZS1hbnkud2hsIiwiY29tcGFzcy1icm93c2VyIl19) or [add to VS Code](https://vscode.dev/redirect?url=vscode%3Amcp%2Finstall%3F%257B%2522name%2522%253A%2522compass%2522%252C%2522type%2522%253A%2522stdio%2522%252C%2522command%2522%253A%2522uvx%2522%252C%2522args%2522%253A%255B%2522--from%2522%252C%2522https%253A%252F%252Fgithub.com%252Fadvcode118%252Fatlas-computer-use%252Freleases%252Fdownload%252Fv1.1.0%252Fcompass_browser-1.1.0-py3-none-any.whl%2522%252C%2522compass-browser%2522%255D%257D).

**By hand:**

1. [Install uv](https://docs.astral.sh/uv/getting-started/installation/) if you don't have it.

2. Download Compass once. A slow first download can make an agent give up waiting.

   ```bash
   uvx --from https://github.com/advcode118/atlas-computer-use/releases/download/v1.1.0/compass_browser-1.1.0-py3-none-any.whl compass-browser --help
   ```

3. Add it to your agent.

   **Claude Code**

   ```bash
   claude mcp add compass --scope user -- uvx --from https://github.com/advcode118/atlas-computer-use/releases/download/v1.1.0/compass_browser-1.1.0-py3-none-any.whl compass-browser
   ```

   **Cursor** (`~/.cursor/mcp.json`), **Claude Desktop** and most other clients. VS Code uses `"servers"` instead of `"mcpServers"`.

   ```json
   {
     "mcpServers": {
       "compass": {
         "command": "uvx",
         "args": [
           "--from",
           "https://github.com/advcode118/atlas-computer-use/releases/download/v1.1.0/compass_browser-1.1.0-py3-none-any.whl",
           "compass-browser"
         ]
       }
     }
   }
   ```

   **Codex** (`~/.codex/config.toml`)

   ```toml
   [mcp_servers.compass]
   command = "uvx"
   args = ["--from", "https://github.com/advcode118/atlas-computer-use/releases/download/v1.1.0/compass_browser-1.1.0-py3-none-any.whl", "compass-browser"]
   startup_timeout_sec = 60
   ```

4. Check it: `uv run https://compass-browser.vercel.app/check.py` finds a browser (downloading Chromium if you have none), starts Compass and reads one page.

5. Restart your agent and ask: *Use Compass to find the latest version of the serde crate on lib.rs.* Then ask about `tokio`, and it follows the saved route.

Compass uses its own Chromium, or Chrome or Edge if you have them. If you have none of these, run `uvx playwright install chromium`.

**Anything else, over HTTP:** add `--http --port 8765 --token choose-a-secret` to the `uvx` command in step 2 (in place of `--help`), then connect to `http://127.0.0.1:8765/mcp` with the header `Authorization: Bearer choose-a-secret`. Add `--enable-llm` to also expose `compass_run` and `compass_act`, which need `OPENAI_API_KEY`.

## Use it from Python

You need Python 3.11 or newer.

```bash
pip install "compass-browser[all] @ https://github.com/advcode118/atlas-computer-use/releases/download/v1.1.0/compass_browser-1.1.0-py3-none-any.whl"
playwright install chromium
export OPENAI_API_KEY="your-key"   # PowerShell: $env:OPENAI_API_KEY="your-key"
```

```python
from compass import Compass

compass = Compass()
first = compass.run("What is the latest version of requests?", "https://pypi.org/")
print(first.answer, first.evidence[0].url)

compass.wait_learning()  # you have the answer; this lets it finish saving the route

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

## Do things on a site (`compass.act`, new; ships in 1.1.1)

`act` carries out a task in the browser, then tells you what the page shows at the end. It can click, type, pick from lists, tick boxes, press keys, hover to open menus, scroll (including pages that load more as you scroll), go back, follow links that open a new tab and switch or close tabs, accept alerts and confirms (and read what they say), work inside frames, upload a file named in the task, and drag and drop. It saves the steps it took, with a check for each one: the page must be where the step was recorded, the target must be exactly one element, and the step must visibly change the page as it did before. On a repeat it follows the steps with no model calls. If a check fails, the model carries on from that page and Compass saves the new way (or, when the same steps lead somewhere else, as with a wrong password, saves both and tells them apart by what the page shows).

```python
from compass import Compass

compass = Compass()
r = compass.act("On https://www.saucedemo.com/ log in as standard_user with password secret_sauce "
                "and tell me the name of the first product", "https://www.saucedemo.com/")
print(r.answer, r.source, r.model_calls)
print(r.metadata["trace"])  # every step: what it targeted, what the check saw, how long it took
```

- **Nothing is sent without your say-so.** A step that would send a form (a POST, a checkout, a booking) stops with `approval_required` unless you pass `commit_approved=True`. Once something has been sent, Compass never starts again elsewhere, so nothing is sent twice.
- **Passwords are never stored.** A saved route keeps where a password goes, not the password: it must come from the task each time, or be read again from the page when the page itself shows it (demo accounts). Traces show `(secret)`, also where a site puts the password in an address.
- **Every run leaves a trace** that places a failure: the first step, the middle, the last few steps after most of the work was done, a misreading of the task, or the site (down, or asking for a human check). Pass `trace_dir=` or set `COMPASS_TRACE_DIR` to keep them.
- **From an MCP client, with no API key:** your agent drives with `act_start`, `act_step` and `act_done`. Compass records and checks every step, and the next such task replays from `act_start` with no model at all. With `--enable-llm` there is also `compass_act`, where Compass's own model drives (it needs an OpenAI key).

**Results.** Six pre-registered blind sets of action tasks on 20 sites neither arm had seen (logins with right and wrong passwords, carts, filters, searches, forms, a calculator), 128 paired runs against Browser Use 1.0.12 with the same model:

| | Compass | Browser Use |
|---|---:|---:|
| Right answers | 126 of 128 | 126 of 128 |
| Wrong answers | 2 (third set, since fixed) | 0 (2 unsure: its browser could not open the site) |
| Average time, first task on a site (32) | 12.7s | 18.9s |
| Average time, repeats (96) | 8.8s | 18.7s |
| Cost, everything | $0.77 | $1.72 |

Our target was repeats at least 3 times faster. Only the third set reached it (4.4x); across all six, repeats were 2.1 times faster and 2.9 times cheaper. Exactly repeated tasks run on the saved steps in 2 to 10 seconds. A task of the same shape with other values (another product, another user) on a site seen once often meets something the saved steps did not cover, such as a product named in its address or a filter that listens for key presses. It then falls back to the model from that step. Each set found new cases of this kind; we fixed them and tested the fixes on the next set, never by rerunning one. The third set's two wrong answers came from a route replayed for another product although the product name steered none of its steps. A route now replays for other values only if every value steers a step, and the next three sets gave no wrong answers. [Tasks, rules and every result](benchmarks/actions_v1/RESULTS.md).

## When to leave it off

- **You'll only ask once.** The first question on a site is no faster, and costs more.
- **The site needs your own login.** Compass opens a clean browser with none of your accounts. `act` can sign in with a user name and password given in the task.
- **You want a purchase, payment or booking.** `run` refuses them; `act` stops before sending anything unless you pass `commit_approved=True`.
- **The site blocks bots.** Compass doesn't try to get past "verify you're human" pages.

## How it works

1. **Purchases, payments and bookings are refused** before any page opens (`approval_required`).
2. **Exact repeat:** the saved route runs live in a separate process and the answer is checked against the page. No model calls.
3. **Similar question:** one cheap model call picks the route and fills in the new item, then the same checks run.
4. **New site or question type:** Compass opens the likely page and reads the answer, which must be on the page along with the text around it. You get the answer, then Compass writes a reusable route in the background and saves it only if running it gives the same answer.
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

`web/` holds the website, including the install instructions for agents in `web/public/`. Build it with `python web/build.py`, then deploy `web/dist/`.

If Compass is useful to you, a star helps other people find it.

## Licence

Compass is [MIT licensed](LICENSE). The one exception is the `spider/` folder, a separate project under [AGPL-3.0](spider/LICENSE). It is not part of the Compass package.
