"""Core Plan → Execute → Observe/Reason → Replan loop for the Atlas triager."""
from __future__ import annotations

import inspect
import json
import re
import time
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Callable

from .. import llm, runtime, scriptgen
from ..contract import ExecutionReceipt, StepSpec
from .compute import ComputeError, evaluate
from .models import GoalSpec, StepTrace, TriagerAction, TriagerResult, receipt_public_dict
from .safety import (BudgetTracker, Budgets, commit_block_reason, default_start_url,
                     effective_effect_class, external_commit_intent, normalize_host,
                     validate_start_url)
from .site_registry import SiteRegistry


PLANNER_SYSTEM = """You are the planning and reasoning stage of Atlas Triager.
Atlas executes browser leaf steps separately and returns verified execution receipts. You do not browse directly,
do not write browser code, and never use parametric memory for facts that must come from the web.

Return exactly one JSON object of the form {"actions": [ ... ]}. No prose, markdown, or code fences.

Action types:
1. {"type":"inspect_site","id":"inspect-1","host":"<host>"} — read Atlas's local capability store for a host.
   Use this before the first step on a host when you do not already have a fresh capability report.
2. {"type":"ensure_map","id":"map-1","host":"<host>","start_url":"<optional url>","stale":false} — create or refresh
   a first-contact map only when inspection says the host is unmapped or the needed capability is missing/stale.
3. {"type":"run_step","id":"step-1","task":"<atomic browser task>","site":"<host>","start_url":"<optional url>",
   "task_kind":"extract_value|extract_records|navigate|mutate",
   "effect_class":"read_only|session_write|external_commit",
   "output_schema":{},"postcondition":{},"session":"<optional label>","depends_on":["step-0"]}
   For extract_records, output_schema may use {"fields":["field-a","field-b"],"min_items":1,"max_items":100,
   "strict_fields":true}; postcondition may use url_contains, url_regex, text_contains, not_text_contains, min_items
   or max_items. Make each step atomic. Use extract_records for tables/lists. Use mutate only for in-session changes. Use
   external_commit only for irreversible outside-world submission/payment/deletion/sending. Reuse the same session
   label only when later browser state genuinely depends on an earlier step. The context lists active session labels/ids.
4. {"type":"compute","id":"calc-1","expression":"<safe expression>","inputs":{"name":"@step-1.output"},
   "depends_on":["step-1"]} — deterministic arithmetic/comparison/sorting over verified values. Supported functions:
   len, sum, min, max, sorted, round, abs, int, float, str, bool, list, pluck, where, first. For sorted/min/max/sum,
   key may be a field-path string; pluck(rows, "field") extracts a field list and where(rows, "field", "<", value) filters.
5. {"type":"finish","id":"finish","result":<final JSON result>,"sources":["step-1","calc-1"]} — only when every web
   fact in result is grounded in successful verified receipts or computes derived from them.
6. {"type":"abstain","id":"abstain","result":{"found":false},"reason":"<why>"} — when evidence is missing, blocked,
   external, or not found. Never invent a value.
7. {"type":"request_approval","id":"approval","reason":"<what needs approval>"} — for an external commit when the
   caller has not explicitly approved commits.

References and dependencies:
- "depends_on" names action ids that must complete successfully first. References imply dependencies even when depends_on is omitted. Action ids must be unique across the whole run.
- Exact strings like "@step-1" or "@step-1.output" in inputs/result/task/start_url are replaced with that action's
  verified output. Nested paths such as "@step-1.output.items.0.price" are supported.
- "{{step-1.output}}" may be embedded inside a longer task string.
- A reference may only point to a successful earlier action. If it cannot resolve, the action will not execute.

Planning rules:
- Prefer existing maps/actions/script shapes when inspection shows them; map a host only when needed.
- Independent read-only leaf steps on different hosts may be emitted in one batch; use dependencies when ordering matters.
- Do not emit more actions than needed. Replan after observing receipts when the next action depends on what was found.
- After a failed mutating step, never repeat it unchanged. Use the automatic/read-only observation in the transcript and
  decide whether a different, justified step is appropriate.
- If a receipt is failed, abstained, external, blocked, or unverified, either choose a genuinely different evidence path
  or abstain. Do not fill gaps from memory.
- Final results should be compact JSON using exactly the keys requested by the goal. Include no unsupported extra keys.
"""


class PlannerError(RuntimeError):
    """The planner response was missing or malformed."""


class ResolutionError(ValueError):
    """An action reference could not be resolved from successful prior values."""


_REF_TEMPLATE_RE = re.compile(r"\{\{\s*@?([A-Za-z0-9_-]+(?:\.[A-Za-z0-9_\-]+)*)\s*\}\}")
_REF_EXACT_RE = re.compile(r"^@([A-Za-z0-9_-]+(?:\.[A-Za-z0-9_\-]+)*)$")


def _default_complete(spec, system: str, prompt: str, json_schema: dict | None = None, timeout_s: float = 180):
    from .. import providers
    return providers.complete(spec, system, prompt, json_schema=json_schema, timeout_s=timeout_s)


def _leaf_model_name(model: Any) -> str:
    """Strip routing syntax for the existing leaf caller while preserving bare Claude/OpenAI model ids."""
    text = str(model or "gpt-6.1-sol").strip()
    if "@" in text:
        text = text.rsplit("@", 1)[0]
    if ":" in text:
        text = text.split(":", 1)[1]
    lower = text.lower()
    if lower in ("claude-opus", "claude-opus-5-5", "opus"):
        return "claude-opus"
    if lower in ("claude-sonnet", "claude-sonnet-5-5", "sonnet"):
        return "claude-sonnet"
    aliases = {"sol": "gpt-6.1-sol"}
    return aliases.get(lower, text)


