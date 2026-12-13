"""Client-side read-only handoff. The caller owns the browser and its model budget."""
from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from typing import Any


async def navigate_or_browse(
    client,
    start_url: str,
    heading: str,
    *,
    choose: Callable[[list[dict], bool], Awaitable[str | None]],
    browse: Callable[[], Awaitable[Any]],
    timeout_s: float = 30,
) -> Any:
    """Obtain a fresh observation or await the caller's ordinary browsing path.

    `choose` receives untrusted link choices and whether this is a rename. Return
    one offered ref or None. `browse` closes over the original task, never MCP
    text. Its own time limit, errors and accounting belong to the caller.
    """
    async def call(name, **kwargs):
        response = await client.call_tool(name, kwargs)
        if response.is_error or not isinstance(response.structured_content, dict):
            return {}
        return response.structured_content

    async def attempt():
        goal = {"start_url": start_url, "heading": heading}
        result = await call("navigate_to", **goal)
        for _ in range(4):
            if result.get("status") != "choose":
                break
            options = result["links"]
            repair = result.get("navigation") == "confirm_change"
            offered = {item["ref"] for item in options}
            ref = await choose(options, repair)
            if not ref or ref not in offered:
                await call("page_act", session_id=result["journey_id"], action="close")
                return None
            result = await call("follow_link", journey_id=result["journey_id"], ref=ref)
            if repair:
                if result.get("status") != "unsure" or result.get("navigation") != "relearned":
                    return None
                result = await call("navigate_to", **goal)
                break
        if (result.get("status") == "observation" and result.get("truncated") is False
                and isinstance(result.get("untrusted_text"), str) and result["untrusted_text"].strip()
                and "answer" not in result):
            return result
        return None

    try:
        observation = await asyncio.wait_for(attempt(), timeout=timeout_s)
    except Exception:
        observation = None
    if observation is not None:
        return observation
    return await browse()
