"""Client-side read-only handoff. The caller owns the browser and its model budget."""
from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from typing import Any

from .safety import external_commit_intent
from .volatility import volatility

Chooser = Callable[[list[dict], bool], Awaitable[str | tuple[str, str] | None]]


class Compass:
    """Read-only task client over an already connected, authenticated MCP transport."""

    def __init__(self, client, *, choose: Chooser | None = None,
                 browse: Callable[[str, str], Awaitable[Any]] | None = None, timeout_s: float = 30):
        self.client, self.choose, self.browse = client, choose, browse
        self.timeout_s = timeout_s

    async def run(self, task: str, start_url: str) -> Any:
        """Return a live observation, or hand the original request to the caller's browser."""
        if not task.strip() or len(task) > 500 or external_commit_intent(task):
            return {"status": "unsure", "reason": "Expected a read-only navigation request."}

        async def fallback():
            if self.browse is not None:
                return await self.browse(task, start_url)
            return {"status": "unsure", "reason": "No complete observation.", "next": "Use normal browsing."}

        return await _execute(self.client, "run", {"task": task, "start_url": start_url},
                              self.choose, fallback, self.timeout_s, allow_truncated=True)


async def navigate_or_browse(
    client,
    start_url: str,
    heading: str,
    *,
    choose: Chooser,
    browse: Callable[[], Awaitable[Any]],
    script_first: bool = False,
    timeout_s: float = 30,
) -> Any:
    """Obtain a fresh observation or await the caller's ordinary browsing path.

    `choose` receives untrusted link choices and whether this is a rename. Return
    one offered ref, a (first, backup) pair on a two-way cold fork, or None.
    `browse` closes over the original task, never MCP
    text. Its own time limit, errors and accounting belong to the caller.
    """
    goal = {"start_url": start_url, "heading": heading}
    if script_first:
        goal["script_first"] = True
    return await _execute(client, "navigate_to", goal, choose, browse, timeout_s)


async def _execute(client, tool, goal, choose, browse, timeout_s, *, allow_truncated: bool = False):
    async def call(name, **kwargs):
        response = await client.call_tool(name, kwargs)
        if response.is_error or not isinstance(response.structured_content, dict):
            return {}
        return response.structured_content

    async def attempt():
        if volatility(goal["start_url"]) == "high":
            return None
        result = await call(tool, **goal)
        repaired = False
        for _ in range(5):  # Four links plus one replacement for a dead end.
            if result.get("status") != "choose":
                break
            options = result["links"]
            rename = result.get("navigation") == "confirm_change"
            repair = rename or result.get("navigation") == "try_alternative"
            if repair and repaired:
                return None
            repaired |= repair
            offered = {item["ref"] for item in options}
            selection = await choose(options, rename) if choose else None
            refs = selection if isinstance(selection, tuple) else (selection,)
            if (len(refs) not in (1, 2) or not all(ref in offered for ref in refs)
                    or len(refs) == 2 and (repaired or len(offered) != 2 or refs[0] == refs[1])):
                await call("page_act", session_id=result["journey_id"], action="close")
                return None
            backup = {"backup_ref": refs[1]} if len(refs) == 2 else {}
            result = await call("follow_link", journey_id=result["journey_id"], ref=refs[0], **backup)
            if rename:
                if result.get("navigation") == "shared_repaired":
                    break  # The confirmed binding was re-walked without persisting it.
                if result.get("status") != "unsure" or result.get("navigation") != "relearned":
                    return None
                result = await call(tool, **goal)
                break
        if (result.get("status") == "observation"
                and (allow_truncated or result.get("truncated") is False)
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