def _jsonable(value: Any) -> Any:
    try:
        json.dumps(value)
        return value
    except (TypeError, ValueError):
        return repr(value)


def _shrink(value: Any, *, depth: int = 0, max_depth: int = 5, max_items: int = 24, max_chars: int = 700) -> Any:
    """Bounded JSON-ish rendering for planner context."""
    if isinstance(value, str):
        return value if len(value) <= max_chars else value[:max_chars] + f"…<{len(value) - max_chars} chars>"
    if value is None or isinstance(value, (bool, int, float)):
        return value
    if depth >= max_depth:
        return "…"
    if isinstance(value, (list, tuple)):
        out = [_shrink(x, depth=depth + 1, max_depth=max_depth, max_items=max_items, max_chars=max_chars)
               for x in list(value)[:max_items]]
        if len(value) > max_items:
            out.append(f"…<{len(value) - max_items} more items>")
        return out
    if isinstance(value, dict):
        keys = list(value)[:max_items]
        out = {str(k): _shrink(value[k], depth=depth + 1, max_depth=max_depth, max_items=max_items, max_chars=max_chars)
               for k in keys}
        if len(value) > max_items:
            out["…"] = f"{len(value) - max_items} more keys"
        return out
    return repr(value)[:max_chars]


def _response_parts(response: Any) -> tuple[str, Any, dict[str, Any]]:
    """Accept either the provider LLMResponse or a lightweight fake/dict in tests."""
    if isinstance(response, dict):
        text = response.get("text") or ""
        obj = response.get("json")
        meta = {k: response.get(k) for k in ("provider", "billing_mode", "model", "latency_s", "usd", "tokens")
                if k in response}
    else:
        text = getattr(response, "text", "") or ""
        obj = getattr(response, "json", None)
        keys = ("provider", "billing_mode", "model", "latency_s", "usd", "tokens", "requested_model", "fallback_from")
        meta = {k: getattr(response, k) for k in keys if hasattr(response, k)}
    if obj is None:
        obj = llm.parse_json(text)
    return text, obj, meta


def normalize_receipt(value: Any, spec: StepSpec) -> ExecutionReceipt:
    if isinstance(value, ExecutionReceipt):
        return value
    if isinstance(value, dict):
        return ExecutionReceipt.from_dict(value)
    raise TypeError(f"solve_step returned {type(value).__name__}, expected ExecutionReceipt or dict")


