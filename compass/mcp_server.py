"""Compass v1 MCP server for Claude Code, Cursor, Codex, Grok Bot, and any MCP client.

Model-free by default (zero LLM calls inside the server, no API keys required):
- `act_start`, `act_step`, `act_done`, `act_forget` and `act_close`: the client's model drives a browser task or a lookup; Compass
  records, checks and saves the route. `compass_stats`, plus optional `compass_run` and `compass_act` when `--enable-llm` is passed.
- With `--lookup-tools` also the 9 older tools for lookups whose steps the client writes itself (`session_open`, `page_read`,
  `page_act`, `save_skill`, `find_skill`, `run_skill`, `get_site_map`, `report_failure`, `trace_get`).
- Runs over stdio by default (`compass-mcp`), or streamable HTTP with bearer auth and
  rate limiting (`compass-mcp --http --port 8765`).
"""
from __future__ import annotations

import argparse
import inspect
import json
import os
import secrets
import threading
from pathlib import Path
from typing import TYPE_CHECKING, Annotated, Any

import anyio.from_thread
from mcp.server.mcpserver import Context, Image
from mcp_types import ElicitRequest, ElicitRequestFormParams, InputRequiredResult
from mcp_types.version import is_version_at_least
from pydantic import Field

from compass import several
from compass.approvals import binding, question
from compass.browser_flags import BrowserChoice, add_browser_flags, browser_from
from compass.store import CompassStore, default_db_path
from compass.told import as_text, brief

if TYPE_CHECKING:
    from atlas.compass.connector import Connector


# Short: some model APIs charge for these words in full in every turn, while the tools below are read from their cache.
INSTRUCTIONS = """Compass does things and looks things up on websites in a real browser and remembers the way, so the next task like it is one call.
Always begin with act_start. What buys, posts, sends or deletes needs the user's own yes, which Compass asks for itself.
"""

LOOKUP_INSTRUCTIONS = """
Also here: find_skill, run_skill and save_skill, lookups whose steps you write yourself. Call find_skill first when the user has saved some.
"""

ROUTES = 20  # listed at most: each is read in every conversation
ROUTES_HELP = """
Saved ways. When one does exactly what the user asks, give act_start its id as skill_id, and in values one value for each {name}, copied from the task. If none does, or in doubt, leave skill_id out.
"""


def saved_ways(store: CompassStore, most: int = ROUTES) -> tuple[str, set[str]]:
    """The saved routes, for an agent to pick from in its first call, and their ids: those used most, then the newest. Told are the
    site and the task with gaps for its values. Not those of someone's account, nor those that stopped working or commit to something."""
    from compass.guards import only_reads

    good = [r for r in store.all_action_skills()
            if r["failures"] < 2 and "#" not in r["site"] and r.get("steps") and not any(x.get("commits") for x in r["steps"])]
    good.sort(key=lambda r: (min(r["uses"], 3), r["saved_at"]), reverse=True)
    lines = [f"{r['skill_id']} {r['site']}{'' if only_reads(r) else ' (allow_sends)'}: {' '.join(r['summary'].split())[:200]}" for r in good[:most]]
    return ROUTES_HELP + "\n".join(lines) if lines else "", {r["skill_id"] for r in good[:most]}


