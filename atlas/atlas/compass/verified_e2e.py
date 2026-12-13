"""Exercise an opt-in Compass deployment against a controlled two-row public test page."""
import asyncio
import json
import os
import socket
import threading
import time
from contextlib import contextmanager
from urllib.parse import urlsplit

import httpx2
import uvicorn
from mcp import Client
from mcp.client.streamable_http import streamable_http_client


@contextmanager
def serving(app):
    """Run the real MCP transport on an ephemeral loopback port."""
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        server = uvicorn.Server(uvicorn.Config(app, log_level="warning"))
        thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
        thread.start()
        try:
            deadline = time.monotonic() + 10
            while not server.started and thread.is_alive() and time.monotonic() < deadline:
                time.sleep(0.05)
            if not server.started:
                raise RuntimeError("Loopback MCP server failed to start")
            yield f"http://127.0.0.1:{port}/mcp"
        finally:
            server.should_exit = True
            thread.join(timeout=5)


def _verified_visit(data: dict, tier: str, url: str, truth: str) -> bool:
    proof = data.get("evidence")
    if not isinstance(proof, dict) or type(proof.get("row_index")) is not int:
        return False
    sibling = tier == "sibling"
    return (data.get("status") == "answer" and data.get("answer") == truth
            and proof.get("url") == url and proof.get("displayed") == truth
            and proof.get("source") == "chromium-visible+accessibility"
            and proof.get("key") == "Name" and proof.get("field") == "Price"
            and proof["row_index"] == (1 if sibling else 0)
            and proof.get("value") == ("Green Widget" if sibling else "Blue Widget")
            and data.get("implicit_key") is sibling and data.get("reused") is (tier != "cold"))


async def exercise(endpoint: str, token: str, url: str, expected: list[str]) -> list[dict]:
    host = urlsplit(endpoint)
    if host.scheme != "https" and not (host.scheme == "http" and host.hostname in {"127.0.0.1", "localhost"}):
        raise ValueError("Use HTTPS outside loopback")
    if not isinstance(expected, list) or len(expected) != 4 or not all(isinstance(x, str) and x.strip() for x in expected):
        raise ValueError("Supply independent expected prices for all four visits")
    base = f"On {url}, what is the Price for Name = Blue Widget?"
    visits = [
        ("cold", "run_task", base),
        ("save", "save_skill", base),
        ("exact", "run_skill", base),
        ("reworded", "run_skill", f"From {url}, return the Price where Name is Blue Widget."),
        ("sibling", "run_skill", f"On {url}, find the Price for Green Widget."),
    ]
    truths = iter(expected)
    results = []
    async with httpx2.AsyncClient(headers={"Authorization": f"Bearer {token}"}, timeout=30) as http:
        async with Client(streamable_http_client(endpoint, http_client=http), cache=None) as client:
            for tier, tool, goal in visits:
                start = time.monotonic()
                response = await client.call_tool(tool, {"goal": goal})
                seconds = time.monotonic() - start
                data = response.structured_content or {}
                if tier == "save":
                    good = data.get("status") == "saved"
                else:
                    good = _verified_visit(data, tier, url, next(truths))
                results.append({"tier": tier, "seconds": round(seconds, 4), "passed": good and not response.is_error})
    return results


if __name__ == "__main__":
    rows = asyncio.run(exercise(os.environ["COMPASS_ENDPOINT"], os.environ["COMPASS_MCP_TOKEN"],
                                os.environ["COMPASS_FIXTURE_URL"], json.loads(os.environ["COMPASS_PRICES"])))
    print(json.dumps(rows))
    raise SystemExit(0 if all(row["passed"] for row in rows) else 1)
