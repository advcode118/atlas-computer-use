"""Local Browser Use reader for the synchronous Compass handoff.

The model selects a visible link, never Python. Browser Use executes a fixed
read/click vocabulary in its real agent loop on the caller's Chromium tab.
"""
from __future__ import annotations

import asyncio
import json
import tempfile
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from importlib.metadata import version

from browser_use import Agent, Browser
from pydantic_ai.messages import ModelResponse, ToolCallPart, ToolReturnPart
from pydantic_ai.models.function import FunctionModel

from atlas.compass.capabilities import Capability, task_intent
from atlas.compass.journeys import _target_heading
from bench.browser_use_arm import BROWSER_USE_VERSION, _attach_target

# Only the selected integer index enters the next cell. The live DOM, not the
# model, supplies the click coordinates. The delay ends as soon as the URL changes.
_READ = """
import json, time
state = js('''(() => {
    const visible = e => e.checkVisibility({opacityProperty:true, visibilityProperty:true})
        && e.getBoundingClientRect().width && e.getBoundingClientRect().height;
    const links = [...document.querySelectorAll('a[href]:not([download])')].filter(visible);
    return {url:location.href, titles:[...document.querySelectorAll('h1')].filter(visible).map(e=>e.innerText),
        menu:links.slice(0,24).map(e=>{
            const r=e.getBoundingClientRect();
            return {label:e.innerText, url:e.href, x:r.x+r.width/2, y:r.y+r.height/2};
        })};
})()''')
print(json.dumps(state))
"""
_CLICK = """
link = state['menu'][{index}]
click_at_xy(link['x'], link['y'])
deadline = time.monotonic() + 3
while time.monotonic() < deadline:
    try:
        if js('location.href') != state['url'] and js('document.readyState') == 'complete':
            break
    except RuntimeError:
        pass
    time.sleep(.01)
else:
    raise RuntimeError('no new document')
"""


def _tool(name, **args):
    return ModelResponse(parts=[ToolCallPart(name, args)])


async def _run(browser, target, task, goal, choose, metrics, no_applicable_link):
    _attach_target(browser, target)
    seen = set()

    async def decide(messages, info):
        if len(messages) == 1:
            if no_applicable_link:
                # The link-only controller can decline before opening a REPL.
                # Never turn this hint into an observation or a negative answer.
                return _tool("finish", result="No supported next link", success=False)
            return _tool("python", code=_READ)
        returned = next(p for p in messages[-1].parts if isinstance(p, ToolReturnPart))
        state = json.loads(returned.content[0])
        if len(state["titles"]) == 1 and goal.matches_heading(state["titles"][0]):
            return _tool("finish", result="Reached requested page", success=True)
        menu = [{"label": item["label"], "url": item["url"]} for item in state["menu"]]
        if state["url"] not in seen and len(seen) < 4 and 0 < len(menu) <= 23:
            seen.add(state["url"])
            # Search for the entity, not "latest" (which can lead to news).
            # The original task still determines when the browser may stop.
            query = {"release": "the software package", "product": "the product", "docs": "documentation for"}
            prompt = f"{query[goal.kind]} {goal.subject}" if goal.kind in query else task
            exact = [item for item in menu if goal.label_template(item["label"])]
            if len(exact) > 1:
                return _tool("finish", result="Ambiguous subject", success=False)
            selection = exact[0] if exact else await choose(prompt, menu)
            if selection in menu:
                metrics["clicks"] += 1
                return _tool("python", code=_CLICK.format(index=menu.index(selection)) + _READ)
        return _tool("finish", result="No confident match", success=False)

    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as workspace:
        agent = Agent(task, browser=browser, llm=FunctionModel(decide), workspace=workspace,
                      judge=False, use_vision=False, highlight_actions=False, web_search=False)
        try:
            result = await agent.run(max_steps=7, timeout=45)
            metrics["agent_steps"] = result.steps
            if result.status != "completed":
                raise RuntimeError(f"Browser Use ended with {result.status}")
            return result.success is True
        finally:
            await agent.close()


@contextmanager
def attached_reader(port: int):
    """Use a dedicated loopback Chromium instance, never a personal profile."""
    if version("browser-use") != BROWSER_USE_VERSION:
        raise RuntimeError(f"Install browser-use=={BROWSER_USE_VERSION}")
    browser = Browser(cdp_url=f"http://127.0.0.1:{int(port)}", keep_alive=True)
    with ThreadPoolExecutor(max_workers=1) as worker:
        loop = asyncio.Runner()

        def read(page, task, start, choose, metrics, *, no_applicable_link=False):
            intent = task_intent(task, start)
            if not intent:
                return {"status": "unsure"}
            goal = Capability(*intent, "", "")
            session = page.context.new_cdp_session(page)
            try:
                target = session.send("Target.getTargetInfo")["targetInfo"]["targetId"]
            finally:
                session.detach()
            future = worker.submit(loop.run, _run(browser, target, task, goal, choose, metrics, no_applicable_link))
            # Sync Playwright must dispatch intercepted requests during CDP clicks.
            while not future.done():
                page.wait_for_timeout(10)
            if not future.result() or not (title := _target_heading(page, goal)):
                return {"status": "unsure"}
            text = title if goal.kind == "release" else page.locator("body").inner_text()
            return {"status": "observation", "url": page.url, "untrusted_heading": title,
                    "untrusted_text": text[:8000], "truncated": len(text) > 8000}

        try:
            worker.submit(loop.run, browser.start()).result()
            yield read
        finally:
            worker.submit(loop.run, browser.stop()).result()
            worker.submit(loop.close).result()