ACT_STEPS_HELP = (
    "Up to 20 steps in order: {verb, el, value}. el is an element number from the page you were shown (-1 for none). "
    "look (value = words to find on the page, \"a | b\" for either: shows the lines and elements that say them), "
    "Verbs: click (value = the text for a prompt() that its 'Dialog:' line asked for, else empty), double_click, right_click, "
    "fill (value replaces the text; a date or time as the task writes it, also for a box or button that opens a calendar; a slider's number), "
    "choose (value = option label, in a select, anything that opens a list, or a box that suggests names as one types: it types and picks for you; in a list that takes several, each further choose adds one), check, uncheck, "
    "press (value = key, e.g. Enter), goto (value = full address on this site, el -1), hover, "
    "scroll (el -1 and value down|up, or value = text to bring into view), back (el -1), "
    "switch_tab (value = tab number, el -1), close_tab (el -1), upload (el = a file input or the button that opens the file box; value = a file path named in the task), "
    "keep (el -1; notes a value of this page before you leave it, for a task that needs values from several pages: value = 'name = the value as the page shows it'; "
    "give it to act_done in the table), "
    "drag (value = number of the element to drop on, or its exact text), wait (value = seconds, at most 5), "
    "see (last in the list; shows you a picture: el -1 and value empty = the window as a person sees it, value 'x,y,WxH' = that part of it, or an el. "
    "Only for what no words on the page say: a map, a chart, a drawing, the look of a thing. The task's answer from a picture cannot be saved: tell the user, then act_close), "
    "click_at (LAST RESORT for <canvas>/visual widgets listed in VISUAL REGIONS: el -1, value = 'x,y' inside the listed rect). "
    "A click that opens a new tab moves there; alerts are accepted and show as 'Dialog:' lines. "
    "Send all the steps for the page you see in one call: every field and the button after them. A step that opens another page must be the last one."
)

TABLE_HELP = (
    "Only when the task asks for more than one value: {names: [\"title\", \"price\"], rows: [[\"Kettle\", \"$31.00\"], ...]}. A list has one row for "
    "each thing, in page order; several facts about one thing are one row, and evidence then holds the whole line of each fact, one per line. "
    "Each value exactly as the page shows it, \"\" when the thing has none. " + several.LONG_HELP + " Both go beside names and rows in this object."
)

STEPS_HELP = (
    "Ordered steps. First a goto, last a read. Ops: "
    "{op:'goto',url}, {op:'click',role,name}, {op:'type',role,name,text}, {op:'select',role,name,option}, "
    "{op:'wait',text}, {op:'read_match',pattern} (Python regex on the page text; capture group 1 is the answer), "
    "{op:'read_text',role,name} (text of one element), {op:'count',selector}. "
    "Use {{slot}} in any url, name, text or pattern. Example: "
    "[{op:'goto',url:'https://pypi.org/project/{{package}}/'},"
    "{op:'read_match',pattern:'pip install [^\\n]+\\s+([0-9][^ \\n]*)'}]. "
    "Never put the answer itself in a step."
)


CONFIRMED_HELP = ("Leave false. Compass asks the user itself. It counts only if the user started Compass with --trust-agent-confirm, "
                  "and then only right after they said yes to exactly what `confirm` showed")
CANNOT_ASK = ("this step was not done: it needs the user's own yes, and this app gives Compass no way to ask them. Tell the user what "
              "`confirm` shows. They can do that step themselves, use an app that supports MCP elicitation, or add "
              "--trust-agent-confirm to Compass's arguments to let you pass on their yes. Do not change that setting for them")
SHOW_AND_REPEAT = ("this step was not done. Show the user `confirm` and ask; only if they say yes, send it again with confirmed=true: "
                   "the one step for act_step, the same arguments for the other tools")


NO_FIELDS: dict[str, Any] = {"type": "object", "properties": {}}  # nothing to fill in: the client shows Accept and Decline


