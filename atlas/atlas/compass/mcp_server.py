"""Stdio MCP server exposing hardened Atlas Compass interactive sessions."""
from __future__ import annotations

import argparse
import json
import logging
import os
import sys
from typing import Annotated, Any, Literal

from anyio.abc import ObjectReceiveStream, ObjectSendStream
from mcp import types as mcp_types
from mcp.server.stdio import stdio_server
from mcp.shared.message import SessionMessage
from pydantic import Field

from .mcp_session import (MAX_MCP_RESPONSE_BYTES, CompassMCPPolicy, CompassSessionManager, _canonical_solve_input,
                          add_policy_arguments, policy_from_args)

try:  # MCP 2.x
    from mcp.server.mcpserver import MCPServer as _ServerClass
except ImportError:  # pragma: no cover - compatibility with MCP 1.x installations
    from mcp.server.fastmcp import FastMCP as _ServerClass  # type: ignore[no-redef]

SessionId = Annotated[str, Field(description="Session id from compass_start_goal.")]
StepId = Annotated[str | None, Field(description="Optional unique step id (referenced via @<step_id>.output).")]
DependsOn = Annotated[list[str] | None, Field(description="Prior step ids this step depends on.")]
AuthState = Annotated[str | None, Field(description="Optional allowed named Atlas auth state (never secrets).")]
BrowserSession = Annotated[str | None, Field(description="Optional reusable browser-session label for stateful steps.")]
TaskKind = Annotated[Literal["extract_value", "extract_records", "navigate", "mutate"], Field(description="extract_value|extract_records|navigate|mutate")]
EffectClass = Annotated[Literal["read_only", "session_write", "external_commit"], Field(description="read_only|session_write|external_commit")]


def _rpc_error(request_id, code, message):
    if len(json.dumps(request_id).encode("ascii")) > 128:
        request_id = None
    error = mcp_types.JSONRPCError(jsonrpc="2.0", id=request_id,
                                   error=mcp_types.ErrorData(code=code, message=message))
    return SessionMessage(error)


class _FrameWriter(ObjectSendStream):
    def __init__(self, stream):
        self.stream = stream

    async def send(self, value):
        message = value.message
        frame = message.model_dump_json(by_alias=True, exclude_unset=True)
        if len((frame + os.linesep).encode("utf-8")) > MAX_MCP_RESPONSE_BYTES:
            request_id = getattr(getattr(message, "root", message), "id", None)
            value = _rpc_error(request_id, -32000, "MCP response exceeds 64 KiB")
        await self.stream.send(value)

    async def aclose(self):
        await self.stream.aclose()


class _FrameReader(ObjectReceiveStream):
    def __init__(self, stream, writer):
        self.stream, self.writer = stream, writer

    async def receive(self):
        while True:
            value = await self.stream.receive()
            if isinstance(value, SessionMessage):
                message = getattr(value.message, "root", value.message)
                if isinstance(message, mcp_types.JSONRPCRequest):
                    if len(json.dumps(message.id).encode("ascii")) > 128:
                        # Echoing an inadmissible id could exceed the entire frame budget.
                        await self.writer.send(_rpc_error(None, -32600, "JSON-RPC id exceeds 128 encoded bytes"))
                        continue
            return value

    async def aclose(self):
        await self.stream.aclose()


class _CompassServer(_ServerClass):
    expected_solve_input_json = None

    async def call_tool(self, name, arguments, *args, **kwargs):
        if self.expected_solve_input_json is not None:
            if name != "compass_solve_goal" or _canonical_solve_input(arguments) != self.expected_solve_input_json:
                raise ValueError("solve_input_mismatch: arguments differ from operator input")
        return await super().call_tool(name, arguments, *args, **kwargs)

    async def run_stdio_async(self):
        async with stdio_server() as (read, write):
            server = getattr(self, "_lowlevel_server", None) or self._mcp_server
            writer = _FrameWriter(write)
            await server.run(_FrameReader(read, writer), writer, server.create_initialization_options())


def _add_tool(server: Any, fn: Any, *, name: str, description: str) -> None:
    """Register one structured tool on MCP 2.x, degrading cleanly on MCP 1.x."""
    try:
        server.add_tool(fn, name=name, description=description, structured_output=True)
    except TypeError:  # pragma: no cover - FastMCP 1.x has no structured_output switch
        server.add_tool(fn, name=name, description=description)


def _action(action_type: str, step_id: str | None, **fields: Any) -> dict[str, Any]:
    payload = {"type": action_type, **fields}
    if step_id:
        payload["id"] = step_id
    return {key: value for key, value in payload.items() if value is not None}


