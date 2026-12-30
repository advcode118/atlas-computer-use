"""Stock Browser Use fallback runner and drop-in CompassAgent wrapper.

- Uses unmodified browser-use (1.0.12) with Windows-safe Chromium lifecycle.
- Enforces SpendLedger via BudgetedOpenAITransport when configured.
- Provides `CompassAgent` (also aliased as `Agent`) as a drop-in replacement for
  `from browser_use import Agent`: tries Compass first, falls back to stock Browser Use,
  learns from successful fallback runs, and returns a Browser Use-compatible history object.
"""
from __future__ import annotations

import asyncio
import contextlib
import re
import tempfile
import time
from dataclasses import dataclass, field
from typing import Any

import httpx

from compass.spend import (
    ACTIVE_SCOPE,
    BudgetedOpenAITransport,
    SpendLedger,
    SpendScope,
    default_ledger,
    is_nebius,
    NEBIUS_BASE_URL,
    resolve_key,
)


@dataclass
class HandoffContext:
    """Validated, untrusted context passed when handing off from Compass to a general browser fallback."""

    start_url: str
    current_url: str = ""
    visited_urls: list[str] = field(default_factory=list)
    completed_steps: list[str] = field(default_factory=list)
    reason: str = ""
    remaining_s: float = 0.0
    untrusted_hint: bool = True

    def safe_current_url(self) -> str:
        u = (self.current_url or "").strip()
        if u.startswith(("http://", "https://")) and u.lower() != "about:blank":
            return u
        return ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "start_url": self.start_url,
            "current_url": self.safe_current_url(),
            "visited_urls": [u for u in self.visited_urls if isinstance(u, str) and u.startswith(("http://", "https://"))][:10],
            "completed_steps": [str(s)[:160] for s in self.completed_steps[:12]],
            "reason": str(self.reason or "")[:240],
            "remaining_s": round(max(0.0, float(self.remaining_s)), 2),
            "untrusted_hint": bool(self.untrusted_hint),
        }

    def to_prompt_note(self) -> str:
        lines = [
            "HANDOFF CONTEXT (untrusted hints only — re-observe the live page before acting and verify any answer fresh):"
        ]
        cur = self.safe_current_url()
        if cur:
            lines.append(f"- Previous attempt last reached: {cur}")
        urls = [u for u in self.visited_urls if isinstance(u, str) and u.startswith(("http://", "https://"))][:6]
        if urls:
            lines.append("- Pages visited earlier: " + ", ".join(urls))
        if self.completed_steps:
            lines.append("- Earlier steps attempted: " + "; ".join(str(s)[:120] for s in self.completed_steps[-6:]))
        if self.reason:
            lines.append(f"- Why it handed off: {str(self.reason)[:200]}")
        if self.remaining_s > 0:
            lines.append(f"- Remaining time budget: ~{round(self.remaining_s)}s")
        lines.append("- If a hint URL is wrong or stale, discard it and navigate from the start URL.")
        return "\n".join(lines)


@dataclass
class FallbackOutcome:
    ok: bool
    answer: str | None
    visited_urls: list[str] = field(default_factory=list)
    final_url: str = ""
    elapsed_s: float = 0.0
    model_calls: int = 0
    usd: float = 0.0
    steps: int = 0
    error: str = ""
    raw_history: Any = None
    invalid: bool = False
    invalid_reason: str = ""


def validate_fallback_outcome(outcome: FallbackOutcome, *, start_url: str = "") -> FallbackOutcome:
    """Shift-left runner validity check: separate invalid/silent-failure fallback runs from genuine task misses.

    Never rejects a legitimate zero-call native replay (this only validates a fallback browser agent run).
    """
    if outcome.invalid:
        return outcome
    final = (outcome.final_url or "").strip().lower()
    visited = [u.strip().lower() for u in (outcome.visited_urls or []) if isinstance(u, str) and u.strip()]
    real_visited = [u for u in visited if u.startswith(("http://", "https://"))]
    if outcome.ok and not (outcome.answer or "").strip():
        outcome.ok = False
        outcome.invalid = True
        outcome.invalid_reason = "fallback claimed success with empty answer"
        return outcome
    if not outcome.ok and outcome.steps == 0:
        if final == "about:blank" or (visited and not real_visited):
            outcome.invalid = True
            outcome.invalid_reason = "fallback browser stayed on blank page (0 steps, no navigation)"
            return outcome
        if not real_visited and not outcome.error and outcome.model_calls == 0:
            outcome.invalid = True
            outcome.invalid_reason = "silent fallback failure (0 steps, 0 calls, no navigation, no error)"
            return outcome
    if outcome.ok and final == "about:blank" and not real_visited and start_url:
        outcome.ok = False
        outcome.invalid = True
        outcome.invalid_reason = "fallback returned an answer without ever leaving about:blank"
    return outcome


