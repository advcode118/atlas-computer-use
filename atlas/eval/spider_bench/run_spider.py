"""spider arm of the Atlas vs spider benchmark (see README.md). Run inside a nobelsu/spider checkout's venv:

    cd <spider checkout> && OPENAI_API_KEY=... uv run python <this file> [--model gpt-6.1-sol] [--cap-usd 2.5]

An agent (the same OpenAI model Atlas uses) gets each task in plain English and spider's own MCP tools
(find_actions, run_action, request_map; names, descriptions and server instructions copied from
spider.gateway.tools). request_map runs spider's own recording agent (record_with_agent, its prompt and guard
rails unchanged) and then `flowmap map --no-llm`. spider's code calls Claude; here a small adapter sends the same
messages to the OpenAI Responses API instead, because only an OpenAI key was available. Every model call on
either level is counted in the task's cost and time.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import subprocess
import sys
import time
from pathlib import Path

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parent))
from grade import matches  # noqa: E402

HERE = Path(__file__).resolve().parent
PRICES = {"gpt-6.1-sol": {"in": 2.0, "cached": 0.10, "out": 10.0}}  # $/1M tokens, as atlas/atlas/llm.py


class Meter:
    def __init__(self, model: str, cap: float) -> None:
        self.model, self.cap, self.calls, self.usd, self.llm_s, self.log = model, cap, 0, 0.0, 0.0, []

    async def responses(self, body: dict, tag: str) -> dict:
        if self.usd >= self.cap:
            raise RuntimeError(f"spend cap ${self.cap} reached")
        t0 = time.perf_counter()
        async with httpx.AsyncClient(timeout=240) as c:
            for attempt in range(3):
                r = await c.post("https://api.openai.com/v1/responses", json={"model": self.model, **body},
                                 headers={"Authorization": f"Bearer {os.environ['OPENAI_API_KEY']}"})
                if r.status_code < 500 and r.status_code != 429:
                    break
                await asyncio.sleep(2 * (attempt + 1))
        if r.status_code != 200:
            raise RuntimeError(f"OpenAI {r.status_code}: {r.text[:300]}")
        data = r.json()
        u = data.get("usage") or {}
        cached = (u.get("input_tokens_details") or {}).get("cached_tokens", 0) or 0
        p = PRICES[self.model]
        usd = ((u.get("input_tokens", 0) - cached) * p["in"] + cached * p["cached"] + u.get("output_tokens", 0) * p["out"]) / 1e6
        dt = time.perf_counter() - t0
        self.calls += 1
        self.usd += usd
        self.llm_s += dt
        self.log.append({"tag": tag, "usd": round(usd, 6), "latency_s": round(dt, 2), "input_tokens": u.get("input_tokens"),
                         "cached_tokens": cached, "output_tokens": u.get("output_tokens")})
        return data


def parse_output(data: dict) -> tuple[str, list[dict]]:
    text, calls = "", []
    for item in data.get("output") or []:
        if item.get("type") == "message":
            text += "".join(c.get("text", "") for c in item.get("content") or [] if c.get("type") == "output_text")
        elif item.get("type") == "function_call":
            calls.append({"id": item["call_id"], "name": item["name"], "input": json.loads(item.get("arguments") or "{}")})
    return text, calls


class _Messages:
    """anthropic.AsyncAnthropic().beta.messages, backed by the OpenAI Responses API (enough for record_with_agent)."""

    def __init__(self, meter: Meter) -> None:
        self.meter = meter

    async def create(self, *, system, tools, messages, **_) -> dict:
        items: list[dict] = []
        for m in messages:
            if isinstance(m["content"], str):
                items.append({"role": m["role"], "content": m["content"]})
                continue
            for b in m["content"]:
                if b.get("type") == "text" and b.get("text"):
                    items.append({"role": m["role"], "content": b["text"]})
                elif b.get("type") == "tool_use":
                    items.append({"type": "function_call", "call_id": b["id"], "name": b["name"],
                                  "arguments": json.dumps(b.get("input") or {})})
                elif b.get("type") == "tool_result":
                    c = b.get("content")
                    items.append({"type": "function_call_output", "call_id": b["tool_use_id"],
                                  "output": c if isinstance(c, str) else json.dumps(c)})
        fn = [{"type": "function", "name": t["name"], "description": t["description"], "parameters": t["input_schema"],
               "strict": False} for t in tools]
        data = await self.meter.responses({"instructions": system, "input": items, "tools": fn,
                                           "reasoning": {"effort": "medium"}, "max_output_tokens": 16000}, "record")
        text, calls = parse_output(data)
        content = ([{"type": "text", "text": text}] if text else []) + [{"type": "tool_use", **c} for c in calls]
        return {"stop_reason": "tool_use" if calls else "end_turn", "content": content}


class Shim:
    def __init__(self, meter: Meter) -> None:
        self.beta = type("Beta", (), {"messages": _Messages(meter)})()


def driver_tools() -> tuple[str, list[dict]]:
    from spider.gateway import tools as t

    out = []
    for tool in (t.FIND_ACTIONS_TOOL, t.RUN_ACTION_TOOL, t.REQUEST_MAP_TOOL):
        d = tool.model_dump(by_alias=False) if hasattr(tool, "model_dump") else vars(tool)
        out.append({"type": "function", "name": d["name"], "description": d["description"],
                    "parameters": d.get("input_schema") or d.get("inputSchema"), "strict": False})
    return t.INSTRUCTIONS, out


class Spider:
    def __init__(self, work: Path, meter: Meter) -> None:
        from spider.mappers.flowmap.cli import _runtime

        self.work, self.meter = work, meter
        self.db, self.flows = work / "spider.db", work / "flows"
        self.registry, _, make_executor = _runtime(str(self.db))
        self.executor = make_executor()
        self.setup_s = 0.0

    def card(self, site: str):
        from spider.mappers.flowmap.infer.actions import registrable

        self.registry.refresh()
        host = site.split("//")[-1].split("/")[0]
        for d in (host, registrable(host), host.removeprefix("www.")):
            c = self.registry.get(d)
            if c:
                return c
        return None

    def find_actions(self, site: str = "", query: str = "") -> dict:
        if not site:
            return {"status": "SUCCESS", "sites": sorted(self.registry.active_cards())}
        c = self.card(site)
        if not c:
            return {"status": "EMPTY", "site": site, "actions": [], "hint": "nothing mapped for this site yet"}
        return {"status": "SUCCESS", "site": c.domain, "actions": [
            {"action": a.name, "description": a.description, "kind": a.kind,
             "params": {k: p.model_dump(exclude_none=True) for k, p in a.params.items()}} for a in c.card.actions]}

    async def run_action(self, site: str, action: str, params: dict | None = None,
                         confirmation_id: str | None = None, **_) -> dict:
        c = self.card(site)
        if not c or c.card.action(action) is None:
            return {"status": "NOT_FOUND", "error": f"{site} has no action {action!r}"}
        args = dict(params or {})
        if confirmation_id is not None:  # as the gateway does
            args["_confirmation_id"] = confirmation_id
        env = await self.executor.run(c, action, args, user=self.user)
        return env.model_dump(mode="json")

    async def request_map(self, site: str, task: str = "", action: str = "", inputs: dict | None = None,
                          write: bool = False, **_) -> dict:
        """Synchronous stand-in for the gateway's map job: spider's recording agent, then flowmap map --no-llm."""
        from playwright.async_api import async_playwright
        from spider.mappers.flowmap.record.agent import AgentError, record_with_agent
        from spider.mappers.flowmap.record.browser import new_page
        from spider.mappers.flowmap.record.flows import save_flow

        if not action or not task:
            return {"status": "failed", "error": "exploring a whole site is not available here: name one action (task, action, inputs)"}
        t0 = time.perf_counter()
        url = site if site.startswith("http") else f"https://{site}"
        try:
            async with async_playwright() as p:
                browser = await p.chromium.launch(headless=True)
                try:
                    page = await new_page(await browser.new_context())
                    rec = await record_with_agent(page, url=url, task=task, action=action,
                                                  inputs={k: str(v) for k, v in (inputs or {}).items()},
                                                  description=task, write=bool(write), client=Shim(self.meter))
                finally:
                    await browser.close()
        except AgentError as e:
            self.setup_s += time.perf_counter() - t0
            return {"status": "failed", "error": f"couldn't record: {e}"}
        flow = rec.flow
        save_flow(flow, self.flows)
        env = {k: v for k, v in os.environ.items() if not k.startswith(("ANTHROPIC_", "OPENAI_"))}
        proc = await asyncio.to_thread(subprocess.run, [
            sys.executable, "-m", "spider.mappers.flowmap", "map", flow.domain, flow.action, "--no-llm", "--pause", "0.5",
            "--yes", "--db", str(self.db), "--flows", str(self.flows), "--captures", str(self.work / "captures")],
            env=env, capture_output=True, text=True, timeout=240)
        self.setup_s += time.perf_counter() - t0
        ok = proc.returncode == 0 and '"status": "SUCCESS"' in proc.stdout
        return {"status": "succeeded" if ok else "failed", "site": flow.domain, "action": flow.action,
                "recorded_turns": rec.turns, "detail": (proc.stdout + proc.stderr)[-700:] if not ok else "mapped; use find_actions"}


async def solve(sp: Spider, meter: Meter, task: dict, max_turns: int = 10) -> dict:
    instructions, tools = driver_tools()
    if "kind" in task:  # spider asks for the user's go before a write; here the task text is that go
        instructions += ("\n\nThe user has already approved everything their message asks for: set write on request_map "
                         "for an action that changes something, and when run_action returns NEEDS_CONFIRMATION call it "
                         "again with the same params plus the confirmation_id instead of asking.")
    instructions += ("\n\nAnswer the user's question with these tools only. When you know the answer, reply with just "
                     "the answer in one short sentence. Answer only from what the tools returned, never from memory. If "
                     "the tools can't get it, say that it can't be done.")
    c0, u0, s0, t0 = meter.calls, meter.usd, sp.setup_s, time.perf_counter()
    items: list[dict] = [{"role": "user", "content": task["task"]}]
    trace, answer, error, seen = [], None, None, ""
    try:
        for _ in range(max_turns):
            data = await meter.responses({"instructions": instructions, "input": items, "tools": tools,
                                          "reasoning": {"effort": "medium"}, "max_output_tokens": 6000}, "drive")
            text, calls = parse_output(data)
            if not calls:
                answer = text.strip()
                break
            for c in calls:
                items.append({"type": "function_call", "call_id": c["id"], "name": c["name"], "arguments": json.dumps(c["input"])})
                try:
                    fn = getattr(sp, c["name"])
                    out = fn(**c["input"])
                    out = await out if asyncio.iscoroutine(out) else out
                except Exception as e:  # noqa: BLE001 - the agent sees tool errors and may try another way
                    out = {"status": "ERROR", "error": f"{type(e).__name__}: {str(e)[:300]}"}
                trace.append({"tool": c["name"], "args": c["input"], "status": out.get("status"),
                              "detail": str(out.get("error") or out.get("detail") or "")[:600]})
                if c["name"] == "run_action" and out.get("status") == "SUCCESS":
                    seen += " " + json.dumps(out.get("data"), ensure_ascii=False)
                items.append({"type": "function_call_output", "call_id": c["id"], "output": json.dumps(out, ensure_ascii=False)[:12000]})
    except Exception as e:  # noqa: BLE001 - a crashed row is recorded, the run goes on
        error = f"{type(e).__name__}: {str(e)[:300]}"
    said = matches(answer, task["truth"])
    # Correct only if spider returned the data (a count is derived from returned rows, so any returned data counts
    # there): an answer from the model's memory after failed tools is not a pass.
    # The large set has many computed answers (sums, counts, extremes), so there any returned data counts.
    grounded = bool(seen) if "kind" in task or task["shape"] == "tag_count" else matches(seen, task["truth"])
    return {"tool": "spider", "task_id": task["id"], "shape": task["shape"], "kind": task.get("kind"),
            "site": task["site"], "answer": answer,
            "truth": task["truth"][0], "correct": said and grounded, "answer_matches": said, "from_tool_data": grounded,
            "wall_s": round(time.perf_counter() - t0, 2), "llm_calls": meter.calls - c0, "usd": round(meter.usd - u0, 5),
            "setup_s": round(sp.setup_s - s0, 2), "mapped": any(t["tool"] == "request_map" for t in trace),
            "trace": trace, "error": error}


async def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--model", default="gpt-6.1-sol")
    ap.add_argument("--cap-usd", type=float, default=2.5)
    ap.add_argument("--work", default="/tmp/atlas-vs-spider-v2")
    ap.add_argument("--ids", default="")
    ap.add_argument("--tasks", default="tasks.json")
    ap.add_argument("--out", default="results")
    ap.add_argument("--name", default="spider", help="file stem; a named --ids rerun is saved too")
    ap.add_argument("--max-turns", type=int, default=10)
    args = ap.parse_args()
    work = Path(args.work)
    work.mkdir(parents=True, exist_ok=True)
    meter = Meter(args.model, args.cap_usd)
    sp = Spider(work, meter)
    sp.user = "default"
    res = HERE / args.out
    out = res / f"{args.name}.jsonl"
    out.parent.mkdir(exist_ok=True)
    tasks = [t for t in json.loads((HERE / args.tasks).read_text(encoding="utf-8")) if not args.ids or t["id"] in args.ids.split(",")]
    rows = []
    for t in tasks:
        sp.user = t["id"]  # one cookie jar per task, so a basket from an earlier task is never carried over
        try:
            row = await solve(sp, meter, t, args.max_turns)
        except RuntimeError as e:  # spend cap
            print(json.dumps({"stopped": str(e)}), flush=True)
            break
        (work / "rows.jsonl").open("a", encoding="utf-8").write(json.dumps(row, ensure_ascii=False) + "\n")
        rows.append(row)
        print(json.dumps(row, ensure_ascii=False), flush=True)
    if not args.ids or args.name != "spider":
        out.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), encoding="utf-8")
        (res / f"{args.name}_calls.json").write_text(json.dumps(meter.log, indent=1), encoding="utf-8")
        for f in sorted((work / "flows").rglob("*.json")):
            dst = res / "spider_flows" / f.relative_to(work / "flows")
            dst.parent.mkdir(parents=True, exist_ok=True)
            dst.write_text(f.read_text(encoding="utf-8"), encoding="utf-8")
    print(json.dumps({"calls": meter.calls, "usd": round(meter.usd, 4)}))


if __name__ == "__main__":
    asyncio.run(main())