class TriagerEngine:
    """Provider- and leaf-injectable triager engine.

    ``complete`` must implement the providers.complete interface.  ``solve_step`` defaults to
    ``atlas.scriptgen.solve_step`` but tests can substitute a synchronous fake.
    """

    def __init__(
        self,
        *,
        triager_model: Any = "claude:claude-opus-5-5",
        leaf_model: Any = "openai:gpt-6.1-sol@medium",
        complete: Callable | None = None,
        solve_step: Callable | None = None,
        registry: SiteRegistry | None = None,
        session_factory: Callable | None = None,
        close_session: Callable | None = None,
        commit_approved: bool = False,
        max_parallel: int = 3,
        max_writes: int = 3,
        planner_timeout_s: float = 180.0,
    ):
        self.triager_model = triager_model
        self.leaf_model = leaf_model
        leaf_text = str(leaf_model or "")
        leaf_provider = leaf_text.split(":", 1)[0].strip().casefold() if ":" in leaf_text else ""
        if leaf_provider in ("devin", "antigravity", "agy"):
            raise ValueError(f"{leaf_provider} is not a supported leaf execution model; use an OpenAI or Claude leaf model")
        if "@" in leaf_text:
            leaf_effort = leaf_text.rsplit("@", 1)[1].strip().casefold()
            if leaf_effort and leaf_effort != "medium":
                raise ValueError("leaf effort other than medium is not supported by the current script-generation path")
        self.leaf_model_name = _leaf_model_name(leaf_model)
        self.complete = complete or _default_complete
        self.solve_step = solve_step or scriptgen.solve_step
        self.registry = registry or SiteRegistry()
        self.session_factory = session_factory or runtime.open_session
        self.close_session = close_session or runtime.close_session
        self.commit_approved = bool(commit_approved)
        self.max_parallel = max(1, int(max_parallel))
        self.max_writes = max(1, int(max_writes))
        self.planner_timeout_s = float(planner_timeout_s)

        self.values: dict[str, dict[str, Any]] = {}
        self.traces: list[StepTrace] = []
        self.receipts: list[dict[str, Any]] = []
        self.provider_responses: list[dict[str, Any]] = []
        self.errors: list[str] = []
        self.planner_calls = 0
        self.planner_usd = 0.0
        self.planner_latency_s = 0.0
        self.leaf_llm_calls = 0.0
        self.leaf_usd = 0.0
        self._planner_parse_errors: list[str] = []
        self._sessions: dict[str, tuple[Any, str]] = {}
        self._mutation_failure_fingerprints: set[str] = set()
        self._approval_override: dict[str, Any] | None = None
        self._action_serial = 0

    # ------------------------------------------------------------------ public

    def run(self, goal: GoalSpec | str) -> TriagerResult:
        spec = goal if isinstance(goal, GoalSpec) else GoalSpec(str(goal), commit_approved=self.commit_approved)
        if isinstance(goal, GoalSpec):
            spec.commit_approved = bool(spec.commit_approved or self.commit_approved)
        self.commit_approved = bool(spec.commit_approved)
        started = time.perf_counter()
        budgets = Budgets(max_turns=spec.max_turns, max_steps=spec.max_steps, max_time_s=spec.max_time_s,
                          max_parallel=self.max_parallel)
        tracker = BudgetTracker(budgets)
        result: TriagerResult | None = None
        try:
            commit_phrase = external_commit_intent(spec.goal)
            if commit_phrase and not spec.commit_approved:
                result = self._make_result(
                    status="approval_required",
                    result=None,
                    reason=f"goal contains irreversible external-commit language ({commit_phrase!r}); explicit approval is required",
                    latency_s=time.perf_counter() - started,
                    metadata={"commit_intent": commit_phrase, "gate": "goal"},
                )
                return result

            while True:
                exhausted = tracker.exhausted()
                if exhausted:
                    result = self._make_result(status="failed", result=None, reason=exhausted,
                                               latency_s=time.perf_counter() - started)
                    return result
                tracker.start_turn()
                try:
                    actions = self._plan(spec)
                except Exception as e:  # noqa: BLE001 - provider/parse failure becomes a bounded run result
                    if isinstance(e, PlannerError):
                        self._planner_parse_errors.append(str(e))
                        self.errors.append(str(e))
                        continue
                    result = self._make_result(status="failed", result=None,
                                               reason=f"planner call failed: {type(e).__name__}: {str(e)[:300]}",
                                               latency_s=time.perf_counter() - started,
                                               errors=[str(e)])
                    return result

                terminal = self._execute_batch(actions, tracker)
                if self._approval_override is not None:
                    over = self._approval_override
                    result = self._make_result(status="approval_required", result=None, reason=over["reason"],
                                               latency_s=time.perf_counter() - started, metadata=over)
                    return result
                if terminal is not None:
                    terminal.latency_s = time.perf_counter() - started
                    return terminal
        finally:
            self._close_sessions()
            if result is not None:
                result.metadata.setdefault("sessions_closed", True)

    # ------------------------------------------------------------------ planner

    def _plan(self, spec: GoalSpec) -> list[TriagerAction]:
        prompt = self._planner_prompt(spec)
        response = self.complete(self.triager_model, PLANNER_SYSTEM, prompt, json_schema=None,
                                 timeout_s=self.planner_timeout_s)
        self.planner_calls += 1
        text, obj, meta = _response_parts(response)
        try:
            self.planner_usd += float(meta.get("usd") or 0.0)
            self.planner_latency_s += float(meta.get("latency_s") or 0.0)
        except (TypeError, ValueError):
            pass
        if meta:
            self.provider_responses.append(meta)
        if obj is None:
            raise PlannerError(f"planner returned no JSON object: {text[:240]!r}")
        raw_actions = self._extract_action_objects(obj)
        actions: list[TriagerAction] = []
        errs: list[str] = []
        for i, raw in enumerate(raw_actions):
            try:
                action = TriagerAction.from_dict(raw)
                for dep in self._reference_dependencies(action):
                    if dep != action.id and dep not in action.depends_on:
                        action.depends_on.append(dep)
                if not action.id:
                    action.id = self._fresh_action_id(action.type)
                if action.id in self.values or any(a.id == action.id for a in actions):
                    raise ValueError(f"duplicate action id {action.id!r}")
                actions.append(action)
            except ValueError as e:
                errs.append(f"action {i}: {e}")
        if errs:
            raise PlannerError("invalid planner actions: " + "; ".join(errs))
        if not actions:
            raise PlannerError("planner returned an empty action list")
        return actions

    def _reference_dependencies(self, action: TriagerAction) -> list[str]:
        """Action ids referenced by templated fields; references imply data dependencies."""
        deps: list[str] = []

        def scan(value: Any) -> None:
            if isinstance(value, dict):
                if isinstance(value.get("$ref"), str):
                    token = value["$ref"].strip().lstrip("@")
                    if token:
                        deps.append(token.split(".", 1)[0])
                for v in value.values():
                    scan(v)
                return
            if isinstance(value, list):
                for v in value:
                    scan(v)
                return
            if not isinstance(value, str):
                return
            exact = _REF_EXACT_RE.match(value.strip())
            if exact:
                deps.append(exact.group(1).split(".", 1)[0])
            for match in _REF_TEMPLATE_RE.finditer(value):
                deps.append(match.group(1).split(".", 1)[0])

        for value in (action.host, action.site, action.start_url, action.task, action.output_schema,
                      action.postcondition, action.inputs, action.result):
            scan(value)
        out: list[str] = []
        for dep in deps:
            if dep and dep not in out:
                out.append(dep)
        return out

    def _extract_action_objects(self, obj: Any) -> list[dict[str, Any]]:
        if isinstance(obj, list):
            return obj
        if not isinstance(obj, dict):
            raise PlannerError(f"planner JSON must be an object or action list, got {type(obj).__name__}")
        actions = obj.get("actions")
        if isinstance(actions, list):
            return actions
        one = obj.get("action")
        if isinstance(one, dict):
            return [one]
        if "type" in obj or "do" in obj:
            return [obj]
        raise PlannerError("planner JSON has no 'actions' list or 'action' object")

    def _planner_prompt(self, spec: GoalSpec) -> str:
        observations = []
        for trace in self.traces[-30:]:
            row = {
                "id": trace.action_id,
                "type": trace.action_type,
                "status": trace.status,
                "host": trace.host,
                "output": _shrink(trace.output),
                "error": trace.error,
            }
            if trace.receipt:
                row["receipt"] = {
                    "ok": trace.receipt.get("ok"),
                    "status": trace.receipt.get("status"),
                    "verified": trace.receipt.get("verified"),
                    "final_url": trace.receipt.get("final_url"),
                    "errors": _shrink(trace.receipt.get("errors") or []),
                    "script_actions": trace.receipt.get("script_actions") or [],
                }
            observations.append(row)
        ctx = {
            "goal": spec.goal,
            "commit_approved": bool(spec.commit_approved),
            "budgets": {"max_turns": spec.max_turns, "max_steps": spec.max_steps, "max_time_s": spec.max_time_s},
            "observations_newest_last": observations,
            "sessions": {label: sid for label, (_handle, sid) in self._sessions.items()},
            "planner_errors_to_correct": self._planner_parse_errors[-4:],
        }
        return json.dumps(ctx, ensure_ascii=False, indent=1)

    # ------------------------------------------------------------------ batch execution

    def _execute_batch(self, actions: list[TriagerAction], tracker: BudgetTracker) -> TriagerResult | None:
        terminal_actions = [a for a in actions if a.type in ("finish", "abstain", "request_approval")]
        work_actions = [a for a in actions if a.type not in ("finish", "abstain", "request_approval")]
        pending = list(work_actions)

        while pending:
            ready, blocked = self._ready_actions(pending)
            if not ready:
                if blocked:
                    for action, why in blocked:
                        self._record_simple_trace(action, "skipped", error=why)
                else:
                    for action in pending:
                        self._record_simple_trace(action, "skipped",
                                                  error="dependencies unresolved or cyclic: " + self._dependency_state(action))
                break
            self._execute_ready(ready, tracker)
            done = {a.id for a in ready}
            skipped_or_not_done = []
            for a in pending:
                if a.id not in done:
                    skipped_or_not_done.append(a)
            pending = skipped_or_not_done

        for terminal in terminal_actions:
            state = self._dependency_state(terminal)
            if state == "ready":
                return self._execute_terminal(terminal)
            self._record_simple_trace(terminal, "skipped", error=f"terminal dependencies not satisfied: {state}")
        return None

    def _ready_actions(self, pending: list[TriagerAction]) -> tuple[list[TriagerAction], list[tuple[TriagerAction, str]]]:
        ready: list[TriagerAction] = []
        blocked: list[tuple[TriagerAction, str]] = []
        for action in pending:
            state = self._dependency_state(action)
            if state == "ready":
                ready.append(action)
            elif state.startswith("failed:"):
                blocked.append((action, state))
        # Actions whose dependencies simply have not run yet are neither ready nor terminally blocked.
        return ready, blocked

    def _dependency_state(self, action: TriagerAction) -> str:
        missing = []
        failed = []
        for dep in action.depends_on:
            rec = self.values.get(dep)
            if rec is None:
                missing.append(dep)
            elif rec.get("status") != "ok":
                failed.append(f"{dep} ({rec.get('status')})")
        if failed:
            return "failed: dependency unsuccessful: " + ", ".join(failed)
        if missing:
            return "missing: " + ", ".join(missing)
        return "ready"

    def _execute_ready(self, ready: list[TriagerAction], tracker: BudgetTracker) -> None:
        parallel: list[tuple[TriagerAction, StepSpec]] = []
        parallel_hosts: set[str] = set()
        sequential: list[TriagerAction] = []

        for action in ready:
            if action.type == "run_step":
                spec, error = self._prepare_run_spec(action)
                if error:
                    self._record_simple_trace(action, "failed", error=error)
                    continue
                host_key = normalize_host(spec.site or spec.start_url) or spec.site or ""
                if (spec.effect_class == "read_only" and not spec.session_id and host_key
                        and host_key not in parallel_hosts):
                    parallel_hosts.add(host_key)
                    parallel.append((action, spec))
                else:
                    sequential.append((action, spec))
            else:
                sequential.append(action)

        # Sequential actions include sessioned/mutating writes, duplicate-host reads, and non-browser actions.
        for item in sequential:
            if isinstance(item, tuple):
                action, spec = item
                self._execute_prepared_run(action, spec, tracker)
            else:
                self._execute_non_run(item, tracker)

        for start in range(0, len(parallel), max(1, tracker.budgets.max_parallel)):
            chunk = parallel[start:start + tracker.budgets.max_parallel]
            if len(chunk) == 1:
                action, spec = chunk[0]
                self._execute_prepared_run(action, spec, tracker)
                continue
            runnable: list[tuple[TriagerAction, StepSpec]] = []
            for action, spec in chunk:
                if not self._consume_step(tracker):
                    self._record_simple_trace(action, "skipped", error="step budget exhausted before execution")
                    continue
                runnable.append((action, spec))
            if not runnable:
                continue
            results: dict[str, tuple[Any, str | None, float]] = {}
            with ThreadPoolExecutor(max_workers=len(runnable)) as pool:
                futures = {pool.submit(self._call_leaf, spec): (action, spec, time.perf_counter())
                           for action, spec in runnable}
                for fut, (action, spec, t0) in futures.items():
                    try:
                        value = fut.result()
                        results[action.id] = (value, None, time.perf_counter() - t0)
                    except Exception as e:  # noqa: BLE001 - leaf exceptions are receipt failures
                        results[action.id] = (None, f"{type(e).__name__}: {str(e)[:240]}", time.perf_counter() - t0)
            for action, spec in runnable:
                value, error, latency = results[action.id]
                self._postprocess_leaf(action, spec, value, error, latency, tracker=tracker)

    def _consume_step(self, tracker: BudgetTracker) -> bool:
        if tracker.steps >= tracker.budgets.max_steps or tracker.elapsed_s >= tracker.budgets.max_time_s:
            return False
        tracker.count_step()
        return True

    # ------------------------------------------------------------------ individual actions

    def _execute_non_run(self, action: TriagerAction, tracker: BudgetTracker) -> None:
        if not self._consume_step(tracker):
            self._record_simple_trace(action, "skipped", error="step budget exhausted before execution")
            return
        t0 = time.perf_counter()
        try:
            if action.type == "inspect_site":
                host = self._resolve_refs(action.host or action.site)
                if not host:
                    raise ResolutionError("inspect_site requires host")
                report = self.registry.inspect_site(str(host), refresh=True)
                status = "failed" if report.error else "ok"
                self._record_value_trace(action, status=status, output=report.to_dict(), host=report.host,
                                         error=report.error, latency=time.perf_counter() - t0)
                return
            if action.type == "ensure_map":
                host = self._resolve_refs(action.host or action.site)
                if not host:
                    raise ResolutionError("ensure_map requires host")
                start_url = self._resolve_refs(action.start_url) if action.start_url else None
                if start_url is not None and not isinstance(start_url, str):
                    start_url = str(start_url)
                url_error = validate_start_url(start_url, str(host)) if start_url else None
                if url_error:
                    raise ResolutionError(url_error)
                m, info = self.registry.ensure_map(str(host), start_url, stale=action.stale)
                status = "ok" if m else ("external" if info.get("external") else "failed")
                error = info.get("external") or info.get("error")
                self._record_value_trace(action, status=status, output={"mapped": bool(m), **dict(info)},
                                         host=normalize_host(str(host)) or str(host), error=error,
                                         latency=time.perf_counter() - t0)
                return
            if action.type == "compute":
                inputs = self._resolve_refs(action.inputs)
                if not isinstance(inputs, dict):
                    raise ResolutionError("compute inputs must resolve to an object")
                value = evaluate(action.expression or "", inputs)
                self._record_value_trace(action, status="ok", output=value, latency=time.perf_counter() - t0)
                return
            raise ResolutionError(f"unsupported non-run action {action.type!r}")
        except (ResolutionError, ComputeError, ValueError, TypeError) as e:
            self._record_simple_trace(action, "failed", error=str(e), latency=time.perf_counter() - t0)
        except Exception as e:  # noqa: BLE001 - inspection/mapping implementations are external boundaries
            self._record_simple_trace(action, "failed", error=f"{type(e).__name__}: {str(e)[:240]}",
                                      latency=time.perf_counter() - t0)

    def _prepare_run_spec(self, action: TriagerAction) -> tuple[StepSpec | None, str | None]:
        try:
            task = self._resolve_refs(action.task)
            if isinstance(task, (dict, list)):
                task = json.dumps(task, ensure_ascii=False)
            if not isinstance(task, str) or not task.strip():
                raise ResolutionError("run_step requires a non-empty task")

            start_url = self._resolve_refs(action.start_url) if action.start_url else None
            if start_url is not None and not isinstance(start_url, str):
                start_url = str(start_url)
            site = self._resolve_refs(action.site or action.host) if (action.site or action.host) else None
            if site is not None and not isinstance(site, str):
                site = str(site)
            if not site and start_url:
                site = normalize_host(start_url)
            if not site:
                raise ResolutionError("run_step requires site/host or a start_url")

            url_error = validate_start_url(start_url, site) if start_url else None
            if url_error:
                raise ResolutionError(url_error)
            if not start_url:
                report = self.registry.inspect_site(site)
                start_url = report.base_url or default_start_url(site)
                url_error = validate_start_url(start_url, site)
                if url_error:
                    raise ResolutionError(url_error)

            output_schema = self._resolve_refs(action.output_schema) if action.output_schema else None
            postcondition = self._resolve_refs(action.postcondition) if action.postcondition else None
            effect = effective_effect_class(task, action.effect_class, action.task_kind)
            session_label = action.session
            if not session_label and (action.task_kind == "mutate" or effect != "read_only"):
                # A mutation must be observable in the same live page if it fails.  Give it an implicit per-host
                # session when the planner forgot to name one; the handle is closed at the end of the triage run.
                session_label = f"mutation:{normalize_host(site) or site}"
            session_id = self._session_id(session_label) if session_label else None
            answer_format = action.raw.get("answer_format") if isinstance(action.raw.get("answer_format"), str) else None
            spec = StepSpec(
                task=task.strip(),
                site=site,
                start_url=start_url,
                id=action.id,
                task_kind=action.task_kind,
                effect_class=effect,
                output_schema=output_schema,
                postcondition=postcondition,
                session_id=session_id,
                auth_state=action.auth_state,
                answer_format=answer_format,
                approved_commit=self.commit_approved,
                allow_mutation_retry=action.allow_mutation_retry,
            )
            return spec, None
        except (ResolutionError, ValueError, TypeError) as e:
            return None, str(e)

    def _execute_prepared_run(self, action: TriagerAction, spec: StepSpec, tracker: BudgetTracker) -> None:
        reason = commit_block_reason(spec, self.commit_approved)
        if reason:
            error = f"external commit blocked: {reason}"
            self._approval_override = {"reason": error, "action_id": action.id, "gate": "step"}
            self._record_simple_trace(action, "blocked_policy", error=error, host=spec.site)
            return
        fingerprint = self._mutation_fingerprint(spec)
        if fingerprint in self._mutation_failure_fingerprints:
            self._record_simple_trace(
                action, "skipped", host=spec.site,
                error="same mutating step already failed in this run; exact single-shot mutation repeats are refused",
            )
            return
        if not self._consume_step(tracker):
            self._record_simple_trace(action, "skipped", error="step budget exhausted before execution", host=spec.site)
            return
        t0 = time.perf_counter()
        try:
            value = self._call_leaf(spec)
            self._postprocess_leaf(action, spec, value, None, time.perf_counter() - t0, tracker=tracker)
        except Exception as e:  # noqa: BLE001 - leaf exceptions are receipt failures
            self._postprocess_leaf(action, spec, None, f"{type(e).__name__}: {str(e)[:240]}", time.perf_counter() - t0, tracker=tracker)

    def _call_leaf(self, spec: StepSpec) -> Any:
        try:
            sig = inspect.signature(self.solve_step)
            params = sig.parameters
            accepts_kwargs = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values())
            if accepts_kwargs or "max_writes" in params:
                return self.solve_step(spec, self.leaf_model_name, max_writes=self.max_writes, verify_model=None,
                                       reuse=True, legacy=False)
        except (TypeError, ValueError):
            pass
        return self.solve_step(spec, self.leaf_model_name)

    def _postprocess_leaf(self, action: TriagerAction, spec: StepSpec, value: Any,
                          call_error: str | None, latency: float, tracker: BudgetTracker | None = None) -> None:
        if call_error is not None:
            receipt = ExecutionReceipt(task_id=spec.id, site=spec.site or "", task_kind=spec.task_kind,
                                       effect_class=spec.effect_class, status="failed", verified=False,
                                       output=None, output_type="none", final_url=spec.start_url,
                                       session_id=spec.session_id, latency_s=latency, errors=[call_error])
        else:
            try:
                receipt = normalize_receipt(value, spec)
            except Exception as e:  # noqa: BLE001
                receipt = ExecutionReceipt(task_id=spec.id, site=spec.site or "", task_kind=spec.task_kind,
                                           effect_class=spec.effect_class, status="failed", verified=False,
                                           output=None, output_type="none", final_url=spec.start_url,
                                           session_id=spec.session_id, latency_s=latency,
                                           errors=[f"invalid leaf receipt: {type(e).__name__}: {e}"])
        public = receipt_public_dict(receipt)
        self.receipts.append(public)
        self.leaf_llm_calls += float(receipt.llm_calls or 0.0)
        self.leaf_usd += float(receipt.usd or 0.0)
        status = "ok" if receipt.ok else ("external" if receipt.status == "external" else "failed")
        error = "; ".join(receipt.errors[:2]) if receipt.errors else (None if receipt.ok else receipt.status)
        self._record_value_trace(action, status=status, output=receipt.output, host=receipt.site or spec.site,
                                 error=error, latency=latency, receipt=public,
                                 llm_calls=float(receipt.llm_calls or 0.0), usd=float(receipt.usd or 0.0))
        fingerprint = self._mutation_fingerprint(spec)
        if self._is_failed_mutation(spec, receipt):
            self._mutation_failure_fingerprints.add(fingerprint)
            self._automatic_mutation_reread(action, spec, receipt, tracker=tracker)

    # ------------------------------------------------------------------ mutation observation

    def _mutation_fingerprint(self, spec: StepSpec) -> str | None:
        if spec.task_kind != "mutate" and spec.effect_class == "read_only":
            return None
        return json.dumps([spec.site or "", spec.task_kind, spec.effect_class, " ".join(spec.task.split()).casefold()],
                          separators=(",", ":"))

    def _is_failed_mutation(self, spec: StepSpec, receipt: ExecutionReceipt) -> bool:
        if spec.effect_class == "external_commit" or spec.task_kind != "mutate" and spec.effect_class == "read_only":
            return False
        return receipt.status in ("failed", "abstained")

    def _automatic_mutation_reread(self, action: TriagerAction, spec: StepSpec, receipt: ExecutionReceipt,
                                   tracker: BudgetTracker | None = None) -> None:
        if tracker is not None and not self._consume_step(tracker):
            self.errors.append("step budget exhausted before automatic mutation reread")
            return
        obs_id = self._fresh_action_id(action.id + "-reread")
        obs_task = (
            "Read the current browser page state without clicking, typing, submitting, navigating away, or otherwise "
            "mutating it. Determine whether the intended prior change appears complete, partially complete, absent, "
            "or uncertain, and report the relevant visible state. Intended prior change: " + spec.task[:1200]
        )
        obs_spec = StepSpec(task=obs_task, site=spec.site, start_url=receipt.final_url or spec.start_url,
                            id=obs_id, task_kind="extract_value", effect_class="read_only",
                            session_id=spec.session_id, approved_commit=False)
        t0 = time.perf_counter()
        pseudo = TriagerAction(type="run_step", id=obs_id, host=spec.site, start_url=obs_spec.start_url,
                               task=obs_task, task_kind="extract_value", effect_class="read_only",
                               raw={"automatic": "mutation_reread", "observes": action.id})
        try:
            value = self._call_leaf(obs_spec)
            obs_receipt = normalize_receipt(value, obs_spec)
            error = None
        except Exception as e:  # noqa: BLE001
            obs_receipt = ExecutionReceipt(task_id=obs_id, site=spec.site or "", task_kind="extract_value",
                                           effect_class="read_only", status="failed", verified=False,
                                           output=None, output_type="none", final_url=receipt.final_url or spec.start_url,
                                           session_id=spec.session_id, latency_s=time.perf_counter() - t0,
                                           errors=[f"mutation reread failed: {type(e).__name__}: {str(e)[:200]}"])
            error = obs_receipt.errors[0]
        public = receipt_public_dict(obs_receipt)
        self.receipts.append(public)
        self.leaf_llm_calls += float(obs_receipt.llm_calls or 0.0)
        self.leaf_usd += float(obs_receipt.usd or 0.0)
        if obs_receipt.script_actions:
            error = (error + "; " if error else "") + "mutation reread was not action-free; its state observation is not trusted"
        status = "ok" if obs_receipt.ok and not obs_receipt.script_actions else "failed"
        if error is None and not obs_receipt.ok:
            error = "; ".join(obs_receipt.errors[:2]) if obs_receipt.errors else obs_receipt.status
        trace = StepTrace(action_id=obs_id, action_type="run_step", status=status, latency_s=time.perf_counter() - t0,
                          host=spec.site, action=pseudo.to_dict(), receipt=public, output=obs_receipt.output,
                          error=error, automatic=True, llm_calls=float(obs_receipt.llm_calls or 0.0),
                          usd=float(obs_receipt.usd or 0.0))
        self.traces.append(trace)
        self.values[obs_id] = {"status": status, "output": obs_receipt.output, "type": "run_step", "host": spec.site,
                               "automatic": True, "observes": action.id}

    # ------------------------------------------------------------------ terminal actions

    def _execute_terminal(self, action: TriagerAction) -> TriagerResult:
        if action.type == "request_approval":
            reason = action.reason or "external commit approval is required"
            self._record_simple_trace(action, "ok", output={"approval_required": True}, error=None)
            return self._make_result(status="approval_required", result=None, reason=reason)
        if action.type == "abstain":
            try:
                result = self._resolve_refs(action.result)
            except ResolutionError:
                result = action.result
            reason = action.reason or "evidence was unavailable, blocked, external, or insufficient"
            status = "not_found" if "not found" in reason.casefold() or (isinstance(result, dict) and result.get("found") is False) else "abstained"
            self._record_value_trace(action, status="ok", output=result)
            return self._make_result(status=status, result=result, reason=reason)

        # finish: resolve references, then enforce minimum grounding in ok+verified leaf evidence.
        try:
            result = self._resolve_refs(action.result)
        except ResolutionError as e:
            reason = f"finish result reference could not be resolved: {e}"
            self._record_simple_trace(action, "failed", error=reason)
            return self._make_result(status="abstained", result=None, reason=reason)
        ok_leaf = [r for r in self.receipts if r.get("ok") is True and r.get("verified") is True]
        if not ok_leaf:
            reason = "finish refused: no successful verified leaf receipt grounds the answer"
            self._record_simple_trace(action, "failed", error=reason)
            return self._make_result(status="abstained", result=None, reason=reason)
        bad_sources = []
        for source in action.sources:
            rec = self.values.get(source)
            if rec is None or rec.get("status") != "ok":
                bad_sources.append(source)
        if bad_sources:
            reason = "finish sources are missing or unsuccessful: " + ", ".join(bad_sources)
            self._record_simple_trace(action, "failed", error=reason)
            return self._make_result(status="abstained", result=None, reason=reason)
        self._record_value_trace(action, status="ok", output=result)
        return self._make_result(status="completed", result=_jsonable(result), reason=action.reason)

    # ------------------------------------------------------------------ references, traces, result

    def _resolve_refs(self, value: Any) -> Any:
        if isinstance(value, dict):
            if set(value) == {"$ref"} and isinstance(value.get("$ref"), str):
                return self._resolve_reference(value["$ref"])
            return {k: self._resolve_refs(v) for k, v in value.items()}
        if isinstance(value, list):
            return [self._resolve_refs(x) for x in value]
        if not isinstance(value, str):
            return value
        exact = _REF_EXACT_RE.match(value.strip())
        if exact:
            return self._resolve_reference(exact.group(1))

        def repl(match: re.Match) -> str:
            resolved = self._resolve_reference(match.group(1))
            if isinstance(resolved, str):
                return resolved
            return json.dumps(resolved, ensure_ascii=False, separators=(",", ":"))

        if "{{" in value:
            return _REF_TEMPLATE_RE.sub(repl, value)
        return value

    def _resolve_reference(self, token: str) -> Any:
        token = token.strip().lstrip("@")
        if not token:
            raise ResolutionError("empty reference")
        parts = token.split(".")
        action_id = parts[0]
        rec = self.values.get(action_id)
        if rec is None:
            raise ResolutionError(f"unknown action reference {action_id!r}")
        if rec.get("status") != "ok":
            raise ResolutionError(f"reference {action_id!r} did not complete successfully")
        path = parts[1:]
        if path and path[0] in ("output", "result", "value"):
            base = rec.get("output")
            path = path[1:]
        elif path:
            output = rec.get("output")
            # Metadata such as final_url/host/status is addressable too; output keys win when both exist.
            if path[0] in rec and not (isinstance(output, dict) and path[0] in output):
                base = rec
            else:
                base = output
        else:
            base = rec.get("output")
            if base is None:
                base = {k: rec.get(k) for k in ("type", "status", "host") if rec.get(k) is not None}
        cur = base
        for part in path:
            if isinstance(cur, dict):
                if part not in cur:
                    raise ResolutionError(f"reference path {token!r} missing key {part!r}")
                cur = cur[part]
            elif isinstance(cur, (list, tuple)):
                try:
                    cur = cur[int(part)]
                except (ValueError, IndexError) as e:
                    raise ResolutionError(f"reference path {token!r} has invalid list index {part!r}") from e
            else:
                raise ResolutionError(f"reference path {token!r} cannot access {part!r} on {type(cur).__name__}")
        return cur

    def _record_value_trace(self, action: TriagerAction, *, status: str, output: Any = None,
                            host: str | None = None, error: str | None = None, latency: float = 0.0,
                            receipt: dict | None = None, llm_calls: float = 0.0, usd: float = 0.0) -> None:
        trace = StepTrace(action_id=action.id, action_type=action.type, status=status, latency_s=latency,
                          host=host or normalize_host(action.host or action.site or action.start_url),
                          action=action.to_dict(), receipt=receipt, output=output, error=error,
                          llm_calls=llm_calls, usd=usd)
        self.traces.append(trace)
        record = {"status": status, "output": output, "type": action.type,
                  "host": trace.host, "error": error}
        if receipt:
            record.update({
                "final_url": receipt.get("final_url"),
                "verified": receipt.get("verified"),
                "receipt_status": receipt.get("status"),
            })
        self.values[action.id] = record

    def _record_simple_trace(self, action: TriagerAction, status: str, *, output: Any = None,
                             error: str | None = None, host: str | None = None, latency: float = 0.0) -> None:
        self._record_value_trace(action, status=status, output=output, host=host, error=error, latency=latency)

    def _make_result(self, *, status: str, result: Any = None, reason: str | None = None,
                     latency_s: float = 0.0, metadata: dict | None = None,
                     errors: list[str] | None = None) -> TriagerResult:
        return TriagerResult(
            status=status,
            result=result,
            reason=reason,
            receipts=list(self.receipts),
            traces=[t.to_dict() for t in self.traces],
            planner_calls=self.planner_calls,
            planner_usd=round(self.planner_usd, 6),
            planner_latency_s=round(self.planner_latency_s, 3),
            leaf_llm_calls=self.leaf_llm_calls,
            leaf_usd=round(self.leaf_usd, 6),
            latency_s=latency_s,
            triager_model=str(self.triager_model),
            leaf_model=str(self.leaf_model),
            provider_responses=list(self.provider_responses),
            errors=list(self.errors) + list(errors or []),
            metadata=metadata or {},
        )

    # ------------------------------------------------------------------ sessions/ids

    def _session_id(self, label: str | None) -> str | None:
        if not label:
            return None
        if label in self._sessions:
            return self._sessions[label][1]
        for _known_label, (_handle, sid) in self._sessions.items():
            if label == sid:
                return sid
        handle = self.session_factory()
        if isinstance(handle, str):
            sid = handle
        else:
            sid = getattr(handle, "session_id", None)
        if not sid:
            raise ResolutionError("session factory did not return a session id")
        self._sessions[label] = (handle, str(sid))
        return str(sid)

    def _close_sessions(self) -> None:
        for _label, (handle, sid) in list(self._sessions.items()):
            try:
                if hasattr(handle, "close"):
                    handle.close()
                else:
                    self.close_session(sid)
            except Exception:
                pass
        self._sessions.clear()

    def _fresh_action_id(self, prefix: str) -> str:
        self._action_serial += 1
        safe = re.sub(r"[^A-Za-z0-9_-]+", "-", prefix).strip("-") or "action"
        candidate = f"{safe}-{self._action_serial}"
        while candidate in self.values:
            self._action_serial += 1
            candidate = f"{safe}-{self._action_serial}"
        return candidate


