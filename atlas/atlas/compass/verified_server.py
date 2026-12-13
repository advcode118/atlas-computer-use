"""Single-process Compass pilot. Server config, not MCP inputs, selects accounts and public sites."""
from __future__ import annotations

import json
import os
import re
from contextlib import ExitStack
from pathlib import Path
from urllib.parse import urlsplit

import uvicorn

from .connector import _blocked_url
from .journeys import parse_dynamic_pages, parse_journeys
from .memory_store import MemoryStore
from .private_traces import PrivateTraces
from .verified_mcp import VerifiedTools, build_verified_app, tenant_id


def _accounts(env):
    if "COMPASS_TOKEN_DIGESTS" in env and "COMPASS_MCP_TOKEN" in env:
        raise ValueError("Configure only one bearer credential source")
    owners = set(env.get("COMPASS_TOKEN_DIGESTS", "").split())
    token = env.get("COMPASS_MCP_TOKEN")
    if token:
        if len(token) < 32 or not token.isascii() or any(ch.isspace() for ch in token):
            raise ValueError("Use a high-entropy bearer token of at least 32 ASCII characters")
        owners.add(tenant_id(token))
    if not owners or any(not re.fullmatch("[a-f0-9]{64}", owner) for owner in owners):
        raise ValueError("Configure COMPASS_TOKEN_DIGESTS or COMPASS_MCP_TOKEN")
    return owners


def _catalog(env):
    try:
        pages = json.loads(env.get("COMPASS_CATALOG", "{}"))
    except ValueError:
        raise ValueError("Invalid COMPASS_CATALOG") from None
    if not isinstance(pages, dict) or not pages:
        raise ValueError("Approve public pages explicitly in COMPASS_CATALOG")
    public = {}
    for url, fields in pages.items():
        address = urlsplit(url)
        if (_blocked_url(url) or address.scheme != "https" or address.query or address.fragment
                or address.port not in (None, 443) or len(url) > 200):
            raise ValueError("Expected an exact public HTTPS address without query or fragment")
        if fields is None:
            continue  # Eligible for private reads only, never for public learning.
        if (not isinstance(fields, list) or not 2 <= len(fields) <= 100
                or not all(isinstance(field, str) and field.strip() and len(field) <= 120 for field in fields)
                or len({field.casefold() for field in fields}) != len(fields)):
            raise ValueError("Each public schema must contain distinct approved headers")
        public[url] = tuple(fields)
    return frozenset(pages), public


def configured_app(env, *, layout_factory, object_client=None):
    owners = _accounts(env)
    urls, public = _catalog(env)
    journeys = parse_journeys(env.get("COMPASS_JOURNEYS", "{}"), urls)
    dynamic = parse_dynamic_pages(env.get("COMPASS_DYNAMIC_PAGES", "{}"), urls)
    db = env.get("COMPASS_DATABASE_URL")
    bucket = env.get("COMPASS_TRACE_BUCKET")
    host = env.get("COMPASS_PUBLIC_HOST", "localhost")
    if not re.fullmatch(r"[A-Za-z0-9.-]+", host):
        raise ValueError("Use a bare public hostname")
    remote = env.get("COMPASS_MCP_HOST", "127.0.0.1") not in {"localhost", "127.0.0.1", "::1"}
    if dynamic and (remote or host != "localhost" or db or bucket):
        raise ValueError("Dynamic journey rendering is local-only")
    if not db and not bucket and not remote:
        root = Path(env.get("COMPASS_STATE_DIR") or Path.home() / ".atlas" / "verified")
        root.mkdir(mode=0o700, parents=True, exist_ok=True)
        db = str(root / "layouts.sqlite")
    else:
        if not db or not db.startswith(("postgresql://", "postgres://")) or not bucket or host == "localhost":
            raise ValueError("Hosted Compass requires Postgres, private object storage and a public host")
        if object_client is None:
            import boto3

            object_client = boto3.client("s3")
    ttl = int(env.get("COMPASS_MCP_SESSION_TTL_S", "120"))
    if not 1 <= ttl <= 3600:
        raise ValueError("Session lifetime must be between 1 and 3600 seconds")
    tenants = {}
    with ExitStack() as startup:
        for owner in owners:
            memory = layout_factory(db, owner, public_layouts=public)
            startup.callback(memory.close)
            if bucket:
                traces = PrivateTraces(owner, s3=object_client, bucket=bucket)
            else:
                traces = PrivateTraces(owner, local=MemoryStore(root / "receipts.sqlite"))
            startup.callback(traces.close)
            tenants[owner] = VerifiedTools(memory, traces, urls=urls, ttl_s=ttl,
                                          journeys=journeys,
                                          dynamic_pages=dynamic,
                                          learn_journeys=env.get("COMPASS_LEARN_JOURNEYS") == "1",
                                          navigation=public if env.get("COMPASS_TABLE_NAVIGATION") == "1" else None,
                                          replay=env.get("ATLAS_PILOT_TABLE_REPLAY") == "1")
        app = build_verified_app(tenants, host=host, per_minute=int(env.get("COMPASS_MCP_RATE_PER_MIN", "60")))
        startup.pop_all()  # The application lifespan owns the stores after successful setup.
    return app


def main():
    from .layout_store import LayoutStore

    app = configured_app(os.environ, layout_factory=LayoutStore)
    uvicorn.run(app, host=os.environ.get("COMPASS_MCP_HOST", "127.0.0.1"),
                port=int(os.environ.get("COMPASS_MCP_PORT", "8000")), access_log=False)


if __name__ == "__main__":
    main()