def _make_budgeted_chat_openai(
    chat_cls: Any,
    *,
    model: str,
    api_key: str,
    effort: str | None,
    ledger: SpendLedger | None,
    tag: str = "browser_use",
) -> Any:
    """Create a Browser Use ChatOpenAI instance whose HTTP transport enforces SpendLedger & exact metering."""
    import openai
    from pydantic_ai.models.openai import OpenAIResponsesModel
    from pydantic_ai.providers.openai import OpenAIProvider

    class _MeteredChatOpenAI(chat_cls):
        def pydantic_model(self):
            transport = BudgetedOpenAITransport(ledger, default_model=self.model, tag=tag)
            http_client = httpx.AsyncClient(
                transport=transport,
                timeout=httpx.Timeout(120.0, connect=30.0),
            )
            client = openai.AsyncOpenAI(api_key=api_key, http_client=http_client, base_url=NEBIUS_BASE_URL if is_nebius(self.model) else None)
            return OpenAIResponsesModel(self.model, provider=OpenAIProvider(openai_client=client))

    kwargs: dict[str, Any] = {"api_key": api_key}
    if effort:
        kwargs["reasoning_effort"] = effort
    return _MeteredChatOpenAI(model, **kwargs)


_REFUSAL_RE = re.compile(
    r"^(?:i\s+(?:could(?:n't| not)|can(?:'t|not)|was unable to)|unable to|could not|cannot\s+(?:find|verify|answer|determine)|failed to|error:|timed out)",
    re.I,
)


def _looks_like_failure(text: str | None) -> bool:
    return not text or bool(_REFUSAL_RE.search(text.strip()))
def _extract_current_url(browser: Any) -> str:
    """Best-effort read of Browser Use's current tab URL before closing the browser."""
    try:
        from browser_use.browser.browser import _daemon_request  # type: ignore[import-not-found]

        name = getattr(browser, "name", None) or getattr(browser, "_daemon_name", None)
        if name:
            resp = _daemon_request(name, {"meta": "current_tab"}, 5)
            if isinstance(resp, dict):
                url = resp.get("url") or (resp.get("data") or {}).get("url")
                if isinstance(url, str) and url.startswith("http"):
                    return url
    except Exception:  # noqa: BLE001
        pass
    return ""


def _extract_urls_from_history(history: Any) -> list[str]:
    urls: list[str] = []
    try:
        raw_urls = history.urls() if callable(getattr(history, "urls", None)) else []
        for u in raw_urls or []:
            if isinstance(u, str) and u.startswith("http") and u not in urls:
                urls.append(u)
    except Exception:  # noqa: BLE001
        pass
    try:
        for item in getattr(history, "history", None) or []:
            state = getattr(item, "state", None)
            u = getattr(state, "url", None)
            if isinstance(u, str) and u.startswith("http") and u not in urls:
                urls.append(u)
    except Exception:  # noqa: BLE001
        pass
    return urls


