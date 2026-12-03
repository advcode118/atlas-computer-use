"""Stdio MCP server exposing hardened Atlas Compass interactive sessions."""
from __future__ import annotations

import argparse
import logging
import sys
from typing import Annotated, Any, Literal

from pydantic import Field

from .mcp_session import CompassMCPPolicy, CompassSessionManager, add_policy_arguments, policy_from_args

try:  # MCP 2.x
    from mcp.server.mcpserver import MCPServer as _ServerClass
except ImportError:  # pragma: no cover - compatibility with MCP 1.x installations
    from mcp.server.fastmcp import FastMCP as _ServerClass  # type: ignore[no-redef]

SessionId = Annotated[str, Field(description="Session id returned by compass_start_goal.")]
StepId = Annotated[str | None, Field(
    description="Optional unique client-chosen step id such as 'read-1'. Finish and compute references use @<step_id>.output."
)]
DependsOn = Annotated[list[str] | None, Field(
    description="Ids of prior steps whose outputs or ordering this step depends on. Include all data dependencies."
)]
AuthState = Annotated[str | None, Field(
    description="Optional named Atlas auth state already allowed by the server and granted to this session. Never pass credentials."
)]
BrowserSession = Annotated[str | None, Field(
    description="Optional reusable browser-session label for stateful leaf work. Not the Compass MCP session_id."
)]
TaskKind = Annotated[Literal["extract_value", "extract_records", "navigate", "mutate"], Field(
    description="Leaf output kind: extract_value, extract_records, navigate, or mutate."
)]
EffectClass = Annotated[Literal["read_only", "session_write", "external_commit"], Field(
    description="Declared effect: read_only, session_write, or external_commit. Never understate an effect; commit gates are fail-closed."
)]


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

    def compass_start_goal(
        goal: Annotated[str, Field(
            description="The user's complete web-evidence goal, including requested output shape, freshness, host, and approval constraints."
        )],
        commit_approved: Annotated[bool, Field(
            description="True only when the user explicitly approved the external commit in this conversation. The server may still force approval off."
        )] = False,
        granted_hosts: Annotated[list[str] | None, Field(
            description="Optional host names the caller grants for this goal. This can narrow, never widen, the server --allow-host cap."
        )] = None,
        granted_auth_states: Annotated[list[str] | None, Field(
            description="Optional named auth states granted for this goal. They must already be allowed by server policy; never pass secrets."
        )] = None,
        max_steps: Annotated[int | None, Field(
            description="Optional positive per-session step budget, capped by the server ceiling."
        )] = None,
        max_time_s: Annotated[float | None, Field(
            description="Optional positive per-session wall-time budget in seconds, capped by the server ceiling."
        )] = None,
        plan_reuse: Annotated[bool, Field(
            description="Whether verified read-only goal-plan reuse is allowed for this session; the server can still disable it."
        )] = True,
        replay_cached_plan: Annotated[bool, Field(
            description="Whether to attempt a verified cached-plan replay before opening an interactive session."
        )] = True,
        max_finish_repairs: Annotated[int | None, Field(
            description="Optional non-negative bound on finish-wiring repairs, capped by the server ceiling."
        )] = None,
        metadata: Annotated[dict[str, Any] | None, Field(
            description="Optional small JSON object of user/task metadata. Do not include credentials or secrets."
        )] = None,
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

    def compass_inspect_site(
        session_id: SessionId,
        host: Annotated[str, Field(description="Canonical host or auth-qualified host key to inspect, for example example.com.")],
        auth_state: AuthState = None,
        step_id: StepId = None,
    ) -> dict[str, Any]:
        return manager.execute_action(session_id, _action(
            "inspect_site", step_id, host=host, auth_state=auth_state))

    def compass_ensure_map(
        session_id: SessionId,
        host: Annotated[str, Field(description="Canonical host to map. Mapping is robots-aware and read-only.")],
        start_url: Annotated[str | None, Field(
            description="Optional same-host entry URL. If omitted, Compass uses the mapped or default host root."
        )] = None,
        stale: Annotated[bool, Field(
            description="True only when existing map evidence is known or suspected stale and one refresh is needed."
        )] = False,
        auth_state: AuthState = None,
        step_id: StepId = None,
    ) -> dict[str, Any]:
        return manager.execute_action(session_id, _action(
            "ensure_map", step_id, host=host, start_url=start_url, stale=stale, auth_state=auth_state))

    def compass_call_action(
        session_id: SessionId,
        action_id: Annotated[str, Field(
            description="Canonical action_id copied exactly from untrusted_data.callable_actions or created_action."
        )],
        params: Annotated[dict[str, Any] | None, Field(
            description="JSON object of variable parameter values keyed by the action card's params fields; use example_params only as shape guidance."
        )] = None,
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
        site: Annotated[str, Field(description="Canonical host on which the reusable action is created and stored.")],
        task: Annotated[str, Field(
            description="Medium-grain data-returning donor task containing each declared parameter value verbatim. Do not include arithmetic or ranking."
        )],
        params: Annotated[dict[str, Any], Field(
            description="Declared reusable parameter names mapped to their donor values. Every scalar donor value must appear verbatim in task or start_url."
        )],
        start_url: Annotated[str | None, Field(
            description="Optional same-host entry URL for the donor task; include the donor parameter there when it is URL-bound."
        )] = None,
        task_kind: TaskKind = "extract_value",
        output_schema: Annotated[dict[str, Any] | None, Field(
            description="Optional output contract describing expected fields/types for the action's raw extracted data."
        )] = None,
        postcondition: Annotated[dict[str, Any] | None, Field(
            description="Optional machine-checkable postcondition contract for the leaf output or final page state."
        )] = None,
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
        task: Annotated[str, Field(
            description="Atomic one-off leaf task. Extract raw page facts only; do arithmetic, filtering, ranking, and comparison in compass_compute."
        )],
        site: Annotated[str | None, Field(description="Canonical host for the step; optional when start_url supplies the host.")] = None,
        start_url: Annotated[str | None, Field(description="Optional same-host entry URL for the leaf step.")] = None,
        task_kind: TaskKind = "extract_value",
        effect_class: EffectClass = "read_only",
        output_schema: Annotated[dict[str, Any] | None, Field(
            description="Optional output contract describing expected raw extraction fields/types."
        )] = None,
        postcondition: Annotated[dict[str, Any] | None, Field(
            description="Optional machine-checkable postcondition contract for the leaf output or final page state."
        )] = None,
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
        actions: Annotated[list[dict[str, Any]], Field(
            description=(
                "Independent read-only actions to execute as one batch. Each item is the same action object accepted "
                "by compass_run_step/compass_call_action/compass_ensure_map, with an explicit type of run_step, "
                "call_action, or ensure_map and optional step_id. Mutating, terminal, compute, create, inspect, and "
                "session-pinned actions are rejected and remain serialized."
            )
        )],
    ) -> dict[str, Any]:
        return manager.execute_batch(session_id, actions)

    def compass_compute(
        session_id: SessionId,
        expression: Annotated[str, Field(
            description="Safe deterministic expression over named inputs, for example date_diff_days(get(row, 'date'), '2026-01-01')."
        )],
        inputs: Annotated[dict[str, Any] | None, Field(
            description="Names bound to literals or verified references such as @read.output. Prefer references over copied web values."
        )] = None,
        depends_on: DependsOn = None,
        step_id: StepId = None,
    ) -> dict[str, Any]:
        return manager.execute_action(session_id, _action(
            "compute", step_id, expression=expression, inputs=inputs or {}, depends_on=depends_on))

    def compass_finish(
        session_id: SessionId,
        result: Annotated[Any, Field(
            description="Compact final JSON answer. Every web-derived value must be an @step_id.output reference, not a copied literal."
        )],
        sources: Annotated[list[str], Field(
            description="Successful evidence step ids that ground the answer, including grounding compute ids."
        )],
        depends_on: DependsOn = None,
        step_id: StepId = None,
    ) -> dict[str, Any]:
        return manager.execute_action(session_id, _action(
            "finish", step_id or "finish", result=result, sources=sources,
            depends_on=depends_on or list(sources)))

    def compass_abstain(
        session_id: SessionId,
        reason: Annotated[str, Field(description="Concise evidence-based reason the goal cannot be answered safely or verifiably.")],
        result: Annotated[Any, Field(
            description="Optional verified partial result. Ungrounded or unverified payloads are withheld."
        )] = None,
        sources: Annotated[list[str] | None, Field(
            description="Evidence step ids for any verified partial result or verified absence claim."
        )] = None,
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
         "Start every Compass task. Opens a fail-closed goal session after commit/plan-cache gates; on an active session, first inspect untrusted_data.callable_actions and prefer verified action reuse. Caller grants can narrow but never widen server policy."),
        (compass_inspect_site, "compass_inspect_site",
         "Read Atlas's local capability inventory for one host with zero LLM calls and no probing. Use it when start did not already inventory the host; action cards expose action_id, when_to_use, params, output, track_record, and example_call."),
        (compass_ensure_map, "compass_ensure_map",
         "Ensure a robots-aware read-only first-contact Atlas map exists, using zero LLM calls but possibly browser/network time. Use only when inspection shows the host unmapped, stale, or missing needed capability; respect robots/external blocks."),
        (compass_call_action, "compass_call_action",
         "Preferred evidence path: invoke a verified reusable parameterized Atlas action by its exact action_id. Choose it when a callable card's when_to_use matches; supply only variable params. Full execution receipts and verification are preserved."),
        (compass_create_action, "compass_create_action",
         "Create and verify a reusable parameterized action when no callable card fits. Make it medium-grain raw data extraction, declare donor params whose values appear verbatim in task/start_url, then reuse the returned created_action card."),
        (compass_run_step, "compass_run_step",
         "Fallback for one-off atomic leaf evidence when neither call_action nor create_action fits. Extract raw facts only; use compass_compute for derivation. Writes/commit effects remain server- and Compass-gated. Independent read-only calls may execute concurrently."),
        (compass_run_batch, "compass_run_batch",
         "Explicitly batch independent read-only run_step/call_action/ensure_map actions. Use it when several raw evidence reads are independent; writes, terminal actions, compute, creation, inspection, and session-pinned actions are never batched."),
        (compass_compute, "compass_compute",
         "Deterministic grounded computation over verified references. Use for all arithmetic, dates, filtering, sorting, ranking, comparison, aggregation, and selection. Full helper allowlist: len, sum, min, max, sorted, round, abs, int, float, str, bool, list, replace, strip, lstrip, rstrip, removeprefix, removesuffix, startswith, endswith, split, lower, upper, join, first, get, where, pluck, any, all, date_iso, date_diff_days. Use rows[0]['field'] or get(row, 'field', None), never row.get(...); slicing is unsupported, so use removeprefix/strip/replace for prefixes and symbols."),
        (compass_finish, "compass_finish",
         "Finish only with fully grounded @step.output references and valid sources. When the goal asks for a numeric comparison, difference, or summary, also compute a concise grounded summary string with compass_compute and reference it. Compass verifies provenance and returns the exact verified result, or a typed repair diagnostic instead of accepting invented data."),
        (compass_abstain, "compass_abstain",
         "Terminate cleanly when evidence is absent, blocked, unverified, or unsafe. Pass result=None unless every value is grounded in verified @step.output refs or verified absence sources; otherwise Compass withholds the partial payload while preserving the caller reason. Never fabricate; null/false absence claims require target-specific verified absence evidence."),
        (compass_status, "compass_status",
         "Inspect trusted control-plane session state: status, budgets, spend, diagnostics, available_finish_refs, and policy, plus clearly separated untrusted receipts/page-derived evidence."),
        (compass_close_session, "compass_close_session",
         "Close and release a Compass session. Always use it when abandoning a non-terminal session early; terminal sessions can also be closed idempotently for prompt resource cleanup."),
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
