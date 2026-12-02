"""Hardened interactive-session manager for the Atlas Compass MCP server.

The policy object is server-operator configuration. MCP callers may narrow it, but can never
widen host scope, grant additional auth states, select a different leaf model, or approve commits
unless the server explicitly permits commit approval.
"""
from __future__ import annotations

import argparse
import json
import math
import re
import secrets
import threading
import time
import weakref
from dataclasses import dataclass
from typing import Any, Callable

from .engine import CompassEngine, _parse_leaf_model, canonical_auth_state, canonical_site, goal_hosts
from .models import GoalSpec
from .safety import GrantedScope, check_scope

MAX_PAYLOAD_BYTES = 64 * 1024
_SECRET_KEY_RE = re.compile(
    r"(?:api[\s_-]?key|access[\s_-]?key|secret|password|passwd|authorization|token|"
    r"bearer|cookie|credential|private[\s_-]?key|session[\s_-]?key)",
    re.I,
)
_SECRET_VALUE_RE = re.compile(
    r"(?:bearer\s+[A-Za-z0-9._~+/=-]{12,}|sk-[A-Za-z0-9_-]{12,}|-----BEGIN [A-Z ]*PRIVATE KEY-----|"
    r"ghp_[A-Za-z0-9_]{20,}|github_pat_[A-Za-z0-9_]{20,}|xox[baprs]-[A-Za-z0-9-]{10,}|"
    r"AKIA[0-9A-Z]{16}|eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,})",
    re.I,
)


def _bool(value: Any, name: str) -> bool:
    if not isinstance(value, bool):
        raise TypeError(f"{name} must be a bool")
    return value