def create_mcp_server(
    policy: CompassMCPPolicy | None = None,
    *,
    manager: CompassSessionManager | None = None,
    name: str = "atlas-compass",
    autonomous_only: bool | None = None,
) -> Any:
    """Create an MCP server with Compass tools registered.

    The manager/policy boundary is constructed outside the tools so a host agent can never use
    tool arguments to widen server scope, select another leaf model, or enable commit approval.
    In autonomous-only mode only ``compass_solve_goal`` is exposed; the default surface is unchanged.
    """
    if manager is None:
        manager = CompassSessionManager(policy or CompassMCPPolicy(autonomous_only=autonomous_only or False))
    manager_policy = getattr(manager, "policy", None)
    if policy is not None and policy != manager_policy:
        raise ValueError("server policy conflicts with manager policy")
    effective = bool(getattr(manager_policy, "autonomous_only", False))
    if autonomous_only is not None and autonomous_only is not effective:
        raise ValueError("autonomous_only conflicts with manager policy")
    autonomous_only = effective
    server = _CompassServer(name=name)
    server.expected_solve_input_json = getattr(manager_policy, "expected_solve_input_json", None)

    def compass_start_goal(
        goal: Annotated[str, Field(description="User's complete web-evidence goal.")],
        commit_approved: Annotated[bool, Field(description="True only if user explicitly approved external commits.")] = False,
        granted_hosts: Annotated[list[str] | None, Field(description="Allowed hosts (can narrow, never widen server cap).")] = None,
        granted_auth_states: Annotated[list[str] | None, Field(description="Optional allowed named auth states.")] = None,
        max_steps: Annotated[int | None, Field(description="Optional step cap.")] = None,
        max_time_s: Annotated[float | None, Field(description="Optional wall-time cap (s).")] = None,
        plan_reuse: Annotated[bool, Field(description="Allow verified read-only plan reuse.")] = True,
        replay_cached_plan: Annotated[bool, Field(description="Try cached plan replay first.")] = True,
        max_finish_repairs: Annotated[int | None, Field(description="Optional finish-repair cap.")] = None,
        metadata: Annotated[dict[str, Any] | None, Field(description="Optional non-secret metadata.")] = None,
    ) -> dict[str, Any]:
        return manager.start_session(
            goal=goal,
            commit_approved=commit_approved,
            granted_hosts=granted_hosts,
            granted_auth_states=granted_auth_states,
            max_steps=max_steps,
            max_time_s=max_time_s,
            plan_reuse=plan_reuse,
            replay_cached_plan=replay_cached_plan,
            max_finish_repairs=max_finish_repairs,
            metadata=metadata,
        )

    def compass_solve_goal(
        goal: Annotated[str, Field(description="User's complete web-evidence goal to solve autonomously.")],
        commit_approved: Annotated[bool, Field(description="True only if user explicitly approved external commits.")] = False,
        granted_hosts: Annotated[list[str] | None, Field(description="Allowed hosts (can narrow, never widen server cap).")] = None,
        granted_auth_states: Annotated[list[str] | None, Field(description="Optional allowed named auth states.")] = None,
        max_steps: Annotated[int | None, Field(description="Optional step cap.")] = None,
        max_time_s: Annotated[float | None, Field(description="Optional wall-time cap (s).")] = None,
        plan_reuse: Annotated[bool, Field(description="Allow verified autonomous read-only plan reuse.")] = True,
        max_finish_repairs: Annotated[int | None, Field(description="Optional finish-repair cap.")] = None,
        metadata: Annotated[dict[str, Any] | None, Field(description="Optional non-secret metadata.")] = None,
    ) -> dict[str, Any]:
        # MCP 2.x runs synchronous tool functions on worker threads (FuncMetadata.call_fn uses
        # anyio.to_thread.run_sync), so no manual executor is needed here.  A client timeout cannot
        # hard-kill that worker; enforcement comes from Compass's server-side hard time/step budgets.
        return manager.solve_goal(
            goal=goal,
            commit_approved=commit_approved,
            granted_hosts=granted_hosts,
            granted_auth_states=granted_auth_states,
            max_steps=max_steps,
            max_time_s=max_time_s,
            plan_reuse=plan_reuse,
            max_finish_repairs=max_finish_repairs,
            metadata=metadata,
        )

    def compass_inspect_site(
        session_id: SessionId,
        host: Annotated[str, Field(description="Canonical host (e.g. example.com).")],
        auth_state: AuthState = None,
        step_id: StepId = None,
    ) -> dict[str, Any]:
        return manager.execute_action(session_id, _action(
            "inspect_site", step_id, host=host, auth_state=auth_state))

    def compass_ensure_map(
        session_id: SessionId,
        host: Annotated[str, Field(description="Canonical host to map (read-only).")],
        start_url: Annotated[str | None, Field(description="Optional same-host entry URL.")] = None,
        stale: Annotated[bool, Field(description="True only to refresh a known-stale map.")] = False,
        auth_state: AuthState = None,
        step_id: StepId = None,
    ) -> dict[str, Any]:
        return manager.execute_action(session_id, _action(
            "ensure_map", step_id, host=host, start_url=start_url, stale=stale, auth_state=auth_state))

    def compass_call_action(
        session_id: SessionId,
        action_id: Annotated[str, Field(description="Canonical action_id from callable_actions or created_action.")],
        params: Annotated[dict[str, Any] | None, Field(description="Parameter dict matching the action card.")] = None,
        depends_on: DependsOn = None,
        auth_state: AuthState = None,
        session: BrowserSession = None,
        step_id: StepId = None,
    ) -> dict[str, Any]:
        return manager.execute_action(session_id, _action(
            "call_action", step_id, action_id=action_id, params=params or {},
            depends_on=depends_on, auth_state=auth_state, session=session))

    def compass_create_action(
        session_id: SessionId,
        site: Annotated[str, Field(description="Canonical host.")],
        task: Annotated[str, Field(description="Raw data-returning donor task with donor param values verbatim.")],
        params: Annotated[dict[str, Any], Field(description="Reusable param names -> verbatim donor values.")],
        start_url: Annotated[str | None, Field(description="Optional same-host entry URL.")] = None,
        task_kind: TaskKind = "extract_value",
        output_schema: Annotated[dict[str, Any] | None, Field(description="Optional output JSON schema.")] = None,
        postcondition: Annotated[dict[str, Any] | None, Field(description="Optional postcondition.")] = None,
        auth_state: AuthState = None,
        session: BrowserSession = None,
        depends_on: DependsOn = None,
        step_id: StepId = None,
    ) -> dict[str, Any]:
        return manager.execute_action(session_id, _action(
            "create_action", step_id, site=site, task=task, params=params, start_url=start_url,
            task_kind=task_kind, output_schema=output_schema, postcondition=postcondition,
            auth_state=auth_state, session=session, depends_on=depends_on))

    def compass_run_step(
        session_id: SessionId,
        task: Annotated[str, Field(description="Atomic raw-fact leaf task (do arithmetic/filtering in compass_compute).")],
        site: Annotated[str | None, Field(description="Canonical host (optional if start_url given).")] = None,
        start_url: Annotated[str | None, Field(description="Optional same-host entry URL.")] = None,
        task_kind: TaskKind = "extract_value",
        effect_class: EffectClass = "read_only",
        output_schema: Annotated[dict[str, Any] | None, Field(description="Optional output JSON schema.")] = None,
        postcondition: Annotated[dict[str, Any] | None, Field(description="Optional postcondition.")] = None,
        session: BrowserSession = None,
        auth_state: AuthState = None,
        depends_on: DependsOn = None,
        step_id: StepId = None,
    ) -> dict[str, Any]:
        return manager.execute_action(session_id, _action(
            "run_step", step_id, task=task, site=site, start_url=start_url, task_kind=task_kind,
            effect_class=effect_class, output_schema=output_schema, postcondition=postcondition,
            session=session, auth_state=auth_state, depends_on=depends_on))

    def compass_run_batch(
        session_id: SessionId,
        actions: Annotated[list[dict[str, Any]], Field(description="List of independent read-only run_step/call_action/ensure_map dicts with explicit type.")],
    ) -> dict[str, Any]:
        return manager.execute_batch(session_id, actions)

    def compass_compute(
        session_id: SessionId,
        expression: Annotated[str, Field(description="Deterministic expression over inputs, e.g. date_diff_days(date_iso(a), date_iso(b)).")],
        inputs: Annotated[dict[str, Any] | None, Field(description="Dict binding names to @step.output refs (bind extracted values via @refs, never copied literals, so output stays grounded for compass_finish).")] = None,
        depends_on: DependsOn = None,
        step_id: StepId = None,
    ) -> dict[str, Any]:
        return manager.execute_action(session_id, _action(
            "compute", step_id, expression=expression, inputs=inputs or {}, depends_on=depends_on))

    def compass_finish(
        session_id: SessionId,
        result: Annotated[Any, Field(description="Compact JSON answer using ONLY @step_id.output refs (no copied literals).")],
        sources: Annotated[list[str], Field(description="Grounding evidence/compute step ids.")],
        depends_on: DependsOn = None,
        step_id: StepId = None,
    ) -> dict[str, Any]:
        return manager.execute_action(session_id, _action(
            "finish", step_id or "finish", result=result, sources=sources,
            depends_on=depends_on or list(sources)))

    def compass_abstain(
        session_id: SessionId,
        reason: Annotated[str, Field(description="Evidence-based reason goal cannot be answered safely/verifiably.")],
        result: Annotated[Any, Field(description="Pass None unless every field is grounded in verified @refs.")] = None,
        sources: Annotated[list[str] | None, Field(description="Evidence step ids for partial/absence claims.")] = None,
        depends_on: DependsOn = None,
        step_id: StepId = None,
    ) -> dict[str, Any]:
        return manager.execute_action(session_id, _action(
            "abstain", step_id or "abstain", result=result, reason=reason,
            sources=sources or [], depends_on=depends_on or list(sources or [])))

    def compass_status(session_id: SessionId) -> dict[str, Any]:
        return manager.session_status(session_id)

    def compass_close_session(session_id: SessionId) -> dict[str, Any]:
        return manager.close_session(session_id)

    tools = [
        (compass_start_goal, "compass_start_goal",
         "Start a Compass goal session (checks commit gates & plan cache; returns callable_actions)."),
        (compass_solve_goal, "compass_solve_goal",
         "Autonomously solve a complete Compass goal; one terminal trust-separated response, no interactive session."),
        (compass_inspect_site, "compass_inspect_site",
         "Read local capability inventory for one host (0 LLM calls)."),
        (compass_ensure_map, "compass_ensure_map",
         "Ensure a read-only robots-aware site map exists (0 LLM calls)."),
        (compass_call_action, "compass_call_action",
         "Invoke a verified reusable Atlas action by exact action_id with variable params."),
        (compass_create_action, "compass_create_action",
         "Create and verify a reusable parameterized action for raw data extraction."),
        (compass_run_step, "compass_run_step",
         "Run one atomic leaf step (raw facts only; independent read-only calls run concurrently)."),
        (compass_run_batch, "compass_run_batch",
         "Execute independent read-only run_step/call_action/ensure_map actions concurrently."),
        (compass_compute, "compass_compute",
         "Deterministic computation over @refs. Helpers: len, sum, min, max, sorted, round, abs, int, float, str, bool, list, replace, strip, lstrip, rstrip, removeprefix, removesuffix, startswith, endswith, split, lower, upper, join, first, get, where, pluck, any, all, date_iso, date_diff_days. Use get(row,'k',None), not row.get()."),
        (compass_finish, "compass_finish",
         "Finish with fully grounded @step/@calc refs and sources (no copied literals)."),
        (compass_abstain, "compass_abstain",
         "Abstain cleanly when absent, blocked, unverified, or unsafe (pass result=None unless fully grounded)."),
        (compass_status, "compass_status",
         "Inspect session status, budgets, available_finish_refs, and receipts."),
        (compass_close_session, "compass_close_session",
         "Close and release a Compass session."),
    ]
    if autonomous_only:
        tools = [row for row in tools if row[1] == "compass_solve_goal"]
    for fn, tool_name, description in tools:
        _add_tool(server, fn, name=tool_name, description=description)
    return server


def run_stdio_server(policy: CompassMCPPolicy) -> int:
    logging.basicConfig(stream=sys.stderr, level=logging.WARNING)
    manager = CompassSessionManager(policy)
    server = create_mcp_server(manager=manager)
    exit_code = 0
    try:
        server.run(transport="stdio")
    except KeyboardInterrupt:
        pass
    except Exception as e:  # noqa: BLE001 - stderr only; stdout is reserved for JSON-RPC frames
        print(f"atlas compass MCP server failed: {type(e).__name__}: {str(e)[:240]}", file=sys.stderr)
        exit_code = 2
    finally:
        manager.close_all()
        try:
            from .. import scriptgen as _sg  # noqa: PLC0415
            _sg.drain_compile_threads(timeout_s=3.0)
        except Exception:  # noqa: BLE001 - best-effort compile flush on shutdown
            pass
    return exit_code


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m atlas.compass.mcp_server")
    add_policy_arguments(parser)
    args = parser.parse_args(argv)
    try:
        policy = policy_from_args(args)
    except (TypeError, ValueError) as e:
        parser.error(str(e))
    return run_stdio_server(policy)


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