class Asker:
    """Puts a commit to the user through their MCP client, so that a yes comes from them and not from the client's model.

    Up to protocol 2025-11-25 the question goes out while the step waits (``now``). From 2026-07-28 a server cannot do that:
    the call ends with the question and the client sends it again with the answer (``later``), so what is left to do is kept
    here in between. The model cannot answer either one: the client does, and it is the client that must show it.
    """

    MOST = 50  # questions kept waiting

    def __init__(self, trust: bool):
        self.trust = trust
        self._waiting: dict[str, tuple[str, str, Any]] = {}  # question id -> (the call, what was shown, steps left)
        self._lock = threading.Lock()

    def _way(self, ctx: Context) -> str:
        if self.trust or ctx.protocol_version is None:
            return ""
        can = ctx.client_capabilities.elicitation if ctx.client_capabilities else None
        if can is None or (can.form is None and can.url is not None):
            return ""
        if is_version_at_least(ctx.protocol_version, "2026-07-28"):
            return "later"
        return "now" if ctx.session.can_send_request else ""

    def later(self, ctx: Context) -> bool:
        return self._way(ctx) == "later"

    def now(self, ctx: Context, task: str = ""):
        if self._way(ctx) != "now":
            return None

        def ask(about: dict[str, Any]) -> bool:
            try:
                got = anyio.from_thread.run(ctx.session.elicit_form, question(about, task), NO_FIELDS, ctx.request_id)
            except Exception:  # noqa: BLE001 - no clear answer is a no
                return False
            return got.action == "accept"
        return ask

    def run(self, ctx: Context, call: list[Any], go, *, confirmed: bool, task: str = "") -> Any:
        """``go(held, ...)`` does the call, or with ``held`` what was left of it."""
        same = json.dumps(call, sort_keys=True, ensure_ascii=False)
        held, approved = None, ""
        if ctx.protocol_version is not None and ctx.request_state:
            with self._lock:
                was, shown, held = self._waiting.pop(ctx.request_state, ("", "", None))
            if was != same:
                return {"ok": False, "status": "error", "error": "that question is no longer open; nothing was done"}
            got = (ctx.input_responses or {}).get("approve")
            if getattr(got, "action", "") != "accept":
                return {"ok": False, "status": "declined", "note": "the user said no; that step was not done. Do not try it again "
                        "unless they ask for it", **({"session_id": call[1]} if call[0] == "act_step" else {})}
            approved = shown
        out = go(held, ask=self.now(ctx, task), approved=approved, confirmed=confirmed and self.trust)
        if out.get("status") != "approval_required" or not out.get("confirm"):
            return out
        left = out.pop("held", None)
        if left and self.later(ctx):
            key = secrets.token_hex(16)
            with self._lock:
                while len(self._waiting) >= self.MOST:
                    self._waiting.pop(next(iter(self._waiting)))
                self._waiting[key] = (same, binding(out["confirm"]), None if left is True else left)
            return InputRequiredResult(request_state=key, input_requests={"approve": ElicitRequest(params=ElicitRequestFormParams(
                message=question(out["confirm"], task), requested_schema=NO_FIELDS))})
        # stopped with the page shown: a retry of the step asks
        out["note"] = SHOW_AND_REPEAT if self.trust else CANNOT_ASK if not self._way(ctx) else (
            "this step was not done. Send it again if the user wants it: Compass will ask them")
        return out


NO_SESSIONS = {"ok": False, "status": "error", "error": "this server is shared over HTTP and was not started with "
               "--allow-sessions, so it does not use anyone's saved sign-in"}


def _default_mcp_memory_path(db_path: Path) -> Path:
    return db_path.with_name(f"{db_path.stem}-mcp.sqlite")