def _positive_int(value: Any, name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise ValueError(f"{name} must be a positive integer")
    return value


def _positive_float(value: Any, name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(float(value)) or float(value) <= 0:
        raise ValueError(f"{name} must be a positive finite number")
    return float(value)


@dataclass(frozen=True)
class CompassMCPPolicy:
    """Fail-closed server-side Compass MCP policy.

    ``allowed_hosts=None`` means the operator did not install a server host cap. When it is a
    tuple, it is both the maximum caller grant and an outer runtime cap for interactive actions.
    """

    allowed_hosts: tuple[str, ...] | None = None
    allowed_auth_states: tuple[str, ...] = ()
    allow_commit_approval: bool = False
    leaf_model: str = "openai:gpt-6.1-sol@medium"
    plan_reuse_allowed: bool = True
    max_sessions: int = 16
    session_ttl_s: float = 1800.0
    max_steps_ceiling: int = 64
    max_time_s_ceiling: float = 600.0
    max_finish_repairs_ceiling: int = 3

    def __post_init__(self) -> None:
        object.__setattr__(self, "allow_commit_approval", _bool(self.allow_commit_approval, "allow_commit_approval"))
        object.__setattr__(self, "plan_reuse_allowed", _bool(self.plan_reuse_allowed, "plan_reuse_allowed"))
        object.__setattr__(self, "max_sessions", _positive_int(self.max_sessions, "max_sessions"))
        object.__setattr__(self, "session_ttl_s", _positive_float(self.session_ttl_s, "session_ttl_s"))
        object.__setattr__(self, "max_steps_ceiling", _positive_int(self.max_steps_ceiling, "max_steps_ceiling"))
        object.__setattr__(self, "max_time_s_ceiling", _positive_float(self.max_time_s_ceiling, "max_time_s_ceiling"))
        ceiling = self.max_finish_repairs_ceiling
        if isinstance(ceiling, bool) or not isinstance(ceiling, int) or ceiling < 0:
            raise ValueError("max_finish_repairs_ceiling must be a non-negative integer")
        if self.allowed_hosts is not None:
            if isinstance(self.allowed_hosts, str) or not isinstance(self.allowed_hosts, (tuple, list, frozenset, set)):
                raise TypeError("allowed_hosts must be a tuple of host strings or None")
            hosts = []
            for host in self.allowed_hosts:
                canonical = canonical_site(str(host))
                if canonical not in hosts:
                    hosts.append(canonical)
            object.__setattr__(self, "allowed_hosts", tuple(hosts))
        if isinstance(self.allowed_auth_states, str) or not isinstance(self.allowed_auth_states, (tuple, list, frozenset, set)):
            raise TypeError("allowed_auth_states must be a tuple of state names")
        states = []
        for raw in self.allowed_auth_states:
            state = canonical_auth_state(str(raw))
            if state is not None and state not in states:
                states.append(state)
        object.__setattr__(self, "allowed_auth_states", tuple(states))
        # Validate the leaf spec at server startup; this is local parsing/pricing metadata only.
        _parse_leaf_model(self.leaf_model)

    def public_dict(self) -> dict[str, Any]:
        return {
            "allowed_hosts": list(self.allowed_hosts) if self.allowed_hosts is not None else None,
            "allowed_auth_states": list(self.allowed_auth_states),
            "allow_commit_approval": self.allow_commit_approval,
            "leaf_model": self.leaf_model,
            "plan_reuse_allowed": self.plan_reuse_allowed,
            "max_sessions": self.max_sessions,
            "session_ttl_s": self.session_ttl_s,
            "max_steps_ceiling": self.max_steps_ceiling,
            "max_time_s_ceiling": self.max_time_s_ceiling,
            "max_finish_repairs_ceiling": self.max_finish_repairs_ceiling,
        }


def _json_safe(value: Any, *, key: str = "", depth: int = 0) -> Any:
    """Return bounded JSON-compatible data with secret-shaped keys/values redacted."""
    if key and _SECRET_KEY_RE.search(key):
        return "[redacted]"
    if value is None or isinstance(value, bool) or isinstance(value, int):
        return value
    if isinstance(value, float):
        return value if math.isfinite(value) else str(value)
    if isinstance(value, str):
        if _SECRET_VALUE_RE.search(value):
            return "[redacted]"
        return value if len(value) <= 1200 else value[:1200] + f"…<{len(value) - 1200} chars>"
    if depth >= 8:
        return "…"
    if isinstance(value, dict):
        out: dict[str, Any] = {}
        keys = list(value.keys())[:40]
        for child_key in keys:
            text_key = str(child_key)
            out[text_key] = _json_safe(value[child_key], key=text_key, depth=depth + 1)
        if len(value) > len(keys):
            out["…"] = f"{len(value) - len(keys)} more keys"
        return out
    if isinstance(value, (list, tuple)):
        out = [_json_safe(item, depth=depth + 1) for item in list(value)[:32]]
        if len(value) > 32:
            out.append(f"…<{len(value) - 32} more items>")
        return out
    if isinstance(value, (set, frozenset)):
        return _json_safe(sorted(value, key=repr), depth=depth + 1)
    try:
        json.dumps(value)
        return value
    except (TypeError, ValueError):
        return repr(value)[:1200]


def _bounded_payload(payload: dict[str, Any]) -> dict[str, Any]:
    safe = _json_safe(payload)
    text = json.dumps(safe, ensure_ascii=False, separators=(",", ":"), default=repr)
    if len(text.encode("utf-8")) <= MAX_PAYLOAD_BYTES:
        return safe
    reduced = dict(safe)
    untrusted = dict(reduced.get("untrusted_observation") or {})
    for key in ("traces", "values", "receipts", "late_receipts", "discarded_receipts"):
        value = untrusted.get(key)
        if isinstance(value, list):
            untrusted[key] = {"omitted_for_size": True, "count": len(value)}
        elif value is not None:
            untrusted[key] = {"omitted_for_size": True}
    reduced["untrusted_observation"] = untrusted
    reduced["payload_truncated"] = True
    text = json.dumps(reduced, ensure_ascii=False, separators=(",", ":"), default=repr)
    if len(text.encode("utf-8")) <= MAX_PAYLOAD_BYTES:
        return reduced
    # Last-resort deterministic bound: keep control-plane fields and counts only.
    return {
        "ok": bool(reduced.get("ok")),
        "terminal": bool(reduced.get("terminal")),
        "status": str(reduced.get("status") or "unknown"),
        "session_id": reduced.get("session_id"),
        "error": reduced.get("error"),
        "payload_truncated": True,
        "untrusted_observation": {"omitted_for_size": True},
    }


def _host_within(host: str, allowed: tuple[str, ...]) -> bool:
    try:
        canonical = canonical_site(host)
    except (TypeError, ValueError):
        return False
    scope = GrantedScope(hosts=frozenset(allowed), auth_states=frozenset(), commit_approved=True)
    try:
        return check_scope({"host": canonical}, scope) is None
    except Exception:
        return False


class _ManagedSession:
    def __init__(self, session_id: str, engine: CompassEngine, goal: str, policy_snapshot: dict[str, Any], now: float):
        self.session_id = session_id
        self.engine = engine
        self.goal = goal
        self.policy_snapshot = policy_snapshot
        self.created_at = now
        self.last_used = now
        self.lock = threading.Lock()
        self.terminal = False
        self.closed = False


class CompassSessionManager:
    """Thread-safe lifecycle and policy boundary for interactive Compass sessions."""

    def __init__(
        self,
        policy: CompassMCPPolicy | None = None,
        *,
        engine_factory: Callable[[str], CompassEngine] | None = None,
        now: Callable[[], float] | None = None,
    ):
        self.policy = policy or CompassMCPPolicy()
        self._engine_factory = engine_factory or (lambda leaf_model: CompassEngine(leaf_model=leaf_model))
        self._now = now or time.monotonic
        self._lock = threading.RLock()
        self._sessions: dict[str, _ManagedSession] = {}
        self._sweep_stop = threading.Event()
        sweep_interval = min(60.0, max(0.05, self.policy.session_ttl_s / 4.0))
        self._sweeper = threading.Thread(
            target=self._sweep_loop,
            args=(weakref.ref(self), self._sweep_stop, sweep_interval),
            name="atlas-compass-mcp-session-sweeper",
            daemon=True,
        )
        self._sweeper.start()

    @staticmethod
    def _sweep_loop(manager_ref: weakref.ReferenceType, stop: threading.Event, interval_s: float) -> None:
        while not stop.wait(interval_s):
            manager = manager_ref()
            if manager is None:
                return
            try:
                with manager._lock:
                    manager._prune_locked()
            except Exception:  # noqa: BLE001 - a sweeper failure must never kill the MCP process
                continue

    @staticmethod
    def _error(code: str, message: str, **extra: Any) -> dict[str, Any]:
        payload = {
            "ok": False,
            "terminal": True,
            "status": code,
            "error": message,
            "error_code": code,
            "result": None,
            "untrusted_observation": {},
        }
        payload.update(extra)
        return _bounded_payload(payload)

    def _prune_locked(self, *, for_capacity: bool = False) -> None:
        now = self._now()
        expired = [sid for sid, sess in self._sessions.items() if now - sess.last_used >= self.policy.session_ttl_s]
        for sid in expired:
            sess = self._sessions.get(sid)
            if sess is None:
                continue
            with sess.lock:
                # A concurrent action may have been in progress when the candidate was selected;
                # its completion is activity and refreshes the idle deadline before eviction.
                if self._now() - sess.last_used < self.policy.session_ttl_s:
                    continue
                sess.closed = True
                sess.engine.close_interactive()
                if self._sessions.get(sid) is sess:
                    self._sessions.pop(sid, None)
        if for_capacity and len(self._sessions) >= self.policy.max_sessions:
            terminal = [sid for sid, sess in self._sessions.items() if sess.terminal or sess.closed]
            terminal.sort(key=lambda sid: self._sessions[sid].last_used)
            for sid in terminal:
                if len(self._sessions) < self.policy.max_sessions:
                    break
                sess = self._sessions.pop(sid, None)
                if sess is not None:
                    with sess.lock:
                        sess.closed = True
                        sess.engine.close_interactive()

    def _get(self, session_id: Any) -> _ManagedSession | None:
        if not isinstance(session_id, str) or not session_id:
            return None
        with self._lock:
            return self._sessions.get(session_id)

    def _close_and_mark(self, sess: _ManagedSession) -> dict[str, Any]:
        with sess.lock:
            payload = sess.engine.close_interactive()
            sess.closed = True
            sess.terminal = True
        return payload

    def _expire_if_idle(self, sess: _ManagedSession) -> bool:
        with sess.lock:
            if self._now() - sess.last_used < self.policy.session_ttl_s:
                return False
            sess.closed = True
            sess.engine.close_interactive()
        with self._lock:
            if self._sessions.get(sess.session_id) is sess:
                self._sessions.pop(sess.session_id, None)
        return True

    @staticmethod
    def _shape_payload(payload: dict[str, Any], sess: _ManagedSession, *, extra: dict[str, Any] | None = None) -> dict[str, Any]:
        shaped = dict(payload)
        untrusted: dict[str, Any] = {}
        for key in ("receipts", "late_receipts", "discarded_receipts", "traces", "values"):
            if key in shaped:
                untrusted[key] = shaped.pop(key)
        action = shaped.get("action")
        if isinstance(action, dict):
            action = dict(action)
            untrusted["action_output"] = action.pop("output", None)
            untrusted["action_receipt"] = action.pop("receipt", None)
            shaped["action"] = action
        shaped["untrusted_observation"] = untrusted
        shaped["session_id"] = sess.session_id
        shaped["trusted"] = {
            "policy": sess.policy_snapshot,
            "budgets": shaped.get("budgets"),
            "diagnostics": shaped.get("diagnostics"),
            "available_finish_refs": shaped.get("available_finish_refs") or [],
        }
        if extra:
            shaped.update(extra)
        shaped.setdefault("ok", not bool(shaped.get("error")))
        return _bounded_payload(shaped)

    def _normalize_hosts(self, granted_hosts: Any) -> tuple[list[str] | None, list[str], str | None]:
        if granted_hosts is not None:
            if isinstance(granted_hosts, str) or not isinstance(granted_hosts, (list, tuple)):
                return None, [], "granted_hosts must be a list of host strings or null"
            try:
                requested = [canonical_site(str(host)) for host in granted_hosts]
            except (TypeError, ValueError) as e:
                return None, [], f"invalid granted host: {e}"
        else:
            requested = None
        if self.policy.allowed_hosts is None:
            return requested, [], None
        if requested is None:
            # Preserve Compass's least-privilege meaning: no explicit caller write grant. The
            # server cap is still enforced as an outer runtime envelope for every action.
            return None, [], None
        effective: list[str] = []
        dropped: list[str] = []
        for host in requested:
            if _host_within(host, self.policy.allowed_hosts):
                if host not in effective:
                    effective.append(host)
            else:
                dropped.append(host)
        return effective, dropped, None

    def _normalize_auth_states(self, granted_auth_states: Any) -> tuple[list[str] | None, str | None]:
        if granted_auth_states is None:
            return [], None
        if isinstance(granted_auth_states, str) or not isinstance(granted_auth_states, (list, tuple)):
            return None, "granted_auth_states must be a list of state names or null"
        states: list[str] = []
        try:
            for raw in granted_auth_states:
                state = canonical_auth_state(str(raw))
                if state is not None and state not in states:
                    states.append(state)
        except (TypeError, ValueError) as e:
            return None, f"invalid granted auth state: {e}"
        disallowed = [state for state in states if state not in self.policy.allowed_auth_states]
        if disallowed:
            return None, "auth state(s) not allowed by server policy: " + ", ".join(sorted(disallowed))
        return states, None

    def start_session(
        self,
        *,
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
        try:
            if not isinstance(goal, str) or not goal.strip():
                raise ValueError("goal must be a non-empty string")
            goal = goal.strip()
            commit_requested = _bool(commit_approved, "commit_approved")
            plan_requested = _bool(plan_reuse, "plan_reuse")
            replay_requested = _bool(replay_cached_plan, "replay_cached_plan")
            if metadata is not None and not isinstance(metadata, dict):
                raise TypeError("metadata must be an object or null")
            if max_steps is not None:
                max_steps = _positive_int(max_steps, "max_steps")
            if max_time_s is not None:
                max_time_s = _positive_float(max_time_s, "max_time_s")
            if max_finish_repairs is not None:
                if isinstance(max_finish_repairs, bool) or not isinstance(max_finish_repairs, int) or max_finish_repairs < 0:
                    raise ValueError("max_finish_repairs must be a non-negative integer")
        except (TypeError, ValueError) as e:
            return self._error("invalid_request", str(e))

        effective_hosts, dropped_hosts, host_error = self._normalize_hosts(granted_hosts)
        if host_error:
            return self._error("policy_violation", host_error)
        effective_auth, auth_error = self._normalize_auth_states(granted_auth_states)
        if auth_error:
            return self._error("policy_violation", auth_error)
        if self.policy.allowed_hosts is not None:
            outside_goal_hosts = sorted(host for host in goal_hosts(goal) if not _host_within(host, self.policy.allowed_hosts))
            if outside_goal_hosts:
                return self._error(
                    "policy_violation",
                    "goal names host(s) outside the server allowed host scope: " + ", ".join(outside_goal_hosts),
                )

        effective_commit = bool(commit_requested and self.policy.allow_commit_approval)
        effective_plan_reuse = bool(plan_requested and self.policy.plan_reuse_allowed)
        steps = min(max_steps if max_steps is not None else self.policy.max_steps_ceiling, self.policy.max_steps_ceiling)
        wall = min(max_time_s if max_time_s is not None else self.policy.max_time_s_ceiling, self.policy.max_time_s_ceiling)
        repairs = min(
            max_finish_repairs if max_finish_repairs is not None else 2,
            self.policy.max_finish_repairs_ceiling,
        )
        policy_snapshot = self.policy.public_dict()
        policy_snapshot.update({
            "effective_granted_hosts": effective_hosts,
            "dropped_granted_hosts": dropped_hosts,
            "effective_granted_auth_states": effective_auth,
            "caller_commit_approved": commit_requested,
            "effective_commit_approved": effective_commit,
            "commit_approval_forced_off": bool(commit_requested and not effective_commit),
            "caller_plan_reuse": plan_requested,
            "effective_plan_reuse": effective_plan_reuse,
            "effective_max_steps": steps,
            "effective_max_time_s": wall,
            "effective_max_finish_repairs": repairs,
        })

        try:
            engine = self._engine_factory(self.policy.leaf_model)
        except Exception as e:  # noqa: BLE001 - construction is local but may validate dependencies
            return self._error("server_error", f"could not construct Compass engine: {type(e).__name__}: {str(e)[:200]}")

        with self._lock:
            self._prune_locked(for_capacity=True)
            if len(self._sessions) >= self.policy.max_sessions:
                return self._error("session_limit", f"maximum interactive sessions reached ({self.policy.max_sessions})")
            session_id = secrets.token_urlsafe(18)
            while session_id in self._sessions:
                session_id = secrets.token_urlsafe(18)
            sess = _ManagedSession(session_id, engine, goal, policy_snapshot, self._now())
            self._sessions[session_id] = sess

        spec = GoalSpec(
            goal,
            commit_approved=effective_commit,
            max_time_s=wall,
            hard_max_time_s=wall,
            metadata=dict(metadata or {}),
            granted_hosts=effective_hosts,
            granted_auth_states=effective_auth,
            sanity_max_turns=steps,
            sanity_max_actions=steps,
            plan_reuse=effective_plan_reuse,
            max_finish_repairs=repairs,
        )
        try:
            with sess.lock:
                payload = engine.start_interactive(
                    spec,
                    replay_cached_plan=replay_requested,
                    allowed_hosts=self.policy.allowed_hosts,
                )
                sess.last_used = self._now()
                sess.terminal = bool(payload.get("terminal"))
        except Exception as e:  # noqa: BLE001 - a failed start must not leave a live session behind
            try:
                engine.close_interactive()
            finally:
                with self._lock:
                    if self._sessions.get(session_id) is sess:
                        self._sessions.pop(session_id, None)
            return self._error("start_failed", f"interactive session start failed: {type(e).__name__}: {str(e)[:200]}")

        inventory: dict[str, Any] = {}
        for host in sorted(goal_hosts(goal)):
            try:
                inventory[host] = engine.registry.inspect_site(host, refresh=True).to_dict()
            except Exception as e:  # noqa: BLE001 - inventory is diagnostic, never execution evidence
                inventory[host] = {"host": host, "mapped": False, "error": f"inspection failed: {type(e).__name__}"}
        return self._shape_payload(payload, sess, extra={"site_inventory": inventory})

    def execute_action(self, session_id: Any, action: dict[str, Any]) -> dict[str, Any]:
        sess = self._get(session_id)
        if sess is None:
            return self._error("invalid_session", "unknown or expired session_id")
        if self._expire_if_idle(sess):
            return self._error("session_expired", "interactive session expired after idle TTL")
        try:
            with sess.lock:
                payload = sess.engine.execute_interactive_action(action)
                sess.last_used = self._now()
                sess.terminal = bool(payload.get("terminal"))
                sess.closed = bool(payload.get("closed")) or sess.closed
        except Exception as e:  # noqa: BLE001 - engine failure terminates the session fail-closed
            with sess.lock:
                sess.closed = True
                sess.terminal = True
                try:
                    sess.engine.close_interactive()
                except Exception:  # noqa: BLE001 - preserve the original execution error
                    pass
            return self._error(
                "session_error",
                f"interactive action failed closed: {type(e).__name__}: {str(e)[:200]}",
                session_id=sess.session_id,
            )
        return self._shape_payload(payload, sess)

    def session_status(self, session_id: Any) -> dict[str, Any]:
        sess = self._get(session_id)
        if sess is None:
            return self._error("invalid_session", "unknown or expired session_id")
        if self._expire_if_idle(sess):
            return self._error("session_expired", "interactive session expired after idle TTL")
        try:
            with sess.lock:
                payload = sess.engine.interactive_status()
                sess.last_used = self._now()
        except Exception as e:  # noqa: BLE001 - status construction is part of the trusted boundary
            with sess.lock:
                sess.closed = True
                sess.terminal = True
                try:
                    sess.engine.close_interactive()
                except Exception:  # noqa: BLE001
                    pass
            return self._error(
                "session_error",
                f"interactive status failed closed: {type(e).__name__}: {str(e)[:200]}",
                session_id=sess.session_id,
            )
        return self._shape_payload(payload, sess)

    def close_session(self, session_id: Any) -> dict[str, Any]:
        sess = self._get(session_id)
        if sess is None:
            return self._error("invalid_session", "unknown or expired session_id")
        try:
            payload = self._close_and_mark(sess)
        except Exception as e:  # noqa: BLE001 - close must report failure rather than claim release
            return self._error(
                "close_failed",
                f"interactive session close failed: {type(e).__name__}: {str(e)[:200]}",
                session_id=sess.session_id,
            )
        return self._shape_payload(payload, sess)

    def session_count(self) -> int:
        with self._lock:
            self._prune_locked()
            return len(self._sessions)

    def close_all(self) -> None:
        self._sweep_stop.set()
        with self._lock:
            sessions = list(self._sessions.values())
            self._sessions.clear()
        for sess in sessions:
            with sess.lock:
                sess.closed = True
                try:
                    sess.engine.close_interactive()
                except Exception:  # noqa: BLE001 - shutdown must continue releasing the remaining sessions
                    pass
        if threading.current_thread() is not self._sweeper:
            self._sweeper.join(timeout=1.0)


def add_policy_arguments(parser: argparse.ArgumentParser) -> argparse.ArgumentParser:
    parser.add_argument("--allow-host", action="append", default=None,
                        help="server-maximum host grant; repeatable. Omit for no server host cap")
    parser.add_argument("--allow-auth-state", action="append", default=None,
                        help="auth state callers may grant; repeatable (default: none)")
    parser.add_argument("--leaf-model", default="openai:gpt-6.1-sol@medium")
    parser.add_argument("--no-plan-reuse", action="store_true", help="disable verified plan-cache reuse")
    parser.add_argument("--allow-commit-approval", action="store_true",
                        help="allow callers to request commit approval (off by default)")
    parser.add_argument("--max-sessions", type=int, default=16)
    parser.add_argument("--session-ttl-s", type=float, default=1800.0)
    parser.add_argument("--max-steps-ceiling", type=int, default=64)
    parser.add_argument("--max-time-s-ceiling", type=float, default=600.0)
    parser.add_argument("--max-finish-repairs-ceiling", type=int, default=3)
    return parser


def policy_from_args(args: argparse.Namespace) -> CompassMCPPolicy:
    return CompassMCPPolicy(
        allowed_hosts=tuple(args.allow_host) if args.allow_host is not None else None,
        allowed_auth_states=tuple(args.allow_auth_state or ()),
        allow_commit_approval=bool(args.allow_commit_approval),
        leaf_model=args.leaf_model,
        plan_reuse_allowed=not args.no_plan_reuse,
        max_sessions=args.max_sessions,
        session_ttl_s=args.session_ttl_s,
        max_steps_ceiling=args.max_steps_ceiling,
        max_time_s_ceiling=args.max_time_s_ceiling,
        max_finish_repairs_ceiling=args.max_finish_repairs_ceiling,
    )
