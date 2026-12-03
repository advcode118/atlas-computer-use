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
from collections import deque
from dataclasses import dataclass
from typing import Any, Callable

from . import actions_api
from .engine import (CompassEngine, DeadlineExceeded, _parse_leaf_model, canonical_auth_state,
                     canonical_operator_host_pattern, canonical_site, goal_hosts, operator_host_allowed)
from .models import CompassAction, GoalSpec

MAX_PAYLOAD_BYTES = 64 * 1024
MAX_GOAL_CHARS = 8 * 1024
MAX_METADATA_BYTES = 8 * 1024
MAX_TOOL_INPUT_BYTES = 32 * 1024
MAX_GOAL_HOSTS = 16
MAX_CALLABLE_ACTION_CARDS = 32
MAX_BATCH_ACTIONS = 16
READONLY_BATCH_WINDOW_S = 0.01
READONLY_BATCH_TYPES = frozenset({"run_step", "call_action", "ensure_map"})
ACTIVE_SESSION_ACTION_HINT = (
    "Check untrusted_data.callable_actions first; when a verified callable action fits, "
    "prefer compass_call_action with its action_id before compass_create_action or compass_run_step."
)
_SECRET_KEY_RE = re.compile(
    r"(?:api[\s_-]?key|access[\s_-]?key|secret|password|passwd|authorization|token|"
    r"bearer|cookie|credential|private[\s_-]?key|session[\s_-]?key)",
    re.I,
)
_SECRET_VALUE_RE = re.compile(
    r"(?:\bbearer\s+[A-Za-z0-9._~+/=-]+|\bsk-[A-Za-z0-9_-]+|-----BEGIN [A-Z ]*PRIVATE KEY-----|"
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
                canonical = canonical_operator_host_pattern(str(host))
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


_PAGE_EXCERPT_KEY_RE = re.compile(
    r"^(?:page(?:_text)?_excerpt|final_text|full_text|raw_html|html|body_text|page_text)$", re.I)
_SENSITIVE_QUERY_NAMES = {
    "token", "key", "apikey", "secret", "password", "passwd", "auth", "signature", "sig",
    "session", "accesstoken", "authorization", "cookie", "credential", "sessionid",
}
_QUERY_PAIR_RE = re.compile(r"(^|[\s?&;,])([A-Za-z0-9_.\-]+)=([^\s&#]+)")
_URL_USERINFO_RE = re.compile(r"\b([A-Za-z][A-Za-z0-9+.-]{1,31}://)([^\s/@]+)@")


def _sensitive_name(name: Any) -> bool:
    normalized = re.sub(r"[^a-z0-9]", "", str(name).casefold())
    return normalized in _SENSITIVE_QUERY_NAMES or any(
        normalized.endswith(suffix)
        for suffix in ("token", "apikey", "secret", "password", "passwd", "signature", "sessionid")
    )


def _scrub_url_query_params(text: str) -> str:
    def repl(match: re.Match) -> str:
        prefix, name, value = match.group(1), match.group(2), match.group(3)
        if not _sensitive_name(name) or value in ("", "[redacted]"):
            return match.group(0)
        return prefix + name + "=[redacted]"
    return _QUERY_PAIR_RE.sub(repl, text)


def _redact_secret_text(text: str) -> str:
    """Redact credentials and secret-shaped assignments embedded in otherwise unstructured text."""
    redacted = _URL_USERINFO_RE.sub(r"\1[redacted]@", text)
    return _scrub_url_query_params(redacted)


def _safe_error_text(value: Any, *, max_chars: int | None = None) -> str:
    text = str(value)
    if _SECRET_VALUE_RE.search(text):
        redacted = "[redacted]"
    else:
        redacted = _redact_secret_text(text)
    return redacted if max_chars is None else redacted[:max_chars]


def _safe_mapping_key(key: Any) -> str:
    text = str(key)
    if _SECRET_VALUE_RE.search(text):
        return "[redacted_key]"
    return _redact_secret_text(text)[:256]


def _json_safe(value: Any, *, key: str = "", depth: int = 0, exact: bool = False) -> Any:
    exact = exact or key in {"result", "verified_result"}
    """Return JSON-compatible data with secrets redacted.

    Exact mode is reserved for a verified terminal result: it never clips strings, truncates
    lists, or elides dictionary entries. Bounded mode clips before response construction copies.
    """
    if key and key != "session_id" and (_SECRET_KEY_RE.search(key) or _sensitive_name(key)):
        return "[redacted]"
    if key and _PAGE_EXCERPT_KEY_RE.match(key):
        return "[page excerpt omitted]"
    if value is None or isinstance(value, bool) or isinstance(value, int):
        return value
    if isinstance(value, float):
        return value if math.isfinite(value) else str(value)
    if isinstance(value, str):
        if _SECRET_VALUE_RE.search(value):
            return "[redacted]"
        value = _redact_secret_text(value)
        return value if exact or len(value) <= 1200 else value[:1200] + f"…<{len(value) - 1200} chars>"
    if depth >= (64 if exact else 8):
        return "…"
    if isinstance(value, dict):
        out: dict[str, Any] = {}
        keys = list(value.keys()) if exact else list(value.keys())[:40]
        for child_key in keys:
            text_key = _safe_mapping_key(child_key)
            out[text_key] = _json_safe(value[child_key], key=text_key, depth=depth + 1, exact=exact)
        if not exact and len(value) > len(keys):
            out["…"] = f"{len(value) - len(keys)} more keys"
        return out
    if isinstance(value, (list, tuple)):
        items = list(value) if exact else list(value)[:32]
        out = [_json_safe(item, depth=depth + 1, exact=exact) for item in items]
        if not exact and len(value) > 32:
            out.append(f"…<{len(value) - 32} more items>")
        return out
    if isinstance(value, (set, frozenset)):
        return _json_safe(sorted(value, key=repr), depth=depth + 1, exact=exact)
    try:
        json.dumps(value)
        return value
    except (TypeError, ValueError):
        fallback = repr(value)
        if _SECRET_VALUE_RE.search(fallback):
            return "[redacted]"
        fallback = _redact_secret_text(fallback)
        return fallback if exact else fallback[:1200]


def _payload_bytes(payload: Any) -> int:
    return len(json.dumps(payload, ensure_ascii=False, separators=(",", ":"), default=repr).encode("utf-8"))


def _callable_action_card(host: str, signature: dict[str, Any]) -> dict[str, Any] | None:
    """Project one stored action signature into a compact host-agent action card."""
    action_id = signature.get("action_id")
    if not isinstance(action_id, str) or not action_id:
        return None
    params = signature.get("params") if isinstance(signature.get("params"), dict) else {}
    example_params = signature.get("example_params") if isinstance(signature.get("example_params"), dict) else {}
    output = signature.get("output") if isinstance(signature.get("output"), dict) else {}
    track_record = signature.get("track_record") if isinstance(signature.get("track_record"), dict) else {}
    card_host = str(signature.get("site_key") or host or "")
    return {
        "host": card_host,
        "action_id": action_id,
        "name": signature.get("name") or "",
        "verified": bool(signature.get("verified")),
        "callable": bool(signature.get("callable")),
        "when_to_use": signature.get("when_to_use") or "",
        "params": params,
        "example_params": example_params,
        "output": output,
        "track_record": track_record,
        "example_call": {
            "tool": "compass_call_action",
            "arguments": {"action_id": action_id, "params": example_params},
        },
    }


def _callable_actions_projection(reports: list[Any]) -> tuple[list[dict[str, Any]], int]:
    """Build the bounded callable-action card list from inspect-site report dictionaries."""
    cards: list[dict[str, Any]] = []
    total = 0
    for report in reports:
        if not isinstance(report, dict):
            continue
        host = str(report.get("host") or report.get("site_key") or "")
        signatures = report.get("action_signatures")
        if not isinstance(signatures, list):
            continue
        callable_signatures = [
            signature for signature in signatures
            if isinstance(signature, dict) and signature.get("verified") is True and signature.get("callable") is True
        ]
        total += len(callable_signatures)
        for signature in callable_signatures:
            card = _callable_action_card(host, signature)
            if card is not None and len(cards) < MAX_CALLABLE_ACTION_CARDS:
                cards.append(card)
    return cards, total


def _install_callable_actions_projection(untrusted: dict[str, Any], reports: list[Any]) -> None:
    cards, total = _callable_actions_projection(reports)
    untrusted["callable_actions"] = cards
    untrusted["callable_action_count"] = total
    untrusted["callable_actions_total"] = total
    if total > len(cards):
        untrusted["callable_actions_truncated"] = True


def _install_created_action_projection(untrusted: dict[str, Any], step_id: Any) -> None:
    """Expose one newly verified action as the same compact card shape used by inventory."""
    values = untrusted.get("values")
    if not isinstance(values, dict) or not isinstance(step_id, str) or not step_id:
        return
    record = values.get(step_id)
    if not isinstance(record, dict):
        return
    metadata = record.get("action")
    if not isinstance(metadata, dict):
        return
    signature = metadata.get("signature")
    if not isinstance(signature, dict):
        return
    if signature.get("verified") is not True or signature.get("callable") is not True:
        return
    card = _callable_action_card(str(signature.get("site_key") or ""), signature)
    if card is not None:
        untrusted["created_action"] = card


def _response_too_large(payload: dict[str, Any], result_size: int) -> dict[str, Any]:
    return {
        "ok": False,
        "terminal": bool(payload.get("terminal", True)),
        "closed": bool(payload.get("closed")),
        "status": "response_too_large",
        "session_status": "response_too_large",
        "session_id": payload.get("session_id"),
        "error": "verified result exceeds the MCP response byte limit; answer withheld rather than truncated",
        "error_code": "result_exceeds_response_limit",
        "result": None,
        "result_trust": "untrusted_page_derived",
        "payload_truncated": False,
        "untrusted_data": {
            "data_trust": "untrusted_page_derived",
            "verified_result": None,
            "verified_result_size_bytes": int(result_size),
            "result_withheld": True,
        },
    }


def _bounded_payload(payload: dict[str, Any]) -> dict[str, Any]:
    safe = _json_safe(payload)
    if _payload_bytes(safe) <= MAX_PAYLOAD_BYTES:
        return safe
    reduced = dict(safe)
    untrusted = dict(reduced.get("untrusted_data") or reduced.get("untrusted_observation") or {})
    if isinstance(reduced.get("untrusted_observation"), dict):
        reduced["untrusted_observation"] = {"alias": "untrusted_data"}
    for key in ("traces", "values", "receipts", "late_receipts", "discarded_receipts", "callable_actions"):
        value = untrusted.get(key)
        if isinstance(value, list):
            untrusted[key] = {"omitted_for_size": True, "count": len(value)}
        elif value is not None:
            untrusted[key] = {"omitted_for_size": True}
    reduced["untrusted_data"] = untrusted
    reduced["payload_truncated"] = True
    if untrusted.get("verified_result") is not None and reduced.get("result") is not None:
        # Drop only the duplicate compatibility projection; the exact verified answer stays canonical.
        reduced["result"] = None
        reduced["result_compatibility_omitted_for_size"] = True
    if _payload_bytes(reduced) <= MAX_PAYLOAD_BYTES:
        return reduced
    result_value = untrusted.get("verified_result")
    if result_value is not None:
        return _response_too_large(reduced, _payload_bytes(result_value))
    return {
        "ok": bool(reduced.get("ok")),
        "terminal": bool(reduced.get("terminal")),
        "status": str(reduced.get("status") or "unknown"),
        "session_id": reduced.get("session_id"),
        "error": reduced.get("error"),
        "error_code": reduced.get("error_code"),
        "payload_truncated": True,
        "untrusted_data": {"data_trust": "untrusted_page_derived", "omitted_for_size": True},
    }


def _host_within(host: str, allowed: tuple[str, ...]) -> bool:
    """Exact operator-host matching; deliberately independent of Compass's same-site matcher."""
    try:
        canonical = canonical_site(host)
    except (TypeError, ValueError):
        return False
    try:
        return operator_host_allowed(canonical, allowed)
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
        self.cond = threading.Condition(self.lock)
        self.readonly_queue = deque()
        self.readonly_runner_active = False
        self.inflight_readonly = 0
        self.write_waiting = 0
        self.terminal = False
        self.closed = False
        self.closing = False


class _ReadonlyRequest:
    """One validated read-only action waiting for its session batch result."""

    def __init__(self, raw_action: dict[str, Any], engine_action: CompassAction):
        self.raw_action = raw_action
        self.engine_action = engine_action
        self.event = threading.Event()
        self.response: dict[str, Any] | None = None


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
        self._shutting_down = False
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
                manager._prune()
            except Exception:  # noqa: BLE001 - a sweeper failure must never kill the MCP process
                continue

    @staticmethod
    def _error(code: str, message: str, **extra: Any) -> dict[str, Any]:
        safe_message = _safe_error_text(message)
        payload = {
            "ok": False,
            "terminal": True,
            "status": code,
            "error": safe_message,
            "error_code": code,
            "result": None,
            "result_trust": "untrusted_page_derived",
            "untrusted_data": {"data_trust": "untrusted_page_derived", "raw_error": safe_message},
            "untrusted_observation": {"data_trust": "untrusted_page_derived", "raw_error": safe_message},
        }
        payload.update(extra)
        return _bounded_payload(payload)

    def _collect_prune_candidates_locked(self, *, for_capacity: bool = False) -> list[_ManagedSession]:
        """Select eviction candidates without ever waiting on a session lock under the manager lock."""
        now = self._now()
        candidates: list[_ManagedSession] = []

        def try_select(sess: _ManagedSession) -> bool:
            if sess.closing or sess.inflight_readonly > 0:
                return False
            if not sess.lock.acquire(blocking=False):
                return False
            try:
                if sess.closing or sess.inflight_readonly > 0:
                    return False
                sess.closing = True
                candidates.append(sess)
                return True
            finally:
                sess.lock.release()

        for sess in list(self._sessions.values()):
            if now - sess.last_used >= self.policy.session_ttl_s:
                try_select(sess)
        if for_capacity and len(self._sessions) >= self.policy.max_sessions:
            terminal = [sess for sess in self._sessions.values() if sess.terminal or sess.closed]
            terminal.sort(key=lambda sess: sess.last_used)
            for sess in terminal:
                if len(self._sessions) - len(candidates) < self.policy.max_sessions:
                    break
                try_select(sess)
        return candidates

    def _close_pruned_sessions(self, candidates: list[_ManagedSession]) -> None:
        """Close selected sessions outside the manager lock, retaining capacity accounting while cleanup runs."""
        for sess in candidates:
            try:
                with sess.cond:
                    while sess.inflight_readonly > 0:
                        sess.cond.wait()
                    if not sess.closed:
                        sess.engine.close_interactive()
                    sess.closed = True
                    sess.terminal = True
                    sess.closing = False
                    sess.cond.notify_all()
            except Exception:  # noqa: BLE001 - eviction must fail closed and never kill the manager
                with sess.cond:
                    sess.closed = True
                    sess.terminal = True
                    sess.closing = False
                    sess.cond.notify_all()
            finally:
                with self._lock:
                    if self._sessions.get(sess.session_id) is sess:
                        self._sessions.pop(sess.session_id, None)

    def _prune(self, *, for_capacity: bool = False) -> None:
        with self._lock:
            candidates = self._collect_prune_candidates_locked(for_capacity=for_capacity)
        if candidates:
            self._close_pruned_sessions(candidates)

    def _get(self, session_id: Any) -> _ManagedSession | None:
        if not isinstance(session_id, str) or not session_id:
            return None
        with self._lock:
            return self._sessions.get(session_id)

    def _remove_session(self, sess: _ManagedSession) -> None:
        with self._lock:
            if self._sessions.get(sess.session_id) is sess:
                self._sessions.pop(sess.session_id, None)

    @staticmethod
    def _normalize_action_wire(action: dict[str, Any]) -> tuple[dict[str, Any], str | None]:
        """Return a defensive action copy with the narrow legacy/id aliases canonicalized."""
        action = dict(action)
        if "step_id" in action:
            step_id = action.pop("step_id")
            if action.get("id") is None:
                action["id"] = step_id
            elif action.get("id") != step_id:
                return action, "id and step_id disagree"
        if action.get("type") == "call_action" and "stored_action_id" in action:
            legacy = action.pop("stored_action_id")
            if action.get("action_id") is None:
                action["action_id"] = legacy
            elif action.get("action_id") != legacy:
                return action, "action_id and stored_action_id disagree"
        return action, None

    @staticmethod
    def _call_action_is_readonly(action: dict[str, Any]) -> bool:
        """Conservatively inspect a stored action contract before parallel admission."""
        action_id = action.get("action_id")
        if not isinstance(action_id, str) or not action_id.strip():
            return False
        try:
            split = actions_api.split_action_id(action_id.strip())
            if split is None:
                return False
            site_key, _shape_key = split
            signature, _valid = actions_api.find_action(site_key, action_id.strip())
            if not isinstance(signature, dict):
                # An unknown action resolves to a pre-execution failure, so admitting it to a
                # read-only batch cannot execute a write. It is still useful to batch the error.
                return True
            contract = signature.get("output_contract") if isinstance(signature.get("output_contract"), dict) else {}
            effect = str(contract.get("effect_class") or signature.get("effect_class") or "read_only").strip().casefold()
            kind = str(contract.get("task_kind") or signature.get("task_kind") or "extract_value").strip().casefold()
            return effect == "read_only" and kind != "mutate"
        except Exception:  # noqa: BLE001 - uncertainty is never parallelized as read-only
            return False

    @classmethod
    def _readonly_candidate(cls, action: dict[str, Any]) -> bool:
        """Whether an action is safe to submit to Compass's read-only batch pipeline.

        This is an admission optimization, not a safety gate: Compass still re-classifies the
        fully resolved leaf and applies scope, write, and commit checks before execution.
        """
        typ = action.get("type")
        if typ not in READONLY_BATCH_TYPES or action.get("session"):
            return False
        if typ == "ensure_map":
            return True
        if typ == "run_step":
            effect = str(action.get("effect_class") or "read_only").strip().casefold()
            kind = str(action.get("task_kind") or "extract_value").strip().casefold()
            return effect == "read_only" and kind != "mutate"
        return cls._call_action_is_readonly(action)

    def _session_rejection_payload(self, sess: _ManagedSession, status: str, error: str) -> dict[str, Any]:
        # Admission failures happen before the action exists in engine state. Keep them lightweight
        # and non-terminal rather than concurrently reading mutable interactive state for a receipt.
        payload = self._error(status, error, session_id=sess.session_id)
        payload["terminal"] = False
        payload["closed"] = False
        return payload

    def _try_enqueue_readonly(
        self,
        sess: _ManagedSession,
        raw_actions: list[dict[str, Any]],
        *,
        strict_batch: bool,
    ) -> tuple[list[_ReadonlyRequest] | None, dict[str, Any] | None]:
        """Validate and enqueue read-only work atomically for one session.

        Validation, action-id allocation, policy checks, queue mutation, and write/close
        exclusion are the short critical section. Blocking browser/mapping execution happens
        only in the single per-session batch runner, which can use Compass's own parallel leaf
        execution without concurrent mutation of engine control-plane state.
        """
        start_runner = False
        with sess.cond:
            if sess.closing or sess.closed or sess.terminal:
                if len(raw_actions) == 1 and not strict_batch:
                    return None, None  # the serialized path returns the normal closed/terminal rejection
                return None, self._session_rejection_payload(sess, "closed", "interactive session is closed or terminal")
            while sess.write_waiting and not sess.closing and not sess.closed and not sess.terminal:
                sess.cond.wait()
            if sess.closing or sess.closed or sess.terminal:
                if len(raw_actions) == 1 and not strict_batch:
                    return None, None
                return None, self._session_rejection_payload(sess, "closed", "interactive session is closed or terminal")

            state = sess.engine._interactive_state
            allowed_hosts = state.get("allowed_hosts") if isinstance(state, dict) else None
            validated: list[CompassAction] = []
            queued = [request.engine_action for request in sess.readonly_queue]
            try:
                for raw in raw_actions:
                    if strict_batch and not self._readonly_candidate(raw):
                        return None, self._session_rejection_payload(
                            sess, "invalid_action",
                            "compass_run_batch accepts only independent read-only run_step, call_action, or ensure_map actions",
                        )
                    engine_action = sess.engine._validated_incoming_action(raw, batch_actions=[*queued, *validated])
                    policy_error = sess.engine._interactive_host_policy_error(engine_action, allowed_hosts)
                    if policy_error and engine_action.type == "call_action":
                        policy_error = "private action catalog access denied by host/auth policy"
                    if policy_error:
                        return None, self._session_rejection_payload(sess, "blocked_policy", policy_error)
                    validated.append(engine_action)
            except (TypeError, ValueError) as e:
                return None, self._session_rejection_payload(sess, "invalid_action", f"invalid interactive action: {e}")

            requests = [_ReadonlyRequest(raw, engine_action) for raw, engine_action in zip(raw_actions, validated)]
            sess.engine._used_action_ids.update(action.id for action in validated)
            sess.readonly_queue.extend(requests)
            sess.inflight_readonly += len(requests)
            if not sess.readonly_runner_active:
                sess.readonly_runner_active = True
                start_runner = True
            sess.cond.notify_all()

        if start_runner:
            try:
                threading.Thread(
                    target=self._readonly_batch_runner,
                    args=(sess,),
                    name=f"atlas-compass-readonly-batch-{sess.session_id[:8]}",
                    daemon=True,
                ).start()
            except Exception as e:  # noqa: BLE001 - thread creation failure must fail closed, never strand callers
                with sess.cond:
                    for request in requests:
                        if request in sess.readonly_queue:
                            sess.readonly_queue.remove(request)
                    sess.inflight_readonly = max(0, sess.inflight_readonly - len(requests))
                    sess.readonly_runner_active = False
                    sess.closed = True
                    sess.terminal = True
                    sess.cond.notify_all()
                return None, self._error(
                    "session_error",
                    f"could not start read-only execution worker: {type(e).__name__}: {_safe_error_text(e, max_chars=200)}",
                    session_id=sess.session_id,
                )
        return requests, None

    def _finish_batch_terminal(self, sess: _ManagedSession, state: dict[str, Any], terminal: Any,
                               actions: list[CompassAction]) -> list[dict[str, Any]]:
        sess.engine._finish_interactive_terminal(state, terminal)
        return [sess.engine._interactive_action_payload(action) for action in actions]

    def _execute_validated_readonly_actions(self, sess: _ManagedSession,
                                            actions: list[CompassAction]) -> list[dict[str, Any]]:
        """Execute one validated read-only batch as the only writer to engine state.

        The session manager keeps every close/write/status path excluded while this runs. The
        method mirrors ``execute_interactive_action``'s budget, approval, and terminal handling,
        but passes the complete batch to Compass so independent read-only leaves on distinct
        hosts use Compass's verified parallel leaf execution.
        """
        engine = sess.engine
        state = engine._interactive_state
        if state is None or state.get("closed"):
            rejection = engine._interactive_rejection("closed", "interactive session is closed", terminal=True)
            return [rejection for _action in actions]
        terminal_existing = state.get("terminal_result")
        if terminal_existing is not None:
            rejection = engine._interactive_rejection(
                terminal_existing.status,
                f"interactive session is already terminal ({terminal_existing.status})",
                terminal=True,
            )
            return [rejection for _action in actions]

        tracker = state["tracker"]
        started = state["started"]
        try:
            engine._require_time("interactive read-only batch")
        except DeadlineExceeded as e:
            terminal = engine._interactive_terminal_budget_result(state, str(e), timeout=True)
            return self._finish_batch_terminal(sess, state, terminal, actions)
        exhausted = tracker.exhausted()
        if exhausted:
            terminal = engine._interactive_terminal_budget_result(state, exhausted, timeout="time budget" in exhausted)
            return self._finish_batch_terminal(sess, state, terminal, actions)

        tracker.start_turn()
        engine._turn_index = tracker.turns
        engine._unlock_writes_for_new_turn()
        repeated = engine._repeated_failed_action(actions)
        if repeated is not None:
            engine._record_simple_trace(repeated, "skipped", error="identical action already failed twice; stopping for no progress")
            terminal = engine._no_progress_result(started, state["spec"], repeated=repeated)
            return self._finish_batch_terminal(sess, state, terminal, actions)

        progress_before = engine._progress_total()
        try:
            terminal = engine._execute_batch(actions, tracker)
            if engine._approval_violation is not None:
                terminal = engine._make_result(
                    status="failed", result=None,
                    reason=str(engine._approval_violation.get("error") or "approval violation"),
                    latency_s=time.perf_counter() - started,
                )
            elif engine._approval_override is not None:
                over = engine._approval_override
                terminal = engine._make_result(status="approval_required", result=None, reason=over["reason"],
                                               latency_s=time.perf_counter() - started, metadata=over)
            elif terminal is not None:
                engine._require_time("terminal action")
                terminal.latency_s = time.perf_counter() - started
                if terminal.status == "completed":
                    engine._maybe_save_plan_record()
                    if engine._plan_save_reason:
                        terminal.metadata["plan_save"] = engine._plan_save_reason
            elif engine._note_turn_no_progress(progress_before, state["spec"].no_progress_turns):
                terminal = engine._no_progress_result(started, state["spec"])
        except DeadlineExceeded as e:
            terminal = engine._interactive_terminal_budget_result(state, str(e), timeout=True)
        except Exception as e:  # noqa: BLE001 - interactive execution is fail-closed at the session boundary
            terminal = engine._make_result(status="failed", result=None,
                                           reason=f"interactive action execution failed: {type(e).__name__}: {str(e)[:240]}",
                                           latency_s=time.perf_counter() - started,
                                           errors=[str(e)])

        if terminal is not None:
            return self._finish_batch_terminal(sess, state, terminal, actions)
        return [engine._interactive_action_payload(action) for action in actions]

    def _readonly_batch_runner(self, sess: _ManagedSession) -> None:
        """Coalesce simultaneous read-only MCP calls into one safe Compass batch."""
        while True:
            time.sleep(READONLY_BATCH_WINDOW_S)
            with sess.cond:
                if not sess.readonly_queue:
                    sess.readonly_runner_active = False
                    sess.cond.notify_all()
                    return
                requests = []
                while sess.readonly_queue:
                    requests.append(sess.readonly_queue.popleft())

            try:
                raw_payloads = self._execute_validated_readonly_actions(
                    sess, [request.engine_action for request in requests])
                responses = [self._shape_payload(payload, sess) for payload in raw_payloads]
                if len(responses) < len(requests):
                    filler = responses[-1] if responses else self._error("session_error", "batch result missing")
                    responses.extend([filler] * (len(requests) - len(responses)))
                terminal = any(bool(response.get("terminal")) for response in responses)
                closed = any(bool(response.get("closed")) for response in responses)
            except Exception as e:  # noqa: BLE001 - callers must receive a structured terminal failure
                responses = [self._error(
                    "session_error",
                    f"read-only batch failed closed: {type(e).__name__}: {_safe_error_text(e, max_chars=200)}",
                    session_id=sess.session_id,
                ) for _request in requests]
                terminal = True
                closed = True

            with sess.cond:
                sess.inflight_readonly = max(0, sess.inflight_readonly - len(requests))
                sess.last_used = self._now()
                sess.terminal = sess.terminal or terminal
                sess.closed = sess.closed or closed
                sess.cond.notify_all()
            for request, response in zip(requests, responses):
                request.response = response
                request.event.set()

    @staticmethod
    def _restore_withheld_abstain_reason(action: dict[str, Any], payload: dict[str, Any]) -> dict[str, Any]:
        """Keep a clean abstention's caller reason visible when only its payload was withheld."""
        if action.get("type") != "abstain" or action.get("result") is None:
            return payload
        reason = payload.get("reason")
        if payload.get("status") not in {"abstained", "not_found"} or payload.get("result") is not None:
            return payload
        if not isinstance(reason, str) or not reason.startswith("abstain result withheld"):
            return payload
        original = action.get("reason")
        if not isinstance(original, str) or not original.strip():
            return payload
        restored = dict(payload)
        restored["withheld_reason"] = reason
        restored["result_withheld"] = True
        restored["caller_reason"] = original.strip()
        restored["reason"] = f"{original.strip()} ({reason})"
        if restored.get("error") == reason:
            restored["error"] = None
        return restored

    def _close_and_mark(self, sess: _ManagedSession) -> dict[str, Any]:
        with sess.cond:
            while sess.inflight_readonly > 0:
                sess.cond.wait()
            try:
                return sess.engine.close_interactive()
            finally:
                sess.closed = True
                sess.terminal = True

    def _expire_if_idle(self, sess: _ManagedSession) -> dict[str, Any] | None:
        close_error: Exception | None = None
        with sess.cond:
            if self._now() - sess.last_used < self.policy.session_ttl_s:
                return None
            while sess.inflight_readonly > 0:
                sess.cond.wait()
            if self._now() - sess.last_used < self.policy.session_ttl_s:
                return None
            sess.closed = True
            sess.terminal = True
            try:
                sess.engine.close_interactive()
            except Exception as e:  # noqa: BLE001 - expiry must return a structured payload, never raise
                close_error = e
        self._remove_session(sess)
        if close_error is not None:
            return self._error(
                "session_error",
                "interactive session expired after idle TTL; cleanup close failed: "
                f"{type(close_error).__name__}: {_safe_error_text(close_error, max_chars=200)}",
                session_id=sess.session_id,
            )
        return self._error("session_expired", "interactive session expired after idle TTL", session_id=sess.session_id)

    @staticmethod
    def _diagnostic_payload(value: Any) -> Any:
        if not isinstance(value, dict):
            return value
        details = value.get("details") if isinstance(value.get("details"), dict) else {}
        untrusted = value.get("untrusted_observation") or details.get("untrusted_observation") or details.get("raw_error") or ""
        failure_class = value.get("failure_class") or value.get("class") or "unknown"
        return {
            "class": failure_class,
            "failure_class": failure_class,
            "hint": value.get("hint") or value.get("repair_hint") or "",
            "recoverable": bool(value.get("recoverable")),
            "auto_retry_readonly": bool(value.get("auto_retry_readonly")),
            "fast_fail_external": bool(value.get("fast_fail_external")),
            "untrusted_observation": untrusted,
            "summary": value.get("summary") or "",
            "details": details,
        }

    @classmethod
    def _normalize_diagnostic_tree(cls, payload: dict[str, Any]) -> None:
        if isinstance(payload.get("diagnostic"), dict):
            payload["diagnostic"] = cls._diagnostic_payload(payload["diagnostic"])
        action = payload.get("action")
        if isinstance(action, dict) and isinstance(action.get("diagnostic"), dict):
            action["diagnostic"] = cls._diagnostic_payload(action["diagnostic"])
        for trace in payload.get("traces") or []:
            if isinstance(trace, dict) and isinstance(trace.get("diagnostic"), dict):
                trace["diagnostic"] = cls._diagnostic_payload(trace["diagnostic"])

    @staticmethod
    def _shape_payload(payload: dict[str, Any], sess: _ManagedSession, *, extra: dict[str, Any] | None = None) -> dict[str, Any]:
        shaped = dict(payload)
        CompassSessionManager._normalize_diagnostic_tree(shaped)
        untrusted: dict[str, Any] = {"data_trust": "untrusted_page_derived"}
        for key in ("receipts", "late_receipts", "discarded_receipts", "traces", "values"):
            if key in shaped:
                untrusted[key] = shaped.pop(key)
        if shaped.get("action_type") == "create_action":
            _install_created_action_projection(untrusted, shaped.get("action_id"))
        action = shaped.get("action")
        if isinstance(action, dict):
            action = dict(action)
            untrusted["action_output"] = action.pop("output", None)
            untrusted["action_receipt"] = action.pop("receipt", None)
            shaped["action"] = action
        if extra:
            extra = dict(extra)
            if "site_inventory" in extra:
                untrusted["site_inventory"] = extra.pop("site_inventory")
            if "site_inventory_deadline_exceeded" in extra:
                untrusted["site_inventory_deadline_exceeded"] = bool(extra.pop("site_inventory_deadline_exceeded"))
            shaped.update(extra)
        if shaped.get("error") in (None, "") and isinstance(shaped.get("action"), dict):
            action_error = shaped["action"].get("error")
            if isinstance(action_error, str) and (
                "private action catalog access denied by host/auth policy" in action_error
                or action_error.startswith("server host policy:")
            ):
                shaped["error"] = action_error
        if shaped.get("errors") is not None:
            untrusted["raw_error"] = shaped.pop("errors")
        elif shaped.get("error"):
            untrusted["raw_error"] = shaped.get("error")
        result = shaped.get("result")
        if shaped.get("status") == "completed" and shaped.get("terminal"):
            untrusted["verified_result"] = result
        else:
            untrusted["result"] = result
        projection_reports: list[Any] = []
        include_projection = False
        inventory = untrusted.get("site_inventory")
        if isinstance(inventory, dict):
            include_projection = True
            projection_reports.extend(inventory[host] for host in sorted(inventory))
        if shaped.get("action_type") == "inspect_site":
            include_projection = True
            projection_reports.append(untrusted.get("action_output"))
        if include_projection:
            _install_callable_actions_projection(untrusted, projection_reports)
        shaped["result_trust"] = "untrusted_page_derived"
        shaped["untrusted_data"] = untrusted
        # Backward-compatible alias for the original MCP spelling; both are explicitly untrusted.
        shaped["untrusted_observation"] = untrusted
        shaped["session_id"] = sess.session_id
        error_code = shaped.get("error_code") or (None if shaped.get("ok", not shaped.get("error")) else shaped.get("status"))
        if error_code is None and shaped.get("terminal") and shaped.get("status") not in {"completed", "not_found"}:
            error_code = shaped.get("status")
        shaped["error_code"] = error_code
        hint = shaped.get("hint")
        if not hint and error_code:
            hint = "Correct the request or narrow the session scope; do not retry an unchanged denied action."
        shaped.setdefault("hint", hint)
        shaped["trusted"] = {
            "trust_domain": "server_control_plane",
            "session_id": sess.session_id,
            "status": shaped.get("status"),
            "terminal": bool(shaped.get("terminal")),
            "error_code": error_code,
            "plan_reuse": shaped.get("plan_reuse"),
            "plan_save": shaped.get("plan_save"),
            "budgets": shaped.get("budgets"),
            "hint": shaped.get("hint"),
            "available_finish_refs": shaped.get("available_finish_refs") or [],
            "policy": sess.policy_snapshot,
            "spend": shaped.get("spend"),
            "diagnostics": shaped.get("diagnostics"),
        }
        shaped.setdefault("ok", not bool(shaped.get("error")))
        return _bounded_payload(shaped)

    def _normalize_hosts(self, granted_hosts: Any) -> tuple[list[str] | None, list[str], str | None]:
        if granted_hosts is not None:
            if isinstance(granted_hosts, str) or not isinstance(granted_hosts, (list, tuple)):
                return None, [], "granted_hosts must be a list of host strings or null"
            try:
                requested = []
                for host in granted_hosts:
                    canonical = canonical_site(str(host))
                    if canonical not in requested:
                        requested.append(canonical)
            except (TypeError, ValueError) as e:
                return None, [], f"invalid granted host: {e}"
        else:
            requested = None
        if self.policy.allowed_hosts is None:
            effective_requested = requested[:MAX_GOAL_HOSTS] if requested is not None else None
            return effective_requested, [], None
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
        return effective[:MAX_GOAL_HOSTS], dropped, None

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
            if len(goal) > MAX_GOAL_CHARS:
                raise ValueError(f"goal exceeds {MAX_GOAL_CHARS} characters")
            if len(goal_hosts(goal)) > MAX_GOAL_HOSTS:
                raise ValueError(f"goal names more than {MAX_GOAL_HOSTS} hosts")
            admission_payload = {
                "goal": goal, "metadata": metadata, "max_steps": max_steps, "max_time_s": max_time_s,
                "granted_hosts": granted_hosts, "granted_auth_states": granted_auth_states,
            }
            if _payload_bytes(admission_payload) > MAX_TOOL_INPUT_BYTES:
                raise ValueError(f"tool input exceeds {MAX_TOOL_INPUT_BYTES} bytes")
            if metadata is not None and _payload_bytes(metadata) > MAX_METADATA_BYTES:
                raise ValueError(f"metadata exceeds {MAX_METADATA_BYTES} bytes")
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

        with self._lock:
            if self._shutting_down:
                return self._error("manager_shutting_down", "session manager is shutting down")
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
            return self._error("server_error", f"could not construct Compass engine: {type(e).__name__}: {_safe_error_text(e, max_chars=200)}")

        self._prune(for_capacity=True)
        with self._lock:
            if self._shutting_down or len(self._sessions) >= self.policy.max_sessions:
                try:
                    engine.close_interactive()
                except Exception:  # noqa: BLE001 - admission failure must not leak or mask shutdown
                    pass
                if self._shutting_down:
                    return self._error("manager_shutting_down", "session manager is shutting down")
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
            close_error: Exception | None = None
            try:
                engine.close_interactive()
            except Exception as cleanup_error:  # noqa: BLE001 - cleanup must not mask the start failure
                close_error = cleanup_error
            finally:
                with sess.lock:
                    sess.closed = True
                    sess.terminal = True
                self._remove_session(sess)
            message = f"interactive session start failed: {type(e).__name__}: {_safe_error_text(e, max_chars=200)}"
            if close_error is not None:
                message += ("; cleanup close failed: " + type(close_error).__name__ + ": "
                            + _safe_error_text(close_error, max_chars=200))
            return self._error("start_failed", message, session_id=session_id)

        inventory: dict[str, Any] = {}
        inventory_hosts = sorted(goal_hosts(goal))[:MAX_GOAL_HOSTS]
        if not inventory_hosts and effective_hosts:
            # A goal often names a site indirectly.  Caller-granted hosts have already been
            # intersected with the server allowlist, so they are safe local inventory candidates.
            inventory_hosts = sorted(effective_hosts)[:MAX_GOAL_HOSTS]
        raw_deadline = getattr(engine, "_deadline", None)
        if isinstance(raw_deadline, (int, float)) and not isinstance(raw_deadline, bool) and math.isfinite(float(raw_deadline)):
            session_deadline = float(raw_deadline)
        else:
            session_deadline = time.monotonic() + wall
        inventory_deadline_exceeded = False
        for host in ([] if payload.get("terminal") else inventory_hosts):
            if time.monotonic() >= session_deadline:
                inventory_deadline_exceeded = True
                break
            try:
                inventory[host] = engine.registry.inspect_site(host, refresh=True).to_dict()
            except Exception as e:  # noqa: BLE001 - inventory is diagnostic, never execution evidence
                inventory[host] = {"host": host, "mapped": False, "error": f"inspection failed: {type(e).__name__}"}
        extra: dict[str, Any] = {"site_inventory": inventory}
        if inventory_deadline_exceeded:
            extra["site_inventory_deadline_exceeded"] = True
        if not payload.get("terminal"):
            extra["hint"] = ACTIVE_SESSION_ACTION_HINT
        return self._shape_payload(payload, sess, extra=extra)

    def execute_action(self, session_id: Any, action: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(action, dict):
            return self._error("invalid_request", "action must be a JSON object")
        action, alias_error = self._normalize_action_wire(action)
        if alias_error:
            return self._error("invalid_request", alias_error)
        if _payload_bytes(action) > MAX_TOOL_INPUT_BYTES:
            return self._error("invalid_request", f"action input exceeds {MAX_TOOL_INPUT_BYTES} bytes")
        sess = self._get(session_id)
        if sess is None:
            return self._error("invalid_session", "unknown or expired session_id")
        expired = self._expire_if_idle(sess)
        if expired is not None:
            return expired

        if self._readonly_candidate(action):
            requests, rejection = self._try_enqueue_readonly(sess, [action], strict_batch=False)
            if rejection is not None:
                return rejection
            if requests is not None:
                request = requests[0]
                request.event.wait()
                return request.response or self._error("session_error", "read-only action worker stopped before responding")

        try:
            with sess.cond:
                sess.write_waiting += 1
                while sess.inflight_readonly > 0 and not sess.closed and not sess.terminal:
                    sess.cond.wait()
                sess.write_waiting -= 1
                sess.cond.notify_all()
                payload = sess.engine.execute_interactive_action(action)
                sess.last_used = self._now()
                sess.terminal = bool(payload.get("terminal"))
                sess.closed = bool(payload.get("closed")) or sess.closed
        except Exception as e:  # noqa: BLE001 - engine failure terminates the session fail-closed
            with sess.cond:
                sess.write_waiting = max(0, sess.write_waiting)
                sess.closed = True
                sess.terminal = True
                try:
                    sess.engine.close_interactive()
                except Exception:  # noqa: BLE001 - preserve the original execution error
                    pass
                sess.cond.notify_all()
            return self._error(
                "session_error",
                f"interactive action failed closed: {type(e).__name__}: {_safe_error_text(e, max_chars=200)}",
                session_id=sess.session_id,
            )
        payload = self._restore_withheld_abstain_reason(action, payload)
        return self._shape_payload(payload, sess)

    def execute_batch(self, session_id: Any, actions: Any) -> dict[str, Any]:
        """Run one explicit batch of independently safe read-only actions."""
        if not isinstance(actions, list) or not actions:
            return self._error("invalid_request", "actions must be a non-empty JSON array")
        if len(actions) > MAX_BATCH_ACTIONS:
            return self._error("invalid_request", f"action batch exceeds {MAX_BATCH_ACTIONS} actions")
        if _payload_bytes(actions) > MAX_TOOL_INPUT_BYTES:
            return self._error("invalid_request", f"action batch input exceeds {MAX_TOOL_INPUT_BYTES} bytes")
        normalized: list[dict[str, Any]] = []
        for item in actions:
            if not isinstance(item, dict):
                return self._error("invalid_request", "every batch action must be a JSON object")
            action, alias_error = self._normalize_action_wire(item)
            if alias_error:
                return self._error("invalid_request", alias_error)
            normalized.append(action)
        for action in normalized:
            if not self._readonly_candidate(action):
                return self._error(
                    "invalid_action",
                    "compass_run_batch accepts only independent read-only run_step, call_action, or ensure_map actions",
                )
        sess = self._get(session_id)
        if sess is None:
            return self._error("invalid_session", "unknown or expired session_id")
        expired = self._expire_if_idle(sess)
        if expired is not None:
            return expired

        requests, rejection = self._try_enqueue_readonly(sess, normalized, strict_batch=True)
        if rejection is not None:
            return rejection
        if requests is None:
            return self._error("session_error", "read-only batch could not be admitted")
        responses = []
        for request in requests:
            request.event.wait()
            responses.append(request.response or self._error("session_error", "read-only batch worker stopped before responding"))
        base = dict(responses[-1]) if responses else self._error("session_error", "read-only batch returned no responses")
        entries = []
        for response in responses:
            action_payload = response.get("action") if isinstance(response.get("action"), dict) else {}
            untrusted = response.get("untrusted_data") if isinstance(response.get("untrusted_data"), dict) else {}
            entries.append({
                "id": action_payload.get("id") or response.get("action_id"),
                "type": action_payload.get("type"),
                "status": action_payload.get("status") or response.get("status"),
                "output": untrusted.get("action_output"),
                "error": action_payload.get("error"),
                "diagnostic": response.get("diagnostic"),
            })
        if not base.get("terminal"):
            first_bad = next((entry for entry in entries if entry.get("status") not in {"ok", "skipped"}), None)
            base["ok"] = first_bad is None
            base["status"] = "ok" if first_bad is None else first_bad.get("status") or "failed"
        base["batch_size"] = len(entries)
        base["batch"] = entries
        return _bounded_payload(base)

    def session_status(self, session_id: Any) -> dict[str, Any]:
        sess = self._get(session_id)
        if sess is None:
            return self._error("invalid_session", "unknown or expired session_id")
        expired = self._expire_if_idle(sess)
        if expired is not None:
            return expired
        try:
            with sess.cond:
                while sess.inflight_readonly > 0 and not sess.closed and not sess.terminal:
                    sess.cond.wait()
                payload = sess.engine.interactive_status()
                sess.last_used = self._now()
        except Exception as e:  # noqa: BLE001 - status construction is part of the trusted boundary
            with sess.cond:
                sess.closed = True
                sess.terminal = True
                try:
                    sess.engine.close_interactive()
                except Exception:  # noqa: BLE001
                    pass
            return self._error(
                "session_error",
                f"interactive status failed closed: {type(e).__name__}: {_safe_error_text(e, max_chars=200)}",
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
            self._remove_session(sess)
            return self._error(
                "close_failed",
                f"interactive session close failed: {type(e).__name__}: {_safe_error_text(e, max_chars=200)}",
                session_id=sess.session_id,
            )
        return self._shape_payload(payload, sess)

    def session_count(self) -> int:
        self._prune()
        with self._lock:
            return len(self._sessions)

    def close_all(self) -> None:
        self._sweep_stop.set()
        with self._lock:
            self._shutting_down = True
            sessions = list(self._sessions.values())
            self._sessions.clear()
        for sess in sessions:
            with sess.cond:
                while sess.inflight_readonly > 0:
                    sess.cond.wait()
                sess.closed = True
                sess.terminal = True
                try:
                    sess.engine.close_interactive()
                except Exception:  # noqa: BLE001 - shutdown must continue releasing the remaining sessions
                    pass
                sess.cond.notify_all()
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