def build_mcp(
    connector: Connector | None,
    store: CompassStore,
    *,
    enable_llm: bool = False,
    model: str = "gpt-6.2-sol",
    allow_sessions: bool = True,
    trust_agent_confirm: bool = False,
    download_dir: str | None = None,
    browser: BrowserChoice | None = None,
    lookup_tools: bool = False,
    list_routes: bool = True,
):
    """Build the MCPServer exposing Compass v1 tools.

    ``lookup_tools``: also the older tools for lookups whose steps the client writes itself (``find_skill``, ``save_skill``, ...).
    ``act_start`` does lookups too, and every tool a client is told of costs it tokens in every turn.

    What commits is put to the user by this server, through their client. ``trust_agent_confirm`` takes the client model's
    word for their yes instead (``confirmed=true``), for clients that cannot ask.
    ``download_dir``: where files a task downloads are kept; without it they are read and deleted.
    ``list_routes``: name the saved routes to the client when it connects."""
    from mcp.server.mcpserver import MCPServer

    mcp = MCPServer("Compass", instructions=INSTRUCTIONS + (LOOKUP_INSTRUCTIONS if lookup_tools else ""))
    ways, listed = saved_ways(store) if list_routes else ("", set())
    asker = Asker(trust_agent_confirm)

    def _safe(fn, *args, **kwargs) -> dict[str, Any]:
        try:
            return fn(*args, **kwargs)
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}

    if lookup_tools:
        if connector is None:
            raise ValueError("lookup_tools requires a connector")
        lookup = mcp.tool(structured_output=True)

        @lookup
        def session_open(url: Annotated[str, Field(description="Public HTTP(S) URL to open in a browser session")]) -> dict[str, Any]:
            """Open a public page. Returns its visible `text` plus a `view` of clickable refs. Call find_skill first."""
            return _safe(connector.session_open, url)

        @lookup
        def page_read(
            session_id: Annotated[str, Field(description="Active session_id from session_open")],
            find: Annotated[str, Field(description="Optional phrase: return only the text around it (for long pages)")] = "",
        ) -> dict[str, Any]:
            """Re-read the open page: visible `text` plus a `view` of clickable refs."""
            return _safe(connector.page_read, session_id, find)

        @lookup
        def page_act(
            session_id: Annotated[str, Field(description="Active session_id")],
            action: Annotated[str, Field(description="One of: click, type, select, navigate, wait, close")],
            ref: Annotated[str, Field(description="Element ref like e1 for click/type/select")] = "",
            text: Annotated[str, Field(description="Text to type (password fields are blocked)")] = "",
            url: Annotated[str, Field(description="Destination URL for navigate")] = "",
            option: Annotated[str, Field(description="Option label/value for select")] = "",
        ) -> dict[str, Any]:
            """Perform a safe read-only navigation action on an open session."""
            return _safe(connector.page_act, session_id, action, ref=ref, text=text, url=url, option=option)

        @lookup
        def save_skill(
            session_id: Annotated[str, Field(description="Active session_id on the target site")],
            name: Annotated[str, Field(description="Short skill name")],
            intent: Annotated[str, Field(description="What this skill looks up (never store answers)")],
            inputs: Annotated[list[dict[str, Any]], Field(description="One {name: 'slot'} per {{slot}} used in the steps")],
            steps: Annotated[list[dict[str, Any]], Field(description=STEPS_HELP)],
            skill_id: Annotated[str, Field(description="Optional existing skill_id to version")] = "",
        ) -> dict[str, Any]:
            """Save how you just found an answer, so the next lookup on this site is one run_skill call. Never store the answer."""
            return _safe(
                connector.save_skill, session_id=session_id, name=name, intent=intent,
                inputs=inputs, steps=steps, skill_id=skill_id,
            )

        @lookup
        def find_skill(
            site: Annotated[str, Field(description="Site hostname, e.g. rubygems.org")],
            intent: Annotated[str, Field(description="Task or lookup intent to match")],
        ) -> dict[str, Any]:
            """Call this FIRST for any website lookup: returns saved skills for the site, with their inputs."""
            return _safe(connector.find_skill, site, intent)

        @lookup
        def run_skill(
            skill_id: Annotated[str, Field(description="skill_id returned by find_skill or save_skill")],
            inputs: Annotated[dict[str, str], Field(description="Slot values for this live lookup")],
        ) -> dict[str, Any]:
            """Replay a saved skill on a fresh live page and return the live-verified answer with evidence, or unsure."""
            return _safe(connector.run_skill, skill_id, inputs)

        @lookup
        def get_site_map(site: Annotated[str, Field(description="Site hostname")]) -> dict[str, Any]:
            """Return known page maps, learned skills, and recent failures for a site."""
            return _safe(connector.get_site_map, site)

        @lookup
        def report_failure(
            site: Annotated[str, Field(description="Site hostname")],
            intent: Annotated[str, Field(description="Task intent that failed")],
            reason: Annotated[str, Field(description="Concise failure reason")],
        ) -> dict[str, Any]:
            """Record a navigation or extraction failure for a site."""
            return _safe(connector.report_failure, site, intent, reason)

        @lookup
        def trace_get(trace_id: Annotated[str, Field(description="Trace ID from a prior run_skill call")]) -> dict[str, Any]:
            """Inspect one recorded execution trace by ID."""
            return _safe(connector.trace_get, trace_id)

    agent: dict[str, Any] = {}

    def _acts():
        if "a" not in agent:
            from compass.act_agent import AgentActions
            from compass.engine import Compass

            agent["a"] = AgentActions(Compass(store=store, model=model, browser=browser or ""), download_dir=download_dir, listed=listed)
        return agent["a"]

    def said(out: Any) -> Any:
        if not isinstance(out, dict):
            return out
        image = out.pop("image", None)
        return [as_text(brief(out)), Image(data=image, format="jpeg")] if image else as_text(brief(out))

    def act_start(
        ctx: Context,
        task: Annotated[str, Field(description="What to do on the site, in the user's own words, with every value it needs (names, search words, credentials)")],
        start_url: Annotated[str, Field(description="Address to start from. Go straight to a deeper one if you know it")] = "",
        allow_sends: Annotated[bool, Field(description="True only when the user approved sending data (signing in, submitting a form, adding to a cart). A step "
                                                       "that commits to something (buy, pay, post, send, delete, book) also needs the user's own yes: Compass "
                                                       "asks them itself, in this app. If it cannot, `note` says what to do. After \"declined\", do not try "
                                                       "again unless the user asks")] = False,
        values: Annotated[dict[str, str], Field(description="Always give these: every name, word and number of the task that a similar task would change, copied from it, "
                                                            "also the name beside a code: {\"airport\": \"LBA\", \"name\": \"Leeds Bradford\", \"year\": \"2024\"}")] = {},  # noqa: B006
        others: Annotated[list[dict[str, str]], Field(description="The same task for more things: the `values` of each, [{\"airport\": \"LHR\", ...}, ...]. Add its "
                                                                  "start_url when each has a page of its own whose address you know")] = [],  # noqa: B006
        look: Annotated[str, Field(description="Words you expect beside the answer (\"a | b\" for either): the page is searched for them")] = "",
        skill_id: Annotated[str, Field(description="Only from the saved ways or saved_routes: the one that does exactly this task. After saved_routes, \"new\" when none does")] = "",
        pieces: Annotated[list[dict[str, Any]], Field(description="Optional: [{piece_id, values}] from saved_pieces, in order, that do "
                                                                  "the first steps of this task; values holds one for each input, copied "
                                                                  "from the task")] = [],  # noqa: B006
        session: Annotated[str, Field(description="Optional: name of a sign-in the user saved for this site with `compass "
                                                  "login <address>` in their terminal. Use it only when the user asked to act from their "
                                                  "account; never ask them for a password to do it for them")] = "",
        confirmed: Annotated[bool, Field(description=CONFIRMED_HELP)] = False,
        continue_session: Annotated[str, Field(description="Optional: session_id kept open by a prior act_done(keep_open=True) "
                                                           "to continue on the exact live page without restarting")] = "",
        picture: Annotated[bool, Field(description="True when the user wants a picture of the page that shows the answer: the result's "
                                                   "picture is the path of a .png in the downloads folder")] = False,
    ) -> str | InputRequiredResult:
        """Do something or look something up on a website: always the first call. If the way is saved you get the answer at once: tell the user.
        Else you get the page (numbered elements, text) and a session_id. If this page already answers the task with no steps needed, you may
        answer the user directly (call act_done when you took act_step(s) or want to save a route for repeats). Otherwise act_step until the page
        shows the answer, then act_done to save the way. With `saved_steps`, a similar task's steps were already done with your values: often the
        answer is on this page. The same about several things ("the price of A, B and C") is one call, never one for each: the first in
        task and `values`, the rest in `others`; their answers come with the first one's."""
        if session and not allow_sessions:
            return said(dict(NO_SESSIONS))
        def go(_held, **yes):
            return _safe(_acts().start, task, start_url, allow_sends=allow_sends, skill_id=skill_id, values=values, session=session,
                         pieces=pieces, continue_session=continue_session, picture=picture, look=look, others=others, **yes)
        return said(asker.run(ctx, ["act_start", task, start_url, skill_id, values, session, others], go, confirmed=confirmed, task=task))

    @mcp.tool(structured_output=False)
    def act_step(
        ctx: Context,
        session_id: Annotated[str, Field(description="session_id from act_start")],
        steps: Annotated[list[dict[str, Any]], Field(description=ACT_STEPS_HELP)],
        confirmed: Annotated[bool, Field(description=CONFIRMED_HELP)] = False,
        resume: Annotated[bool, Field(description="Only when the hint of act_start offers it: steps is the one click the saved route could not "
                                                  "do, and the route then does the rest")] = False,
    ) -> str | InputRequiredResult:
        """Do steps on the open page, several in one call; Compass records and checks each one and returns the page as it is now, or only what changed on it."""
        def go(held, **yes):
            return _safe(_acts().step, session_id, steps if held is None else held, hold=asker.later(ctx), resume=resume, **yes)
        return said(asker.run(ctx, ["act_step", session_id, steps], go, confirmed=confirmed))

    @mcp.tool(structured_output=False)
    def act_done(
        session_id: Annotated[str, Field(description="session_id from act_start")],
        answer: Annotated[str, Field(description="Only the value the task asks for, as the page shows it (\"\" with a table)")] = "",
        evidence: Annotated[str, Field(description="One whole line copied from the page text that shows the answer")] = "",
        params: Annotated[list[dict[str, str]], Field(description="Only if act_start had no `values`, or to correct them: [{name, value}]")] = [],  # noqa: B006
        table: Annotated[dict[str, Any], Field(description=TABLE_HELP)] = {},  # noqa: B006
        keep_open: Annotated[bool, Field(description="True to keep the browser tab open for a follow-up act_start(continue_session=...)")] = False,
    ) -> str:
        """Finish: the evidence must be on the page. Saves the route so the next such task replays with no model."""
        return said(_safe(_acts().done, session_id, answer, evidence, params, table=table, keep_open=keep_open))

    @mcp.tool(structured_output=False)
    def act_close(session_id: Annotated[str, Field(description="session_id from act_start")]) -> str:
        """Give up on a session and close its browser."""
        return said(_safe(_acts().close, session_id))

    @mcp.tool(structured_output=False)
    def act_forget(skill_id: Annotated[str, Field(description="skill_id of the saved route, from the act_start result that replayed it")]) -> str:
        """Delete a saved route whose replay gave a wrong result, so the task is done afresh and saved again."""
        return said({"ok": True, "forgotten": store.forget(skill_id)})

    @mcp.tool(structured_output=True)
    def compass_stats() -> dict[str, Any]:
        """Skills saved and replayed through this MCP server (`mcp`), plus Python/CLI engine stats."""
        mcp_counts = connector.store.counts() if connector is not None else {"skills": 0, "replays": 0, "unsure": 0}
        return {"ok": True, "mcp": mcp_counts, **store.stats()}

    if enable_llm:
        @mcp.tool(structured_output=True)
        def compass_run(
            task: Annotated[str, Field(description="Question or read-only lookup task")],
            start_url: Annotated[str, Field(description="Public starting URL")] = "",
        ) -> dict[str, Any]:
            """Run Compass v1 (replay -> cold skill -> Browser Use fallback) and return verified live answer + evidence."""
            from compass.engine import Compass

            def _do() -> dict[str, Any]:
                eng = Compass(store=store, model=model, browser=browser or "")
                return eng.run(task, start_url).to_dict()

            return _safe(_do)

        @mcp.tool(structured_output=True)
        def compass_act(
            ctx: Context,
            task: Annotated[str, Field(description="Something to do on a site: click, type, choose, then report what it shows")],
            start_url: Annotated[str, Field(description="Address to start from")] = "",
            allow_sends: Annotated[bool, Field(description="True only when the user approved sending data (submitting a "
                                                           "form, logging in, adding to a cart). Otherwise such steps stop "
                                                           "and ask.")] = False,
            session: Annotated[str, Field(description="Optional: name of a sign-in the user saved for this site with `compass "
                                                      "login`. Use it only when the user asked to act from their account")] = "",
            confirmed: Annotated[bool, Field(description=CONFIRMED_HELP)] = False,
            enable_vision: Annotated[bool, Field(description="Optional: attach a bounded cropped image when a page exposes <canvas>/visual widgets")] = False,
        ) -> dict[str, Any]:
            """Do a browser task and remember the route; a repeat replays the saved steps with a check at every step."""
            from compass.engine import Compass

            if session and not allow_sessions:
                return dict(NO_SESSIONS)

            def _do() -> dict[str, Any]:
                eng = Compass(store=store, model=model, browser=browser or "")
                ask = asker.now(ctx, task)
                trusted = trust_agent_confirm and confirmed
                res = eng.act(task, start_url, commit_approved=allow_sends and trusted, session=session,
                              confirm=(ask or (lambda about: False)) if allow_sends and not trusted else None,
                              enable_vision=enable_vision, download_dir=download_dir)
                out = res.to_dict()
                if (res.metadata or {}).get("confirm") and ask is None:
                    out["note"] = SHOW_AND_REPEAT if trust_agent_confirm else (
                        "nothing was committed. Do this task with act_start and act_step instead: there Compass can ask the user"
                        if asker.later(ctx) else CANNOT_ASK)
                trace = (res.metadata or {}).get("trace") or {}
                out["steps"] = [{k: s.get(k) for k in ("verb", "value", "check", "ms")} | {"target": (s.get("target") or {}).get("name")}
                                for s in trace.get("steps") or []]
                if (res.metadata or {}).get("downloads"):
                    out["downloads"] = res.metadata["downloads"]
                return out

            return _safe(_do)

    # last, and the saved ways last in it: what a model provider keeps of the tools before a change is not paid for again
    mcp.tool(structured_output=False, description=inspect.getdoc(act_start) + ("\n" + ways if ways else ""))(act_start)
    return mcp


