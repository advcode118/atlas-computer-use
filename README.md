# Compass

<!-- mcp-name: io.github.advcode118/compass-browser -->

**Compass lets your AI agent do tasks and look things up on websites, and only has to work them out once.**

The first time, a model works out each step: what to click, what to type, where the answer is. Compass saves the steps that worked. Next time, even for a different item, it repeats them in a real browser and checks each one, with no model if they still fit. If something has changed, the model takes over from that point.

- **Do things:** click, type, choose from lists, tick boxes, hover, scroll, drag and drop, upload a file, switch tabs, answer pop-ups and work inside frames. It stops before sending anything unless you approve.
- **Look things up:** find a short fact on a public page, read fresh from the live page every time.

**On the same job again, it's 3.6 times faster than Browser Use:** 5.4 against 19.6 seconds, over 89 everyday tasks repeated word for word with the Python version. Over all repeats, with other items, other wording and hard tasks, it's 2.1 times faster. [How we measured](#results).

[See real recordings of it working](https://compass-browser.vercel.app/#demo).

There are two ways to use it:

| | Needs | Works with |
|---|---|---|
| **MCP server** | No API key. Your agent does the thinking. | Claude Code, Cursor, Codex, VS Code, Claude Desktop, Antigravity, Devin and other MCP clients |
| **Python package** | An OpenAI key | Your own scripts, the command line, or as a replacement for Browser Use's `Agent` |

## Results

### Tasks

477 paired browser tasks (calculators, searches, lists, reference pages) on 95 websites Compass hadn't been tuned on, against Browser Use 1.0.12 with the same model. These are our last eight sets with both tools (19, 20, 21, 23, 24, 25, 26 and 27), together. The tasks, answers and targets of each were fixed before its only run. Compass changed between sets, so they don't all measure the same version.

| | Compass | Browser Use |
|---|---:|---:|
| Right answers, read by hand | 451 of 477 | 474 of 477 |
| Wrong answers | 12 | 0 |
| No answer | 14 | 3 |
| Average time, first time (95) | 14.7s | 20.2s |
| Average time, same everyday task again, word for word (89) | 5.4s | 19.6s |
| Average time, second time on (382) | 9.5s | 19.7s |
| Average time, repeats finished on saved steps alone (137 of the 382) | 3.6s | 18.8s |
| 90th percentile time, everything | 20.2s | 30.8s |
| Cost of 100, first time | $1.99 | $2.74 |
| Cost of 100, second time on | $1.00 | $2.95 |

**The same job again** was 3.6 times faster on everyday tasks. Of those 89, 83 ran with no model; Compass got 87 right, none wrong and gave no answer to 2, and Browser Use got all 89. That is every task repeated word for word in these sets, except the 5 from the half of set 27 that was written to be hard. With those 5 it is 3.1 times. Counting only hard ones, those 5 and 8 from the separate test below, it is 1.7 times. We split the results this way after the runs, so it wasn't a target set beforehand.

Over all repeats, where most have another item or other words, repeats were 2.1 times faster and 2.96 times cheaper. Our targets are 3 times faster, 3 times cheaper and at least 95% as many right answers. Set 19 met them all. The later sets have more tasks in other words, which is closer to real use, and each missed at least one or passed only as marked by the program. Set 24 had the most wrong answers, three. The newest, set 27, is the worst: half its tasks are hard ones, and **repeats were no faster than Browser Use** (21.2 against 20.9 seconds) and 1.5 times cheaper. It had no wrong answer, but Compass gave up on 3 of 46. Together the sets miss the first target clearly (2.1 times) and the second just (2.96 times). 451 against 474 right answers is 95.1%, just over 95%. A spending cap stopped Browser Use after 42 of 60 tasks in set 24 and Compass after 46 of 50 in set 27, so only those count.

**Harder tasks.** In a separate test of 40 tasks that each take at least six steps on 8 other websites, Compass got 35 right and Browser Use 40. Repeats were only 1.4 times faster and 1.6 times cheaper. All five wrong ones asked for a difference between two values: Compass found both and didn't do the sum. It does now, but it is still no faster: on the 21 hard tasks of set 27 it took 37.9 seconds and Browser Use 32.8. If your tasks take many steps and rarely repeat word for word, Compass saves you little today. [Details](benchmarks/actions_v1/RESULTS.md#hard-set-1-35-of-40-right-against-40-and-repeats-14x-faster-so-it-failed).

**What went wrong.** All twelve wrong answers were on repeats, with no warning. The saved steps ran, but the answer was read from the wrong place: another room's price, another state's symbol, another year's interest, a filter menu, another person with the same surname, another match of the same season, or a job title in place of the name beside it. We fixed each cause after its run, and all the fixes are in 1.3.0. Ten of the fourteen without an answer were on two websites that asked for a human check. In one Compass did not find a measurement that was on the page, and in three it ran out of turns on a long task. Compass never works round a human check: it stops and says so. Browser Use did all fourteen, those ten with an ordinary browser setup, so this is a real gap in Compass and not only the sites' doing ([more](benchmarks/actions_v1/RESULTS.md#the-ten-tasks-without-an-answer)).

**What favours Compass here:**

- It ran the model at low effort. Browser Use ran at its default, medium.
- It keeps its browser open between tasks. Browser Use started a new one for each, about 2 seconds a task. Without that, repeats would be about 1.9 times faster, and the same everyday task again 3.3 times.

**How we marked.** The program that marks answers refuses some right ones, mostly for being long, so we read every answer it called wrong: 78 of Browser Use's and 6 of ours were right. In the 18 earlier sets (1,087 tasks), read the same way, Compass got 1,046 right and 10 wrong, and Browser Use 1,040 right and 2 wrong. [Tasks, rules and every result](benchmarks/actions_v1/RESULTS.md).

### In an agent, through the MCP server

Four tests of 60 tasks each on websites new to Compass's agent tools, against Playwright MCP, with the same agent and model. Compass got more right (236 against 227 of 240), but **cost 1.4 to 1.7 times as much**, and in the last two tests it took 1.3 times as long. In the last test, 17 of 48 repeats used saved steps at the first call, because tasks come back in other words. [Set 1](benchmarks/agent_v1/RESULTS_blind1.md), [set 2](benchmarks/agent_v1/RESULTS_blind2.md), [set 3](benchmarks/agent_v1/RESULTS_blind3.md), [set 4](benchmarks/agent_v1/RESULTS_blind4.md).

### Lookups

400 paired lookups on 20 websites Compass hadn't been tuned on, against Browser Use 1.0.12 with the same model (Compass at low effort, Browser Use at its default, medium). The questions, marking and targets were fixed before the first run.

| | Compass | Browser Use |
|---|---:|---:|
| Right answers | 400 of 400 | 400 of 400 |
| Average time, first question on a site (40) | 8.8s | 8.2s |
| Average time, second time on (360) | 2.9s | 9.3s |
| Average time on a saved route alone (300 of the 400) | 1.5s | 9.2s |
| 90th percentile time, everything | 7.1s | 14.2s |
| Cost of 100, first question on a site | $1.81 | $1.03 |
| Cost of 100, second time on | $0.45 | $1.03 |

It pays off when you come back to a site with similar questions; the first one is no faster and costs more. Compass saves the route after it has answered, typically in another 7 seconds. The test waited for that before the next question and counted its cost. These costs miss a charge OpenAI adds for saving prompts, so both tools really cost a bit more: about 20% for a Compass call and 13% for a Browser Use one. All these numbers are for the Python version.

This was the fourth test of this kind. The first was stopped early when it went badly, the second passed on easier questions, and the third missed our speed target (1.4 times faster after the first question, against a target of 3). This one reached 3.2. [Tasks, rules and every result](benchmarks/blind_v4).

## Add it to your agent

**The easy way:** paste this into Claude Code, Cursor, Codex or any agent that can run commands. It [installs Compass, checks it works](https://compass-browser.vercel.app/install.md) and tells you what to do next.

```text
Install Compass for me by following https://compass-browser.vercel.app/install.md
```

**One click**, once you've done steps 1 and 2 below: [add to Cursor](https://cursor.com/install-mcp?name=compass&config=eyJ0eXBlIjoic3RkaW8iLCJjb21tYW5kIjoidXZ4IiwiYXJncyI6WyItLWZyb20iLCJodHRwczovL2dpdGh1Yi5jb20vYWR2Y29kZTExOC9hdGxhcy1jb21wdXRlci11c2UvcmVsZWFzZXMvZG93bmxvYWQvdjEuMy4wL2NvbXBhc3NfYnJvd3Nlci0xLjMuMC1weTMtbm9uZS1hbnkud2hsIiwiY29tcGFzcy1icm93c2VyIl19) or [add to VS Code](https://vscode.dev/redirect?url=vscode%3Amcp%2Finstall%3F%257B%2522name%2522%253A%2522compass%2522%252C%2522type%2522%253A%2522stdio%2522%252C%2522command%2522%253A%2522uvx%2522%252C%2522args%2522%253A%255B%2522--from%2522%252C%2522https%253A%252F%252Fgithub.com%252Fadvcode118%252Fatlas-computer-use%252Freleases%252Fdownload%252Fv1.3.0%252Fcompass_browser-1.3.0-py3-none-any.whl%2522%252C%2522compass-browser%2522%255D%257D).

**By hand:**

1. [Install uv](https://docs.astral.sh/uv/getting-started/installation/) if you don't have it.

2. Download Compass once. A slow first download can make an agent give up waiting.

   ```bash
   uvx --from https://github.com/advcode118/atlas-computer-use/releases/download/v1.3.0/compass_browser-1.3.0-py3-none-any.whl compass-browser --help
   ```

3. Add it to your agent.

   **Claude Code**

   ```bash
   claude mcp add compass --scope user -- uvx --from https://github.com/advcode118/atlas-computer-use/releases/download/v1.3.0/compass_browser-1.3.0-py3-none-any.whl compass-browser
   ```

   **Cursor** (`~/.cursor/mcp.json`), **Claude Desktop** and most other clients. VS Code uses `"servers"` instead of `"mcpServers"`.

   ```json
   {
     "mcpServers": {
       "compass": {
         "command": "uvx",
         "args": [
           "--from",
           "https://github.com/advcode118/atlas-computer-use/releases/download/v1.3.0/compass_browser-1.3.0-py3-none-any.whl",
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
   args = ["--from", "https://github.com/advcode118/atlas-computer-use/releases/download/v1.3.0/compass_browser-1.3.0-py3-none-any.whl", "compass-browser"]
   startup_timeout_sec = 60
   ```

4. Check it: `uv run https://compass-browser.vercel.app/check.py` finds a browser (downloading Chromium if you have none), starts Compass and reads one page.

5. Restart your agent and ask: *Use Compass to find the latest version of the serde crate on lib.rs.* Then ask about `tokio`, and it follows the saved route. Or give it a task: *Use Compass to log in to saucedemo.com as standard_user with password secret_sauce, add the backpack to the cart and tell me its price. You can submit the login and add to the cart.*

Compass uses its own Chromium, or Chrome or Edge if you have them. If you have none of these, run `uvx playwright install chromium`.

**Anything else, over HTTP:** add `--http --port 8765 --token choose-a-secret` to the `uvx` command in step 2 (in place of `--help`), then connect to `http://127.0.0.1:8765/mcp` with the header `Authorization: Bearer choose-a-secret`. Add `--enable-llm` to also expose `compass_run` and `compass_act`, which need `OPENAI_API_KEY`.

## Use it from Python

You need Python 3.11 or newer.

```bash
pip install "compass-browser[all] @ https://github.com/advcode118/atlas-computer-use/releases/download/v1.3.0/compass_browser-1.3.0-py3-none-any.whl"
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

**Cheaper open models:** `Compass(model="deepseek-ai/DeepSeek-V4.1-Flash-1214")`, or `--model` on the command line, uses an open model served by [Nebius](https://tokenfactory.nebius.com/) with the key in `NEBIUS_API_KEY`. On 106 of our own test tasks that one cost about a third as much as the default model and got 95 right, against 101. Every result above is from the default model.

### Replace Browser Use's `Agent`

Change one import:

```python
import asyncio
from browser_use import ChatOpenAI
from compass import CompassAgent as Agent  # was: from browser_use import Agent

async def main():
    agent = Agent(
        task="On https://pypi.org/, what is the latest version of requests?",
        llm=ChatOpenAI(model="gpt-6.2-sol"),
    )
    history = await agent.run()
    print(history.final_result())

asyncio.run(main())
```

### Command line

```bash
compass run "What is the latest version of requests?" --url https://pypi.org/
compass act "Search for Claw Hammer and tell me its price" --url https://practicesoftwaretesting.com/
compass act "Search for {tool} and tell me its price" --each "Claw Hammer" --each "Bolt Cutters" --url https://practicesoftwaretesting.com/
compass watch "Search for Claw Hammer and tell me its price" --url https://practicesoftwaretesting.com/ --every 1h
compass stats
compass skills
```

## Do things on a site (`compass.act`)

`act` carries out a task in the browser, then tells you what the page shows at the end. It can click, type, pick from lists, tick boxes, press keys, hover to open menus, scroll (including pages that load more as you scroll), go back, follow links that open a new tab and switch or close tabs, accept alerts and confirms (and read what they say), work inside frames, upload a file named in the task, and drag and drop. It saves the steps it took, with a check for each one: the page must be where the step was recorded, the target must be exactly one element, and the step must visibly change the page as it did before. On a repeat it follows the steps with no model calls. If a check fails, the model carries on from that page and Compass saves the new way (or, when the same steps lead somewhere else, as with a wrong password, saves both and tells them apart by what the page shows).

```python
from compass import Compass

compass = Compass()
r = compass.act("On https://www.saucedemo.com/ log in as standard_user with password secret_sauce "
                "and tell me the name of the first product", "https://www.saucedemo.com/")
print(r.answer, r.source, r.model_calls)
print(r.metadata["trace"])  # every step: what it targeted, what the check saw, how long it took
```

> **Compass refuses to buy, post, book or delete anything if your app can't ask you first.** Over MCP, it puts the question to you itself, which needs an app that supports MCP elicitation. Claude Code does. This is new in 1.3.0; before, your agent passed on your yes. See [Be asked before anything final](#be-asked-before-anything-final) for the `--trust-agent-confirm` setting and what it risks.

- **Nothing is sent without your say-so.** A step that would send a form (a POST, a checkout, a booking) stops with `approval_required` unless you pass `commit_approved=True` or a `confirm` function (below). Browser Use can't be held to that, so `act` only falls back to it when you approve everything. Once something has been sent, Compass never starts again elsewhere, so nothing is sent twice.
- **Passwords are never stored.** A saved route keeps where a password goes, not the password: it must come from the task each time, or be read again from the page when the page itself shows it (demo accounts). Traces show `(secret)`, also where a site puts the password in an address.
- **Every run leaves a trace** that places a failure: the first step, the middle, the last few steps after most of the work was done, a misreading of the task, or the site (down, or asking for a human check). Pass `trace_dir=` or set `COMPASS_TRACE_DIR` to keep them.
- **From an MCP client, with no API key:** your agent drives with `act_start`, `act_step` and `act_done`. Compass records and checks every step, and the next such task replays from `act_start` with no model at all. With `--enable-llm` there is also `compass_act`, where Compass's own model drives (it needs an OpenAI key).

### Lists, many things at once, files and your own browser

*New in 1.3.0.*

```python
url = "https://books.toscrape.com/"

# A list, or several facts, comes back as data. It reads on through every page of the list.
r = compass.act("Open the Mystery category and list the title and price of all the books", url)
r.metadata["data"]          # [{"title": "Sharp Objects", "price": "£47.82"}, ...]

# Chosen from the whole list in code, so a repeat, or another limit, needs no model
compass.act("Open the Mystery category and tell me how many of its books cost less than £20", url)

# The same task for many things: the first finds the way, the others follow it side by side
rows = compass.act_each("Open the {category} category and tell me the title of its first book", ["Travel", "Poetry", "Classics"], url)
[(r.metadata["thing"], r.answer) for r in rows]
```

- **Lists:** by number or date it can pick the lowest, the highest, all under or over a limit, or count them. When it isn't certain what a column means (two currencies, `03/04/2024`), it says so and doesn't guess.
- **Changes:** `compass watch` (or `for r in compass.watch(...)`) looks again every so often and tells you when the answer changes. It never sends a form, looks a second time 45 seconds later before it tells you, and costs nothing while the saved steps work. If the number or the currency is suddenly gone ("Loading...", "Sold out" where a price stood), it doesn't call that a change: it stops after three such looks and tells you what the page says. `--until-change` ends at the first change, `--max-usd` stops it once the looks have cost that much.
- **Many things:** `act_each` only reads. It never sends or buys, whatever you approve.
- **Several pages:** "which is cheaper, A or B" is noted page by page and shown with a line from each.
- **Files:** `download_dir="..."` keeps what a task downloads. `picture="page.png"` saves the page that shows the answer.
- **Browser:** `Compass(browser="chrome")` or `"msedge"` uses yours, and the address of a running one connects to it. `headless=False` shows it. `BrowserChoice` sets language, time zone and location.
- **Sign-in box of the browser itself:** put it in the address (`https://name:password@host/`). It is sent to that site only, and never saved or shown to a model.
- **Dates and stays:** calendars, separate day, month and year boxes, and check-in with check-out. "Tomorrow" is worked out on every run.
- **Drop-downs the page draws itself,** long ones and ones that search as you type.
- **Tables:** a saved lookup works for another row, another column, or the same row under another year's heading.
- **A site that is down or limits requests** is named as that. The saved route isn't blamed for it.
- **A wrong route:** `compass forget <id>` deletes it (`compass skills` lists them).

Agents get the same: tables and `pick` in `act_done`, `act_forget`, and `resume` in `act_step` to let a saved route go on after the one step it couldn't do. A `see` step shows the agent a picture of the page, or of a part of it, for what no words on the page say: a map, a chart, a drawing. If some images could not be loaded any more, it says so. While an agent stays on a page it is only told what changed on it.

An agent names the values of a task when it starts (`values={"from": "miles", "amount": "12"}`), so the next task finds the saved route by those values, whatever words it is in. If a saved route fits but may answer a slightly different question, Compass does its steps and shows the agent the page they lead to, without claiming an answer. If several fit, it gets the list and nothing is opened.

Asked about several things ("the resolution of 7K00, 5T4O and 3NIR"), an agent starts with the first and puts the others in `others`. The call that finishes the first one does all the others by the same steps, side by side, and checks each on its own page. It only reads for them, whatever you approved. If the steps don't work for one of them, that one comes back open with what its page says, and no answer.

### New tasks start from steps it already knows

When a new task on the same site is like a saved one, one small model call says which of the saved steps change: another search word, another filter, another date. Compass does the steps, and the model only looks where something has to be chosen, and reads the result. The whole task is then saved as a route of its own. For example, after "which cheese has the most calcium", the task "which bread has the most iron" needs no new search for the way.

- If a step no longer fits the page, or something else comes first, the model carries on from there.
- Steps that buy, post, send or delete are never done this way: the model does those itself, with the usual approval.
- From an MCP client, `act_start` lists `saved_pieces`: saved routes taken apart where the page changes. Your agent picks them, with no model in Compass.

### Be asked before anything final

Pass `confirm` to let ordinary sends through (signing in, adding to a cart) and be asked before each step that commits to something: buying, paying, posting, sending a message, deleting, booking, subscribing.

```python
def confirm(step):
    print(step["action"], step["control"], "on", step["page"], "-", step["why"])
    return input("Go ahead? [y/N] ") == "y"

compass.act("Post the note 'Back at 3' and tell me what it says was posted", "https://example.com/notes", confirm=confirm)
```

- Only `True` lets the step happen. A saved route that commits to something is asked about once, before the browser opens.
- **From an MCP client, Compass asks you itself**, in the app you're using, and shows what would be sent. Your agent can't answer for you. This needs an app that supports MCP elicitation. In one that doesn't, the step isn't done, unless you add `--trust-agent-confirm` to Compass's arguments. Then your agent passes on your yes with `confirmed=true`, and Compass takes its word for it.
- A yes covers exactly what you were shown, once. If the form changes before the step is done, you're asked again.
- `compass act ... --allow-sends` asks in the terminal. `--yes` approves those steps too.
- Compass tells these steps apart by the button's name, the dialog or form around it, and the request it sends. It reads English. A button that says nothing about what it does, and sends a request that says nothing either, counts as an ordinary send. Leave sends unapproved where a mistake would be costly.

### Use your own account

Sign in once, yourself, in a real browser window:

```bash
compass login https://example.com/login --as work
```

Then name that session in `act`, and the run starts signed in:

```python
compass.act("Tell me the number of my latest invoice", "https://example.com/invoices", session="work")
```

From an MCP client, pass `session` to `act_start`. `compass sessions` lists what is saved and `compass logout <address> --as work` deletes it.

- **Compass never sees your password.** It keeps the site's cookies and storage in `~/.compass/sessions` on your machine, and nothing from other sites you signed in through. Anyone who can read that file can use the account, so treat it like a password.
- **The model reads the pages it works on.** On a first visit the text of your signed-in page goes to the model you use, as with any page.
- **Signed-in runs stay in Compass.** They never fall back to Browser Use, and steps can't open an address on another site. Sending still needs your approval.
- **Routes are kept per session**, apart from those learned signed out.
- When the site signs you out, the run stops with `signed_out` and you sign in again. This is noticed when the site redirects to a sign-in page. Sites that keep the sign-in only in `sessionStorage`, or tie it to one browser, can't be reused this way, and some sign-in pages refuse automated browsers.
- A server started with `--http` ignores saved sessions unless you add `--allow-sessions`.

Repeating a task with other values doesn't always skip the model. If a saved step doesn't fit the new values, such as a page where only the price sits next to each "Add to cart" button, the model takes over from that step. Saved steps replay for other values only if every value steers a step.

## When to leave it off

- **You'll only do it once.** The first time on a site is no faster, and can cost more.
- **A question that needs your own login.** `run` opens a clean browser with none of your accounts. Use `act` with a [saved session](#use-your-own-account), or give it a user name and password in the task.
- **You want a purchase, payment or booking.** `run` refuses them; `act` stops before sending anything unless you approve it.
- **The site blocks bots.** Compass doesn't try to get past "verify you're human" pages.

## How lookups work

1. **Purchases, payments and bookings are refused** before any page opens (`approval_required`).
2. **Exact repeat:** the saved route runs live in a separate process and the answer is checked against the page. No model calls.
3. **Similar question:** one cheap model call picks the route and fills in the new item, then the same checks run.
4. **New site or question type:** Compass opens the likely page and reads the answer, which must be on the page along with the text around it. You get the answer, then Compass writes a reusable route in the background and saves it only if running it gives the same answer.
5. **Not sure:** Browser Use takes over, and Compass tries to learn a route from its run.

With the MCP server, your agent does lookups the same way as tasks: `act_start`, then `act_step` if the page shown isn't enough, then `act_done`. *(New in 1.3.0.)* The older lookup tools, where the agent writes the route itself (`find_skill`, `save_skill`, `run_skill`, `session_open` and five more), are only there when the server is started with `--lookup-tools`.

## What it stores

In `~/.compass/`:

- **Lookups:** routes, page addresses, page titles, and the names of links and headings. Never the answer.
- **Tasks:** the steps, and short pieces of page text used to check them, which can include the last result. Never passwords.
- **Saved sign-ins**, only if you make one with `compass login`: that site's cookies and storage, in `~/.compass/sessions`.

Delete that folder to forget everything, or set `COMPASS_DB` to keep it elsewhere. Compass has no server and sends nothing to us. The Browser Use fallback sends anonymous usage data to Browser Use unless you set `ANONYMIZED_TELEMETRY=false`.

## Work on Compass

```bash
git clone https://github.com/advcode118/atlas-computer-use
cd atlas-computer-use
pip install -e ".[all,dev]"
playwright install chromium
pytest -q -n 3
```

`web/` holds the website, including the install instructions for agents in `web/public/`. Build it with `python web/build.py`, then deploy `web/dist/`.

If Compass is useful to you, a star helps other people find it.

## Licence

Compass is [MIT licensed](LICENSE).
