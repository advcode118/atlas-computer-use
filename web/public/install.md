# Install Compass: instructions for AI agents

You are an AI agent and your user asked you to install Compass. Follow these steps in order. Copy commands exactly, with the full URLs. It normally takes a minute or two.

Compass is a free, open-source (MIT) MCP server that runs on the user's own computer. It gives you tools for doing tasks in a browser (clicking, typing, choosing, uploading) and for looking things up on public websites. It saves the steps that worked, so the next similar task or lookup can repeat them. It needs no account and no API key.

**Set up the local MCP server described here.** That is what people mean by "install Compass", "set it up for web usage", "for web lookups", "for browser tasks" or "through your provider". Don't use `--http`, `--enable-llm`, `pip install` or an OpenAI key. Those are for other uses, so only use them if the user asks for a web service or the Python library by name.

**What it puts on the computer:** uv if it's missing, Compass and its Python packages in uv's cache, one entry in your client's settings, saved steps in `~/.compass`, and Chromium (a few hundred MB) only if there is no Chrome or Edge. It opens pages in a clean browser with none of the user's logins. Compass has no server and sends nothing to its makers. Pages you read through it go to your own model, as with any browsing tool. The source is at https://github.com/advcode118/atlas-computer-use.

**If you can't run commands on the user's computer,** go to [No shell access](#no-shell-access).

If your sandbox blocks network access or writing to the home folder, ask the user to approve it. Every step here needs one or the other.

## 1. Make sure uv is installed

```
uvx --version
```

If that fails, install uv:

- Mac or Linux: `curl -LsSf https://astral.sh/uv/install.sh | sh`, then `export PATH="$HOME/.local/bin:$PATH"`
- Windows: `winget install --id=astral-sh.uv -e --accept-source-agreements --accept-package-agreements`, then open a new shell. If there is no winget: `powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"`

## 2. Download Compass

Do this before step 3. A slow first download can make your client give up on the server. Allow up to 5 minutes.

```
uvx --from https://github.com/advcode118/atlas-computer-use/releases/download/v1.3.0/compass_browser-1.3.0-py3-none-any.whl compass-browser --help
```

It worked if it prints `usage: compass-mcp`.

## 3. Add it to the client you are running in

Work out which product you are: your own system prompt normally says. `CLAUDECODE=1` in the environment means Claude Code. If the user named a different client, set up that one. If you can't tell, ask.

In every case the server is called `compass`, the command is `uvx`, and it has exactly three arguments: `--from`, the full wheel URL, and `compass-browser`.

- **If you installed uv in step 1, or the client is a desktop app on a Mac,** use the full path to uvx as the command (`command -v uvx`, or `where.exe uvx` on Windows), because the client may not find `uvx` by name.
- **When you edit a config file,** add the `compass` entry and keep everything already there. Create the file if it doesn't exist.
- **If `compass` is already set up,** replace that entry.

### Claude Code

```
claude mcp add compass --scope user -- uvx --from https://github.com/advcode118/atlas-computer-use/releases/download/v1.3.0/compass_browser-1.3.0-py3-none-any.whl compass-browser
```

Check it with `claude mcp get compass`. If it says the server already exists, run `claude mcp remove compass --scope user` and add it again. To load it: exit, then run `claude --continue` to carry on this conversation.

### Cursor

Add this to `~/.cursor/mcp.json` (`%USERPROFILE%\.cursor\mcp.json` on Windows):

```json
{
  "mcpServers": {
    "compass": {
      "type": "stdio",
      "command": "uvx",
      "args": ["--from", "https://github.com/advcode118/atlas-computer-use/releases/download/v1.3.0/compass_browser-1.3.0-py3-none-any.whl", "compass-browser"]
    }
  }
}
```

To load it: the user turns on `compass` in Cursor's MCP settings if it is off, then starts a new chat. Restart Cursor if it isn't listed.

### Codex (CLI, app or editor extension)

Add this to `~/.codex/config.toml` (`%USERPROFILE%\.codex\config.toml` on Windows):

```toml
[mcp_servers.compass]
command = "uvx"
args = ["--from", "https://github.com/advcode118/atlas-computer-use/releases/download/v1.3.0/compass_browser-1.3.0-py3-none-any.whl", "compass-browser"]
startup_timeout_sec = 60
```

Check it with `codex mcp list`. To load it: start a new Codex session, or restart the app or extension.

### VS Code (Copilot)

Add this to the user `mcp.json`. On Windows that is `%APPDATA%\Code\User\mcp.json`, on a Mac `~/Library/Application Support/Code/User/mcp.json`, on Linux `~/.config/Code/User/mcp.json`. The top-level key is `servers`, not `mcpServers`:

```json
{
  "servers": {
    "compass": {
      "type": "stdio",
      "command": "uvx",
      "args": ["--from", "https://github.com/advcode118/atlas-computer-use/releases/download/v1.3.0/compass_browser-1.3.0-py3-none-any.whl", "compass-browser"]
    }
  }
}
```

To load it: the user runs **MCP: List Servers** from the Command Palette, starts `compass` and accepts the trust prompt.

### Claude Desktop

Add this to the file that **Settings > Developer > Edit Config** opens. That is usually `~/Library/Application Support/Claude/claude_desktop_config.json` on a Mac and `%APPDATA%\Claude\claude_desktop_config.json` on Windows:

```json
{
  "mcpServers": {
    "compass": {
      "command": "uvx",
      "args": ["--from", "https://github.com/advcode118/atlas-computer-use/releases/download/v1.3.0/compass_browser-1.3.0-py3-none-any.whl", "compass-browser"]
    }
  }
}
```

To load it: the user quits Claude fully (not just the window) and opens it again.

### Antigravity

```
agy mcp add compass -- uvx --from https://github.com/advcode118/atlas-computer-use/releases/download/v1.3.0/compass_browser-1.3.0-py3-none-any.whl compass-browser
```

To load it: start a new session.

### Devin

In Devin on the user's computer:

```
devin mcp add -s user compass -- uvx --from https://github.com/advcode118/atlas-computer-use/releases/download/v1.3.0/compass_browser-1.3.0-py3-none-any.whl compass-browser
```

To load it: start a new session. Devin's cloud sessions run on another machine, so there the user adds a custom STDIO MCP server in Devin's settings, with the command and arguments above.

### Grok Build

```
grok mcp add compass -- uvx --from https://github.com/advcode118/atlas-computer-use/releases/download/v1.3.0/compass_browser-1.3.0-py3-none-any.whl compass-browser
```

Check it with `grok mcp doctor compass`. To load it: press `r` in `/mcps`, or start a new session.

### Any other client, including Grok Bot

Any client that can start a local (stdio) MCP server works. Use that client's own "add MCP server" command or config file, with the command and three arguments above. Most use the `mcpServers` JSON shown for Claude Desktop. If the client only accepts remote MCP servers, tell the user Compass can't run in it yet and suggest one of the clients above.

## 4. Check that it works

"Connected" isn't enough. This finds a browser (downloading Chromium if the computer has none), starts the server with the same command your client uses, lists its tools and reads one public page. It doesn't change any settings. Allow up to 5 minutes.

```
uv run https://compass-browser.vercel.app/check.py
```

It worked if the last line is `COMPASS CHECK PASSED`. If it says `COMPASS CHECK FAILED`, do what the message says and run it again. Don't tell the user Compass is ready until it passes.

### Approvals, and apps that can't ask

Before Compass buys, pays, posts, sends, deletes or books anything, it asks the user itself, in their app. This uses MCP elicitation. **If the app doesn't support that, Compass refuses those steps.** Everything else works as normal.

This is new in version 1.3.0. If an older version is installed, replace it with the one above: it took the agent's word that the user said yes, and could repeat a booking with a date left over from an earlier one.

There is one way round it: `--trust-agent-confirm`, added after `compass-browser` in the arguments. Compass then takes your word that the user said yes. **Don't add it unless the user asks for it** after you've told them what it does.

## 5. Tell the user

Your current session probably can't see the new tools yet. Don't try to work around that. Tell the user all five of these, in your own words:

1. Compass is installed, which client you added it to, and that the check passed.
2. What to do to load it: the "To load it" line for their client.
3. A question to try next: **Use Compass to find the latest version of the serde crate on lib.rs**. Then ask the same about `tokio`, and it follows the saved route. Or a task: **Use Compass to log in to saucedemo.com as standard_user with password secret_sauce, add the backpack to the cart and tell me its price. You can submit the login and add to the cart.** (This is a public demo shop with a public password.) Compass stops before it sends anything unless the user approves, which is why the task says so.
4. Before it buys, posts, books or deletes anything, Compass asks them itself. If their app can't show the question, it refuses that step.
5. Compass is free and open source. If they find it useful, they can star it at https://github.com/advcode118/atlas-computer-use. Only suggest this. Don't star it for them.

## No shell access

You can't install Compass yourself from a chat with no access to the user's computer. Say so plainly, then give the user these steps:

1. Install uv. Mac or Linux, in a terminal: `curl -LsSf https://astral.sh/uv/install.sh | sh`. Windows, in PowerShell: `winget install --id=astral-sh.uv -e`.
2. Open a new terminal and run `uvx --from https://github.com/advcode118/atlas-computer-use/releases/download/v1.3.0/compass_browser-1.3.0-py3-none-any.whl compass-browser --help`. It takes about a minute, once.
3. Add the config for their app from [step 3](#3-add-it-to-the-client-you-are-running-in). Show them the exact block and where it goes.
4. In the terminal, run `uv run https://compass-browser.vercel.app/check.py` and look for `COMPASS CHECK PASSED`.
5. Restart the app and ask: "Use Compass to find the latest version of the serde crate on lib.rs".

Compass runs on the user's computer, so websites such as claude.ai and chatgpt.com can't use it. They need a desktop app, editor or command-line agent.

## Remove it

Claude Code: `claude mcp remove compass --scope user`. Other clients: delete the `compass` entry. Saved steps are in the `.compass` folder in the home folder; delete it to forget them.

More about Compass: https://compass-browser.vercel.app and https://github.com/advcode118/atlas-computer-use