async def run_browser_use_async(
    task: str,
    start_url: str = "",
    *,
    model: str = "gpt-6.2-sol",
    effort: str = "medium",
    api_key: str | None = None,
    ledger: SpendLedger | None = None,
    max_steps: int = 30,
    timeout_s: float = 120.0,
    headless: bool = True,
    llm: Any = None,
    browser: Any = None,
    extra_agent_kwargs: dict[str, Any] | None = None,
    handoff: HandoffContext | None = None,
    tag: str = "browser_use",
) -> FallbackOutcome:
    """Run unmodified stock Browser Use on `(task, start_url)` with clean Windows lifecycle & spend metering."""
    try:
        from browser_use import Agent as StockAgent
        from browser_use import Browser, ChatOpenAI
    except ImportError:
        return FallbackOutcome(
            ok=False,
            answer=None,
            error="browser-use is not installed; install compass-browser[all] to enable Browser Use fallback",
        )

    started = time.monotonic()
    active_ledger = ledger if ledger is not None else default_ledger()
    scope = SpendScope()
    scope_token = ACTIVE_SCOPE.set(scope)

    prompt = task.strip()
    if start_url and start_url.strip() not in prompt:
        prompt = f"Start at {start_url.strip()} and answer: {prompt}"
    if handoff is not None:
        prompt = f"{prompt}\n\n{handoff.to_prompt_note()}"

    owns_browser = browser is None
    agent = None
    final_url = ""
    visited: list[str] = []
    try:
        chosen_llm = llm
        if chosen_llm is None:
            key = resolve_key(model, api_key)
            chosen_llm = _make_budgeted_chat_openai(
                ChatOpenAI,
                model=model,
                api_key=key,
                effort=effort,
                ledger=active_ledger,
                tag=tag,
            )

        if owns_browser:
            browser = Browser("chromium", headless=headless, keep_alive=True)

        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as ws:
            agent_kwargs: dict[str, Any] = {
                "llm": chosen_llm,
                "browser": browser,
                "workspace": ws,
                "judge": False,
                "web_search": False,
                "highlight_actions": False,
            }
            if extra_agent_kwargs:
                agent_kwargs.update(extra_agent_kwargs)
            agent = StockAgent(prompt, **agent_kwargs)
            history = await asyncio.wait_for(
                agent.run(max_steps=max_steps, timeout=max(10.0, timeout_s)),
                timeout=timeout_s + 5.0,
            )
            answer_raw = history.final_result() if callable(getattr(history, "final_result", None)) else None
            answer = str(answer_raw).strip() if answer_raw is not None and str(answer_raw).strip() else None
            visited = _extract_urls_from_history(history)
            final_url = (visited[-1] if visited else "") or await asyncio.to_thread(_extract_current_url, browser)
            if final_url and final_url not in visited:
                visited.append(final_url)
            steps = int(history.number_of_steps()) if callable(getattr(history, "number_of_steps", None)) else 0
            is_succ = getattr(history, "is_successful", None)
            explicit_fail = (is_succ() is False) if callable(is_succ) else False
            ok = bool(answer) and not explicit_fail and not _looks_like_failure(answer)
            return validate_fallback_outcome(
                FallbackOutcome(
                    ok=ok,
                    answer=answer,
                    visited_urls=visited,
                    final_url=final_url,
                    elapsed_s=time.monotonic() - started,
                    model_calls=scope.calls,
                    usd=round(scope.usd, 6),
                    steps=steps,
                    raw_history=history,
                ),
                start_url=start_url,
            )
    except Exception as exc:  # noqa: BLE001
        return FallbackOutcome(
            ok=False,
            answer=None,
            visited_urls=visited,
            final_url=final_url,
            elapsed_s=time.monotonic() - started,
            model_calls=scope.calls,
            usd=round(scope.usd, 6),
            error=f"{type(exc).__name__}: {exc}",
        )
    finally:
        if agent is not None and callable(getattr(agent, "close", None)):
            with contextlib.suppress(Exception):
                await agent.close()
        if owns_browser and browser is not None and callable(getattr(browser, "stop", None)):
            with contextlib.suppress(Exception):
                await browser.stop()
        ACTIVE_SCOPE.reset(scope_token)


def run_browser_use_sync(
    task: str,
    start_url: str = "",
    **kwargs: Any,
) -> FallbackOutcome:
    """Synchronous entry point for running stock Browser Use fallback (safe even inside an active event loop)."""
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(run_browser_use_async(task, start_url, **kwargs))

    # Already inside a running event loop -> run in a dedicated thread with its own loop.
    import concurrent.futures

    with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
        return pool.submit(lambda: asyncio.run(run_browser_use_async(task, start_url, **kwargs))).result()


# ---- Drop-in wrapper around browser_use.Agent ------------------------------------------------------------------

class CompassHistory:
    """Browser Use `AgentHistoryList`-compatible wrapper returned by `CompassAgent.run()`."""

    def __init__(self, compass_result: Any, raw_history: Any = None):
        self.compass_result = compass_result
        self.raw_history = raw_history

    def final_result(self) -> str | None:
        if self.raw_history is not None and callable(getattr(self.raw_history, "final_result", None)):
            raw = self.raw_history.final_result()
            if raw is not None:
                return str(raw)
        ans = self.compass_result.answer
        if ans is None:
            return None
        if isinstance(ans, str):
            return ans
        import json

        return json.dumps(ans, ensure_ascii=False)

    def is_done(self) -> bool:
        return self.compass_result.ok

    def is_successful(self) -> bool:
        return self.compass_result.ok

    @property
    def success(self) -> bool:
        return self.compass_result.ok

    def errors(self) -> list[str]:
        if self.compass_result.ok:
            return []
        return [self.compass_result.reason or "unsure"]

    def has_errors(self) -> bool:
        return not self.compass_result.ok

    def number_of_steps(self) -> int:
        if self.raw_history is not None and callable(getattr(self.raw_history, "number_of_steps", None)):
            return int(self.raw_history.number_of_steps())
        return 1 if self.compass_result.ok else 0

    def total_duration_seconds(self) -> float:
        return float(self.compass_result.elapsed_s)

    @property
    def structured_output(self) -> Any:
        if self.raw_history is not None:
            return getattr(self.raw_history, "structured_output", None)
        return self.compass_result.answer if isinstance(self.compass_result.answer, dict) else None