def triage(goal: str | GoalSpec, *, triager_model: Any = "claude:claude-opus-5-5",
           leaf_model: Any = "openai:gpt-6.1-sol@medium", commit_approved: bool = False,
           complete: Callable | None = None, solve_step: Callable | None = None,
           registry: SiteRegistry | None = None, max_turns: int = 8, max_steps: int = 14,
           max_time_s: float = 600.0, max_parallel: int = 3, metadata: dict | None = None) -> TriagerResult:
    """Programmatic triage API.

    ``complete`` and ``solve_step`` are injectable for offline tests; production defaults are the provider
    registry and Atlas leaf solver.  External commits are blocked unless ``commit_approved=True``.
    """
    spec = goal if isinstance(goal, GoalSpec) else GoalSpec(
        str(goal), commit_approved=commit_approved, max_turns=max_turns, max_steps=max_steps,
        max_time_s=max_time_s, metadata=dict(metadata or {}),
    )
    if isinstance(goal, GoalSpec):
        spec.commit_approved = bool(spec.commit_approved or commit_approved)
    engine = TriagerEngine(triager_model=triager_model, leaf_model=leaf_model, complete=complete,
                           solve_step=solve_step, registry=registry, commit_approved=spec.commit_approved,
                           max_parallel=max_parallel)
    return engine.run(spec)
