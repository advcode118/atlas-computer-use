"""Stdio MCP server exposing hardened Atlas Compass interactive sessions."""
from __future__ import annotations

import argparse
import logging
import sys
from typing import Any

from .mcp_session import CompassMCPPolicy, CompassSessionManager, add_policy_arguments, policy_from_args

try:  # MCP 2.x
    from mcp.server.mcpserver import MCPServer as _ServerClass
except ImportError:  # pragma: no cover - compatibility with MCP 1.x installations
    from mcp.server.fastmcp import FastMCP as _ServerClass  # type: ignore[no-redef]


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
) -> Any:
    """Create an MCP server with all Compass tools registered.

    The manager/policy boundary is constructed outside the tools so a host agent can never use
    tool arguments to widen server scope, select another leaf model, or enable commit approval.
    """
    manager = manager or CompassSessionManager(policy or CompassMCPPolicy())
    server = _ServerClass(name=name)

    def compass_start_session(
        goal: str,
        commit_approved: bool = False,
        granted_hosts: list[str] | None = None,
        granted_auth_states: list[str] | None = None,
        max_steps: int | None = None,
        max_time_s: float | None = None,
        plan_reuse: bool = True,
        replay_cached_plan: bool = True,
        max_finish_repairs: int | None = None,
        metadata: dict[str, Any] | None = None,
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

    def compass_inspect_site(session_id: str, host: str, auth_state: str | None = None,
                             step_id: str | None = None) -> dict[str, Any]:
        return manager.execute_action(session_id, _action(
            "inspect_site", step_id, host=host, auth_state=auth_state))

    def compass_ensure_map(session_id: str, host: str, start_url: str | None = None,
                           stale: bool = False, auth_state: str | None = None,
                           step_id: str | None = None) -> dict[str, Any]:
        return manager.execute_action(session_id, _action(
            "ensure_map", step_id, host=host, start_url=start_url, stale=stale, auth_state=auth_state))

    def compass_call_action(session_id: str, action_id: str | None = None,
                            params: dict[str, Any] | None = None,
                            depends_on: list[str] | None = None,
                            auth_state: str | None = None,
                            session: str | None = None,
                            step_id: str | None = None,
                            stored_action_id: str | None = None) -> dict[str, Any]:
        """Call a verified stored action by its canonical ``action_id``.

        ``stored_action_id`` remains accepted as a backward-compatible alias for older hosts.
        Use the ``action_id`` and ``params`` shape shown by ``untrusted_data.callable_actions``.
        """
        if action_id is None:
            action_id = stored_action_id
        elif stored_action_id is not None and stored_action_id != action_id:
            raise ValueError("action_id and stored_action_id disagree")
        if action_id is None:
            raise ValueError("action_id is required")
        return manager.execute_action(session_id, _action(
            "call_action", step_id, action_id=action_id, params=params or {},
            depends_on=depends_on, auth_state=auth_state, session=session))

    def compass_create_action(session_id: str, site: str, task: str,
                              params: dict[str, Any], start_url: str | None = None,
                              task_kind: str = "extract_value",
                              output_schema: dict[str, Any] | None = None,
                              postcondition: dict[str, Any] | None = None,
                              auth_state: str | None = None,
                              session: str | None = None,
                              depends_on: list[str] | None = None,
                              step_id: str | None = None) -> dict[str, Any]:
        return manager.execute_action(session_id, _action(
            "create_action", step_id, site=site, task=task, params=params, start_url=start_url,
            task_kind=task_kind, output_schema=output_schema, postcondition=postcondition,
            auth_state=auth_state, session=session, depends_on=depends_on))

    def compass_run_step(session_id: str, task: str, site: str | None = None,
                         start_url: str | None = None,
                         task_kind: str = "extract_value",
                         effect_class: str = "read_only",
                         output_schema: dict[str, Any] | None = None,
                         postcondition: dict[str, Any] | None = None,
                         session: str | None = None,
                         auth_state: str | None = None,
                         depends_on: list[str] | None = None,
                         step_id: str | None = None) -> dict[str, Any]:
        return manager.execute_action(session_id, _action(
            "run_step", step_id, task=task, site=site, start_url=start_url, task_kind=task_kind,
            effect_class=effect_class, output_schema=output_schema, postcondition=postcondition,
            session=session, auth_state=auth_state, depends_on=depends_on))

    def compass_compute(session_id: str, expression: str,
                        inputs: dict[str, Any] | None = None,
                        depends_on: list[str] | None = None,
                        step_id: str | None = None) -> dict[str, Any]:
        return manager.execute_action(session_id, _action(
            "compute", step_id, expression=expression, inputs=inputs or {}, depends_on=depends_on))

    def compass_finish(session_id: str, result: Any, sources: list[str],
                       depends_on: list[str] | None = None,
                       step_id: str | None = None) -> dict[str, Any]:
        return manager.execute_action(session_id, _action(
            "finish", step_id or "finish", result=result, sources=sources,
            depends_on=depends_on or list(sources)))

    def compass_abstain(session_id: str, reason: str, result: Any = None,
                        sources: list[str] | None = None,
                        depends_on: list[str] | None = None,
                        step_id: str | None = None) -> dict[str, Any]:
        return manager.execute_action(session_id, _action(
            "abstain", step_id or "abstain", result=result, reason=reason,
            sources=sources or [], depends_on=depends_on or list(sources or [])))

    def compass_session_status(session_id: str) -> dict[str, Any]:
        return manager.session_status(session_id)

    def compass_close_session(session_id: str) -> dict[str, Any]:
        return manager.close_session(session_id)

    tools = [
        (compass_start_session, "compass_start_session",
         "Start a fail-closed Compass session; on active sessions check untrusted_data.callable_actions first and prefer verified action reuse."),
        (compass_inspect_site, "compass_inspect_site",
         "Inspect Atlas's local site/action inventory without model calls; use untrusted_data.callable_actions cards and their action_id values."),
        (compass_ensure_map, "compass_ensure_map",
         "Ensure a robots-aware Atlas map exists for a host through Compass's normal action pipeline."),
        (compass_call_action, "compass_call_action",
         "Call a verified stored parameterized Atlas action by canonical action_id (stored_action_id is a legacy alias) with full receipt auditing."),
        (compass_create_action, "compass_create_action",
         "Create and verify a reusable parameterized Atlas action."),
        (compass_run_step, "compass_run_step",
         "Execute one verified Atlas leaf step; writes remain gated by Compass and server policy."),
        (compass_compute, "compass_compute",
         "Evaluate a deterministic safe expression over verified prior step outputs."),
        (compass_finish, "compass_finish",
         "Finish with a grounded result; ungrounded attempts return typed repair diagnostics when bounded."),
        (compass_abstain, "compass_abstain",
         "Terminate without inventing ungrounded or unverified facts."),
        (compass_session_status, "compass_session_status",
         "Inspect session status, verified receipts, diagnostics, spend, hosts, references, and budgets."),
        (compass_close_session, "compass_close_session",
         "Close and release an interactive Compass session."),
    ]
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
