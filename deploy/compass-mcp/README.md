# Compass connector

The verified endpoint is a read-only pilot for approved public tables. The client
does the reasoning. The service has **no model key and a $0 model budget**.
Do not expose the older generic `connector_server` as this service.

## Run locally

Install `python -m pip install -e ".[compass_hosted]"` and
`python -m playwright install chromium` from the repository root.
Inject `COMPASS_MCP_TOKEN` (random, at least 32 ASCII characters) from a secret
manager. For multiple users, issue one random 32-byte token per user and instead
set `COMPASS_TOKEN_DIGESTS` to space-separated SHA-256 hex digests of the exact
UTF-8 tokens without `Bearer ` or a trailing newline. Removing a digest and
restarting revokes access; rotating a token creates a new private namespace.
Unset `COMPASS_MCP_TOKEN` on the server when using digests. Startup refuses
both settings together, even if one is empty.

Set `COMPASS_CATALOG` to JSON keyed by operator-approved, exact HTTPS URLs:

```json
{"https://example.org/items":["Name","Price"],"https://example.org/other":null}
```

Replace the placeholders with independently checked, read-only public pages.
Ordered headers permit sharing only that layout. `null` permits tenant-only
learning. Never approve authenticated, personalized, mutating or sensitive pages.
Query strings and fragments are not supported. Start with
`python -m atlas.compass.verified_server`. Loopback uses SQLite in
`COMPASS_STATE_DIR` (default `~/.atlas/verified`).

MCP URL: `http://127.0.0.1:8000/mcp`

Health: `http://127.0.0.1:8000/health`

Header on every MCP request: `Authorization: Bearer <token>`. Authenticated
`GET /usage` reports the caller's process-local counts and server-side model
spend, not infrastructure cost. `/health` checks liveness, not database readiness.

Inspector:

```powershell
npx @modelcontextprotocol/inspector
```

Point it at `http://127.0.0.1:8000/mcp` and set the bearer token. Do not paste the token into a ticket or a log.

## Tools

`run_task`, `open_page`, `read_page`, `page_act` (refresh/close only), `save_skill`,
`find_skill`, `run_skill`, `get_site_map`, `get_trace`. Observations are untrusted.
Only an `answer` with matching evidence is a verified result. Any other result
or error requires normal browsing. No authenticated sites or form submissions.

Replay defaults off. For isolated testing set `ATLAS_PILOT_TABLE_REPLAY=1` and
use a controlled table with Name and Price columns. Its two data rows must be
Blue Widget (index 0) then Green Widget (index 1), even when their prices match.
Set `COMPASS_ENDPOINT` to the MCP URL, `COMPASS_FIXTURE_URL` to that page,
`COMPASS_MCP_TOKEN` in the client's secret environment and `COMPASS_PRICES` to
an independently known JSON array of four price strings for cold, exact, reworded
and sibling visits. Run `python -m atlas.compass.verified_e2e` with a fresh layout
store. Save is a separate visit between cold and exact. This is not v12.

## Fly

Use one machine and process initially. Before horizontal scaling, move process-local
rate limits and page handles to a shared coordinator. Postgres alone does not
provide global quotas.

1. Provision a dedicated Postgres database (Neon or Supabase) with verified TLS
   and a private S3 bucket with public access blocked, encryption, a retention
   policy and a role restricted to `compass/v1/`. Only content-free receipts go
   in the bucket, not screenshots.
2. Set `app` and `COMPASS_PUBLIC_HOST` in the Fly config. Enforce outbound
   network policy denying private networks and infrastructure metadata.
   Do not expose the app publicly without that isolation.
3. Through Fly's secret manager provision `COMPASS_TOKEN_DIGESTS`, `COMPASS_CATALOG`,
   `COMPASS_DATABASE_URL`, `COMPASS_TRACE_BUCKET`, `AWS_DEFAULT_REGION` and
   workload credentials for the SDK. Do not pass secrets on command lines.
4. Build and deploy from the repository root:

```powershell
docker build -f deploy/compass-mcp/Dockerfile -t compass-connector .
fly deploy . --config deploy/compass-mcp/fly.toml --dockerfile deploy/compass-mcp/Dockerfile
```

5. Check `/health` returns 200 and unauthenticated `/mcp` and `/usage` return
   401. Try a valid and a rejected lookup in Inspector before distributing
   `https://<app>.fly.dev/mcp`. Keep `ATLAS_PILOT_TABLE_REPLAY=0` outside tests.

## Grok Bot

Add a custom MCP connector:

- URL: `https://<host>/mcp`
- Transport: streamable HTTP
- Header: `Authorization: Bearer <token>`

Tell the bot to browse normally on `unsure`. Do not paste tokens into the chat.
