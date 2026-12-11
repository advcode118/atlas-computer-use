# Compass connector

A remote MCP server. The client's model does the reasoning. The server opens pages, stores versioned skills, and replays them. It makes no model calls and has no LLM key.

## Run locally

```powershell
$env:COMPASS_MCP_TOKEN = "choose-a-long-random-token"
python -m atlas.compass.connector_server
```

MCP URL: `http://127.0.0.1:8000/mcp`

Health: `http://127.0.0.1:8000/health`

Header on every MCP request: `Authorization: Bearer <token>`

Inspector:

```powershell
npx @modelcontextprotocol/inspector
```

Point it at `http://127.0.0.1:8000/mcp` and set the bearer token. Do not paste the token into a ticket or a log.

## Tools

`session_open`, `page_read`, `page_act`, `save_skill`, `find_skill`, `run_skill`, `get_site_map`, `report_failure`, `trace_get`.

`run_skill` returns `answer` plus `evidence`, or `unsure`. It does not return a stored answer when the live check fails. Clicks that buy, pay, book, or open a checkout path are refused.

## Fly

From the repository root, so the Docker context can see `atlas/` and `pyproject.toml`:

```powershell
docker build -f deploy/compass-mcp/Dockerfile -t compass-connector .
fly secrets set COMPASS_MCP_TOKEN=choose-a-long-random-token
fly deploy . --config deploy/compass-mcp/fly.toml --dockerfile deploy/compass-mcp/Dockerfile
```

One machine stays up so browser sessions are not split across processes. The public MCP URL is `https://<app>.fly.dev/mcp`.

## Modal

A web endpoint can run the same module. Set the secret in the Modal dashboard, not in the image.

```python
import os
import modal

app = modal.App("compass-connector")
image = modal.Image.debian_slim().pip_install("playwright", "mcp", "uvicorn").run_commands("playwright install --with-deps chromium")

@app.function(image=image, secrets=[modal.Secret.from_name("compass-mcp")])
@modal.web_server(8000)
def serve():
    os.environ.setdefault("COMPASS_MCP_HOST", "0.0.0.0")
    os.execvp("python", ["python", "-m", "atlas.compass.connector_server"])
```

`COMPASS_MCP_TOKEN` comes from the secret `compass-mcp`.

## Grok Bot

Add a custom MCP connector:

- URL: `https://<host>/mcp`
- Transport: streamable HTTP
- Header: `Authorization: Bearer <token>`

Tell the bot the tools are read-only except for typing into search boxes, and that `run_skill` says `unsure` instead of guessing.
