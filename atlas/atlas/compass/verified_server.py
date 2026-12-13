"""Single-process Compass pilot. Server config, not MCP inputs, selects accounts and public sites."""
from __future__ import annotations

import argparse
import json
import os
import re
from contextlib import ExitStack, closing
from pathlib import Path
from urllib.parse import urlsplit

import uvicorn

from .connector import _blocked_url
from .journeys import parse_dynamic_pages, parse_journeys
from .layout_store import LayoutStore
from .memory_store import MemoryStore
from .private_traces import PrivateTraces
from .verified_mcp import VerifiedTools, build_verified_app, tenant_id
from .workflows import parse_workflows, verify_and_publish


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
    navigation = set()
    for url, fields in pages.items():
        address = urlsplit(url)
        if (_blocked_url(url) or address.scheme != "https" or address.query or address.fragment
                or address.port not in (None, 443) or len(url) > 200):
            raise ValueError("Expected an exact public HTTPS address without query or fragment")
        if fields is None:
            continue  # Eligible for private reads only, never for public learning.
        if fields == "public_navigation":
            navigation.add(url)
            continue
        if (not isinstance(fields, list) or not 2 <= len(fields) <= 100
                or not all(isinstance(field, str) and field.strip() and len(field) <= 120 for field in fields)
                or len({field.casefold() for field in fields}) != len(fields)):
            raise ValueError("Each public schema must contain distinct approved headers")
        public[url] = tuple(fields)
    return frozenset(pages), public, frozenset(navigation)


def _navigation(env):
    urls, public, approved = _catalog(env)
    dynamic = parse_dynamic_pages(env.get("COMPASS_DYNAMIC_PAGES", "{}"), urls)
    workflows = parse_workflows(env.get("COMPASS_PUBLIC_WORKFLOWS", "{}"), urls, approved.difference(dynamic))
    if workflows and env.get("COMPASS_LEARN_JOURNEYS") != "1":
        raise ValueError("Public navigation requires COMPASS_LEARN_JOURNEYS=1")
    return urls, public, dynamic, workflows


def _state_root(env):
    return Path(env.get("COMPASS_STATE_DIR") or Path.home() / ".atlas" / "verified")


def curate(env, action: str, name: str, version: int | None = None) -> dict:
    """Local operator command, deliberately absent from the MCP tool registry."""
    owners = _accounts(env)
    workflow = _navigation(env)[3].get(name)
    if not workflow or action not in {"publish", "status", "retire"}:
        raise ValueError("Expected a configured workflow and operator action")
    if action == "publish" and len(owners) != 1:
        raise ValueError("Select exactly one consenting contributor account for publication")
    db = env.get("COMPASS_DATABASE_URL")
    if db and not db.startswith(("postgresql://", "postgres://")):
        raise ValueError("Expected a Postgres database URL")
    if not db and env.get("COMPASS_TRACE_BUCKET"):
        raise ValueError("Hosted curation requires Postgres")
    database = db or str(_state_root(env) / "layouts.sqlite")
    with closing(LayoutStore(database, min(owners), public_workflows=[workflow.policy])) as store:
        if action == "publish" and not verify_and_publish(store, workflow):
            raise ValueError("No unchanged candidate passed both independent live checks")
        if action == "retire" and (not version or not store.retire_workflow(workflow.policy, version)):
            raise ValueError("Expected the current non-retired --version")
        return store.workflow_status(workflow.policy)


def configured_app(env, *, layout_factory, object_client=None):
    owners = _accounts(env)
    urls, public, dynamic, workflows = _navigation(env)
    journeys = parse_journeys(env.get("COMPASS_JOURNEYS", "{}"), urls)
    db = env.get("COMPASS_DATABASE_URL")
    bucket = env.get("COMPASS_TRACE_BUCKET")
    host = env.get("COMPASS_PUBLIC_HOST", "localhost")
    if not re.fullmatch(r"[A-Za-z0-9.-]+", host):
        raise ValueError("Use a bare public hostname")
    remote = env.get("COMPASS_MCP_HOST", "127.0.0.1") not in {"localhost", "127.0.0.1", "::1"}
    if dynamic and (remote or host != "localhost" or db or bucket):
        raise ValueError("Dynamic journey rendering is local-only")
    if not db and not bucket and not remote:
        root = _state_root(env)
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
            options = {"public_workflows": [w.policy for w in workflows.values()]} if workflows else {}
            memory = layout_factory(db, owner, public_layouts=public, **options)
            startup.callback(memory.close)
            if bucket:
                traces = PrivateTraces(owner, s3=object_client, bucket=bucket)
            else:
                traces = PrivateTraces(owner, local=MemoryStore(root / "receipts.sqlite"))
            startup.callback(traces.close)
            tenants[owner] = VerifiedTools(memory, traces, urls=urls, ttl_s=ttl,
                                          journeys=journeys,
                                          workflows=tuple(workflows.values()),
                                          dynamic_pages=dynamic,
                                          learn_journeys=env.get("COMPASS_LEARN_JOURNEYS") == "1",
                                          navigation=public if env.get("COMPASS_TABLE_NAVIGATION") == "1" else None,
                                          replay=env.get("ATLAS_PILOT_TABLE_REPLAY") == "1")
        app = build_verified_app(tenants, host=host, per_minute=int(env.get("COMPASS_MCP_RATE_PER_MIN", "60")))
        startup.pop_all()  # The application lifespan owns the stores after successful setup.
    return app


def main():
    parser = argparse.ArgumentParser()
    operator = parser.add_subparsers().add_parser("workflow")
    operator.add_argument("action", choices=["publish", "status", "retire"])
    operator.add_argument("name")
    operator.add_argument("--version", type=int)
    args = parser.parse_args()
    if hasattr(args, "action"):
        print(json.dumps(curate(os.environ, args.action, args.name, args.version)))
        return

    app = configured_app(os.environ, layout_factory=LayoutStore)
    uvicorn.run(app, host=os.environ.get("COMPASS_MCP_HOST", "127.0.0.1"),
                port=int(os.environ.get("COMPASS_MCP_PORT", "8000")), access_log=False)


if __name__ == "__main__":
    main()