def build_http_app(
    connector: Connector | None,
    store: CompassStore,
    token: str,
    *,
    per_minute: int = 60,
    enable_llm: bool = False,
    model: str = "gpt-6.2-sol",
    allow_sessions: bool = False,
    trust_agent_confirm: bool = False,
    download_dir: str | None = None,
    browser: BrowserChoice | None = None,
    lookup_tools: bool = False,
):
    """Build Starlette streamable-HTTP app with bearer auth & rate limiting (PR #205)."""
    from contextlib import asynccontextmanager

    from atlas.compass.connector_server import BearerGate, RateLimiter
    from starlette.applications import Starlette
    from starlette.responses import JSONResponse
    from starlette.routing import Mount, Route

    if not token:
        raise ValueError("COMPASS_MCP_TOKEN (or --token) is required for HTTP mode")
    mcp = build_mcp(connector, store, enable_llm=enable_llm, model=model, allow_sessions=allow_sessions,
                    trust_agent_confirm=trust_agent_confirm, download_dir=download_dir, browser=browser, lookup_tools=lookup_tools,
                    list_routes=False)  # one server for many conversations: a list made now would soon be old
    mcp_app = mcp.streamable_http_app(streamable_http_path="/mcp", json_response=True, stateless_http=True)
    guarded = BearerGate(mcp_app, token, RateLimiter(per_minute))

    @asynccontextmanager
    async def lifespan(_app):
        async with mcp_app.router.lifespan_context(mcp_app):
            yield

    async def health(_request):
        return JSONResponse({"ok": True, "service": "compass-v1-mcp", "llm_enabled": enable_llm})

    return Starlette(routes=[Route("/health", health), Mount("/", app=guarded)], lifespan=lifespan)


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="compass-mcp", description="Compass v1 MCP server (stdio by default, or --http).")
    parser.add_argument("--db", default="", help="Path to local SQLite DB (default: ~/.compass/compass.db)")
    parser.add_argument("--http", action="store_true", help="Serve streamable HTTP instead of stdio")
    parser.add_argument("--host", default=os.environ.get("COMPASS_MCP_HOST", "127.0.0.1"))
    parser.add_argument("--port", type=int, default=int(os.environ.get("COMPASS_MCP_PORT", "8765")))
    parser.add_argument("--token", default=os.environ.get("COMPASS_MCP_TOKEN", ""), help="Bearer token for --http mode")
    parser.add_argument("--rate-limit", type=int, default=int(os.environ.get("COMPASS_MCP_RATE_LIMIT", "60")))
    parser.add_argument(
        "--enable-llm",
        action="store_true",
        default=os.environ.get("COMPASS_MCP_ENABLE_LLM", "").lower() in ("1", "true", "yes"),
        help="Also expose compass_run and compass_act (uses OPENAI_API_KEY). Default is 100%% model-free.",
    )
    parser.add_argument("--allow-sessions", action="store_true",
                        help="With --http: let whoever holds the token use the sign-ins saved on this machine (stdio always can)")
    parser.add_argument("--lookup-tools", action="store_true",
                        help="Also offer find_skill, save_skill, run_skill and the other tools for lookups whose steps the agent writes "
                             "itself, with those saved by Compass 1.2 and before. act_start does lookups without them")
    parser.add_argument("--trust-agent-confirm", action="store_true",
                        help="Let the agent say that you approved a purchase, post or deletion (confirmed=true), instead of Compass "
                             "asking you. For apps that cannot show Compass's question")
    parser.add_argument("--no-route-list", action="store_true",
                        help="Do not name your saved routes (site and task, without the values) to the agent when a conversation starts")
    parser.add_argument("--downloads", default=os.environ.get("COMPASS_DOWNLOADS", ""), metavar="DIR",
                        help="Folder for the files a task downloads (default: ~/.compass/downloads; with --http they are read, then deleted)")
    parser.add_argument("--model", default=os.environ.get("COMPASS_MODEL", "gpt-6.2-sol"))
    add_browser_flags(parser)
    args = parser.parse_args(argv)
    if args.http and not args.token:
        parser.error("--http requires --token (or COMPASS_MCP_TOKEN)")
    browser = browser_from(parser, args)

    db_path = Path(args.db) if args.db else default_db_path()
    store = CompassStore(db_path)
    pages = connector = None
    if args.lookup_tools:
        from atlas.compass.connector import Connector, PlaywrightPort
        from atlas.compass.memory_store import MemoryStore

        mem_store = MemoryStore(_default_mcp_memory_path(db_path))
        pages = PlaywrightPort(browser)
        connector = Connector(mem_store, pages)

    try:
        if args.http:
            import uvicorn

            app = build_http_app(
                connector,
                store,
                args.token,
                per_minute=args.rate_limit,
                enable_llm=args.enable_llm,
                model=args.model,
                allow_sessions=args.allow_sessions,
                trust_agent_confirm=args.trust_agent_confirm,
                download_dir=args.downloads or None,
                browser=browser,
                lookup_tools=args.lookup_tools,
            )
            uvicorn.run(app, host=args.host, port=args.port)
        else:
            mcp = build_mcp(connector, store, enable_llm=args.enable_llm, model=args.model,
                            trust_agent_confirm=args.trust_agent_confirm, browser=browser, lookup_tools=args.lookup_tools,
                            download_dir=args.downloads or str(default_db_path().parent / "downloads"),
                            list_routes=not args.no_route_list)
            mcp.run()
    finally:
        if pages is not None:
            pages.close_all()
        store.close()


if __name__ == "__main__":
    main()