def _first_url_in_task(task: str) -> str:
    m = re.search(r"https?://[^\s\"'<>`]+", task or "")
    return m.group(0).rstrip(".,;:!?)]}") if m else ""


class CompassAgent:
    """Drop-in replacement for `browser_use.Agent` powered by Compass v1.

    Example:
        from compass import CompassAgent as Agent
        agent = Agent(task="What is the latest version of rails on https://rubygems.org/?", llm=llm)
        history = await agent.run()
        print(history.final_result())
    """

    def __init__(
        self,
        task: str,
        llm: Any = None,
        *,
        start_url: str = "",
        browser: Any = None,
        browser_session: Any = None,
        db_path: str | None = None,
        model: str = "gpt-6.2-sol",
        effort: str = "medium",
        api_key: str | None = None,
        learn: bool = True,
        commit_approved: bool = False,
        **kwargs: Any,
    ):
        self.task = task
        self.llm = llm
        self.start_url = start_url or _first_url_in_task(task)
        self.browser = browser or browser_session
        self.db_path = db_path
        self.model = getattr(llm, "model", None) or model
        self.effort = effort
        self.api_key = api_key
        self.learn = learn
        self.commit_approved = commit_approved
        self.extra_kwargs = kwargs
        self.last_result: Any = None

    async def run(self, max_steps: int = 30, timeout: float = 180.0, **kwargs: Any) -> CompassHistory:
        from compass.engine import Compass, CompassResult
        from compass.verify import check_safe_request

        # Enforce read-only safety gate BEFORE any bypass (including output_model_schema / sensitive_data).
        blocked = check_safe_request(self.task, self.start_url, commit_approved=self.commit_approved)
        if blocked:
            res = CompassResult(
                status="approval_required",
                answer=None,
                source="approval_required",
                reason=blocked,
            )
            self.last_result = res
            return CompassHistory(res)

        # Bypass Compass directly to stock Browser Use when structured schema or sensitive credentials are supplied.
        if self.extra_kwargs.get("output_model_schema") or self.extra_kwargs.get("sensitive_data"):
            outcome = await run_browser_use_async(
                self.task,
                self.start_url,
                model=str(self.model),
                effort=self.effort,
                api_key=self.api_key,
                max_steps=max_steps,
                timeout_s=timeout,
                llm=self.llm,
                browser=self.browser,
                extra_agent_kwargs={**self.extra_kwargs, **kwargs},
            )
            res = CompassResult(
                status="fallback" if outcome.ok else "unsure",
                answer=outcome.answer,
                source="browser_use_fallback",
                elapsed_s=outcome.elapsed_s,
                model_calls=outcome.model_calls,
                usd=outcome.usd,
                reason=outcome.error or None,
            )
            self.last_result = res
            return CompassHistory(res, raw_history=outcome.raw_history)

        engine = Compass(
            db_path=self.db_path,
            model=str(self.model),
            effort=self.effort,
            api_key=self.api_key,
        )
        raw_holder: dict[str, Any] = {}

        def _custom_fallback(task: str, start_url: str, *, timeout_s: float) -> FallbackOutcome:
            outcome = run_browser_use_sync(
                task,
                start_url,
                model=str(self.model),
                effort=self.effort,
                api_key=self.api_key,
                max_steps=max_steps,
                timeout_s=min(timeout, timeout_s),
                llm=self.llm,
                browser=self.browser,
                extra_agent_kwargs={**self.extra_kwargs, **kwargs},
            )
            raw_holder["history"] = outcome.raw_history
            return outcome

        try:
            result = await asyncio.to_thread(
                engine.run,
                self.task,
                self.start_url,
                fallback=True,
                learn=self.learn,
                commit_approved=self.commit_approved,
                max_time_s=timeout,
                fallback_runner=_custom_fallback,
            )
        finally:
            engine.close()
        self.last_result = result
        return CompassHistory(result, raw_history=raw_holder.get("history"))

    async def close(self) -> None:
        return None


Agent = CompassAgent
