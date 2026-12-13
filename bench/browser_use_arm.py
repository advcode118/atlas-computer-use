"""browser-use 1.0 baseline. Local Chrome over CDP, same bench model.

The library's defaults are a cloud browser and the bu-fast gateway model.
This arm passes Browser('chromium') and ChatAnthropic('claude-sonnet-5-5').
The model writes Python in one persistent REPL. The task text is the
description and the start URL. Judge fields stay on the judge.

Playwright MCP is a different arm and stays pinned at 0.0.84.
"""

from __future__ import annotations

import asyncio
import json
import os
import time

from bench.arms import ARM_BROWSER_USE, prompt_for
from bench.budget import ALLOWED_MODEL, assert_allowed_model, estimate_usd
from bench.measurement import grade_fields, measurement_fields
from bench.probe import grade_observation
from bench.script_first import _PAGE_EVIDENCE_JS, text_from_page_read

BROWSER_USE_VERSION = "1.0.12"
LOCAL_BROWSER = "chromium"
BROWSER_USE_MAX_STEPS = 30
# The same page-evidence read script_first uses, as one CDP expression.
# It does not carry the task, the answer, or the judge selector.
PAGE_TEXT_EXPRESSION = f"({_PAGE_EVIDENCE_JS})()"


class BrowserUseClient:
    """Not a Playwright client. The probe runs the browser-use agent itself."""

    def __init__(self, headless: bool = True):
        self.headless = headless

    async def start(self) -> None:
        raise RuntimeError("browser_use does not start a Playwright client")

    async def stop(self) -> None:
        return None

    def tools_for_claude(self) -> list[dict]:
        return []


def task_text(task: dict) -> str:
    """What the model reads. The same task message as every other arm."""
    from bench.tasks import task_message

    description = task.get("description") if isinstance(task.get("description"), str) else ""
    start_url = task.get("start_url") if isinstance(task.get("start_url"), str) else ""
    return task_message(description, start_url)


def load_browser_use(provider: str = "anthropic"):
    """Import browser-use 1.0. Tests pass their own loader and never call this."""
    import browser_use

    if provider == "openai":
        chat = getattr(browser_use, "ChatOpenAI", None)
        if chat is None:
            raise ImportError("browser-use ChatOpenAI is not available")
    else:
        chat = browser_use.ChatAnthropic
    return browser_use.Agent, browser_use.Browser, chat


def _daemon_request_fn():
    from browser_use.browser.browser import _daemon_request

    return _daemon_request


def _daemon_cdp_fn():
    from browser_use.browser.browser import _daemon_cdp

    return _daemon_cdp


def _attach_target(browser, target_id: str) -> dict:
    name = browser.name
    cdp = _daemon_cdp_fn()
    request = _daemon_request_fn()
    session = cdp(name, "Target.attachToTarget", targetId=target_id, flatten=True)["sessionId"]
    request(name, {"meta": "set_session", "session_id": session, "target_id": target_id})
    browser.remember_tab()
    current = request(name, {"meta": "current_tab"}, 5)
    if current.get("targetId") != target_id:
        raise RuntimeError("browser-use did not attach to the handoff target")
    return current


def _explicit_page(browser) -> tuple[str, str, str] | None:
    data = getattr(browser, "__dict__", None)
    if not isinstance(data, dict):
        return None
    if "page_url" not in data and "page_text" not in data:
        return None
    url = data.get("page_url")
    text = text_from_page_read(data.get("page_text"))
    selector = data.get("page_selector_text")
    return (
        url if isinstance(url, str) else "",
        text,
        selector if isinstance(selector, str) else "",
    )


def selector_expression(selector: str) -> str:
    """Judge-only read of one element. The string is not a model prompt."""
    literal = json.dumps(selector)
    return (
        "(function(){ const el = document.querySelector("
        + literal
        + '); return el ? (el.innerText || el.textContent || "").trim() : ""; })()'
    )


def _page_text(name: str, target: str) -> str:
    try:
        cdp = _daemon_cdp_fn()
        attached = cdp(name, "Target.attachToTarget", targetId=target, flatten=True)
        session = attached.get("sessionId") if isinstance(attached, dict) else None
        if not isinstance(session, str) or not session:
            return ""
        value = cdp(
            name,
            "Runtime.evaluate",
            session,
            expression=PAGE_TEXT_EXPRESSION,
            returnByValue=True,
        )
        result = value.get("result") if isinstance(value, dict) else None
        raw = result.get("value") if isinstance(result, dict) else ""
        return text_from_page_read(raw)
    except Exception:
        return ""


def _marked_text(name: str, target: str, selector: str) -> str:
    try:
        cdp = _daemon_cdp_fn()
        attached = cdp(name, "Target.attachToTarget", targetId=target, flatten=True)
        session = attached.get("sessionId") if isinstance(attached, dict) else None
        if not isinstance(session, str) or not session:
            return ""
        value = cdp(
            name,
            "Runtime.evaluate",
            session,
            expression=selector_expression(selector),
            returnByValue=True,
        )
        result = value.get("result") if isinstance(value, dict) else None
        text = result.get("value") if isinstance(result, dict) else ""
        return text if isinstance(text, str) else ""
    except Exception:
        return ""


def _page_from_daemon(name: str, selector: str = "") -> tuple[str, str, str]:
    own = _daemon_request_fn()(name, {"meta": "current_tab"}, 5)
    url = ""
    target = None
    if isinstance(own, dict):
        raw = own.get("url")
        url = raw if isinstance(raw, str) else ""
        target = own.get("targetId")
    text = _page_text(name, target) if isinstance(target, str) and target else ""
    marked = ""
    if selector and isinstance(target, str) and target:
        marked = _marked_text(name, target, selector)
    return url, text, marked


async def read_page(browser, *, selector: str = "") -> tuple[str, str, str]:
    """Landed URL, page text, and an optional judge-only element read.

    A test double can set page_url, page_text, and page_selector_text.
    """
    explicit = _explicit_page(browser)
    if explicit is not None:
        return explicit
    data = getattr(browser, "__dict__", None)
    name = data.get("name") if isinstance(data, dict) else None
    if not isinstance(name, str) or not name:
        return "", "", ""
    try:
        return await asyncio.to_thread(_page_from_daemon, name, selector)
    except Exception:
        return "", "", ""


def _base_row(task_id: str) -> dict:
    return {
        **measurement_fields(),
        **grade_fields(),
        "arm": ARM_BROWSER_USE,
        "task_id": task_id,
        "success": False,
        "success_reason": "",
        "skipped": False,
        "wall_ms": 0.0,
        "steps": 0,
        "input_tokens": 0,
        "output_tokens": 0,
        "usd": 0.0,
        "model_ignores_tools": 0,
        "no_model": False,
        "replay_hit": False,
        "claude": False,
        "model": ALLOWED_MODEL,
        "browser": LOCAL_BROWSER,
        "browser_use": BROWSER_USE_VERSION,
        "browser_use_mode": os.environ.get("CU_BU_MODE", "").strip() or "default",
        "page_url": "",
    }


def _usage(result) -> tuple[int, int, int]:
    usage = getattr(result, "usage", None)
    if not isinstance(usage, dict):
        usage = {}
    steps = getattr(result, "number_of_steps", None)
    count = steps() if callable(steps) else getattr(result, "steps", 0)
    return int(usage.get("input") or 0), int(usage.get("output") or 0), int(count or 0)


def _reported_answer(result) -> str:
    """The agent's final text. It is not a pass by itself."""
    final = getattr(result, "final_result", None)
    if callable(final):
        try:
            value = final()
        except Exception:
            value = None
        if isinstance(value, str):
            return value.strip()
    text = getattr(result, "text", None)
    return text.strip() if isinstance(text, str) else ""


def _task_selector(task: dict) -> str:
    markers = task.get("end_markers") if isinstance(task.get("end_markers"), dict) else {}
    selector = (markers or {}).get("answer_equals_selector")
    return selector if isinstance(selector, str) else ""


def _judge(task: dict, url: str, text: str, *, selector_text: str = "", answer: str = "") -> tuple[bool, str]:
    """The same post-run grade as the other arms. The LLM judge is not called."""
    ok, reason, _shared_ok, _shared_reason = grade_observation(
        task,
        url,
        text,
        selector_text=selector_text,
        answer=answer,
    )
    return ok, reason


async def _stop(browser) -> None:
    if browser is None:
        return
    stop = getattr(browser, "stop", None)
    if not callable(stop):
        return
    try:
        await stop()
    except Exception:
        return


def _chat_model(llm_cls, model: str, api_key: str, effort: str | None):
    """Claude calls stay model plus api_key. OpenAI also passes reasoning effort."""
    if effort is None:
        return llm_cls(model, api_key=api_key)
    import inspect

    from bench.openai_spend import EffortNotAllowed

    params = inspect.signature(llm_cls).parameters
    accepts_any = any(item.kind is inspect.Parameter.VAR_KEYWORD for item in params.values())
    if "reasoning_effort" in params or accepts_any:
        return llm_cls(model, api_key=api_key, reasoning_effort=effort)
    if "effort" in params:
        return llm_cls(model, api_key=api_key, effort=effort)
    raise EffortNotAllowed(
        "browser-use chat model does not accept reasoning effort. Refusing to run."
    )


def _token(usage: dict, key: str) -> int | None:
    """One count, or None when the key is absent. A bad value fails closed."""
    from bench.openai_spend import PriceUnknown

    if key not in usage:
        return None
    try:
        value = int(usage[key] or 0)
    except (TypeError, ValueError) as exc:
        raise PriceUnknown("browser-use token counts are not integers. Refusing to price.") from exc
    if value < 0:
        raise PriceUnknown("browser-use token counts are inconsistent. Refusing to price.")
    return value


def _request_usages(result, usage: dict) -> list[tuple[int, int, int, int]] | None:
    """Per-request (input, output, cache_read, cache_write) from the transcript.

    None unless every response is found and the counts sum to the aggregate
    exactly. Compaction summaries are in the aggregate and not in the
    transcript, so such a run stays on the aggregate.
    """
    found = []
    for message in getattr(result, "messages", None) or []:
        one = getattr(message, "usage", None)
        if one is None or not hasattr(one, "input_tokens"):
            continue
        try:
            found.append(
                (
                    int(one.input_tokens or 0),
                    int(one.output_tokens or 0),
                    int(getattr(one, "cache_read_tokens", 0) or 0),
                    int(getattr(one, "cache_write_tokens", 0) or 0),
                )
            )
        except (TypeError, ValueError):
            return None
    if not found:
        return None
    totals = tuple(sum(column) for column in zip(*found))
    try:
        reported = tuple(int(usage.get(key) or 0) for key in ("input", "output", "cache_read", "cache_write"))
        count = int(usage.get("requests") or len(found))
    except (TypeError, ValueError):
        return None
    if totals != reported or count != len(found):
        return None
    return found


def _priced_usage(
    model: str, usage: dict, requests: list[tuple[int, int, int, int]] | None = None
) -> tuple[int, int, int, int, float]:
    """browser-use usage at the published OpenAI rates. Unknown fields fail closed.

    The 1.0 result is input, output, cache_read, cache_write, and requests.
    cache_read is cached input. cache_write is a 30-minute write: this object
    does not split a 12-hour lifetime. Both are slices of input. script_first,
    stagehand, and playwright_mcp do not see this object. They price the
    Responses usage in bench.openai_client.

    The long-context rate applies to one request. With requests, each is
    priced on its own and summed. Without, the aggregate is priced as one
    request, which can only overstate the cost.
    """
    from bench.openai_spend import PriceUnknown, price_usd

    if not isinstance(usage, dict):
        raise PriceUnknown("browser-use usage is missing. Refusing to price.")
    allowed = {"input", "output", "requests", "cached", "cached_tokens", "cache_read", "cache_write"}
    extra = set(usage) - allowed
    if extra:
        raise PriceUnknown(
            f"browser-use usage has unrecognized fields {sorted(extra)}. Refusing to price."
        )
    try:
        incoming = int(usage.get("input") or 0)
        outgoing = int(usage.get("output") or 0)
    except (TypeError, ValueError) as exc:
        raise PriceUnknown("browser-use token counts are not integers. Refusing to price.") from exc
    reads = []
    for key in ("cache_read", "cached_tokens", "cached"):
        count = _token(usage, key)
        if count is not None:
            reads.append(count)
    if any(count != reads[0] for count in reads):
        raise PriceUnknown("browser-use cache reads disagree. Refusing to price.")
    cached = reads[0] if reads else 0
    written = _token(usage, "cache_write") or 0
    if requests:
        usd = round(sum(price_usd(model, i, o, r, w, 0) for i, o, r, w in requests), 6)
    else:
        usd = price_usd(model, incoming, outgoing, cached, written, 0)
    return incoming, outgoing, cached, written, usd


async def run_browser_use_task(
    task: dict,
    *,
    api_key: str,
    headless: bool = True,
    model: str | None = None,
    loader=None,
    provider: str = "anthropic",
    effort: str | None = None,
    external_browser=None,
    external_target_id: str | None = None,
    task_text_override: str | None = None,
) -> dict:
    """One task. Local Chrome, bench model. No cloud browser and no gateway model."""
    if provider == "openai":
        from bench.openai_spend import assert_effort, assert_openai_model

        chosen = assert_openai_model(model or "gpt-6.1-sol")
        chosen_effort = assert_effort(chosen, effort or "medium")
    elif provider == "anthropic":
        if effort not in (None, ""):
            from bench.openai_spend import EffortNotAllowed

            raise EffortNotAllowed("Claude does not take --effort.")
        chosen = assert_allowed_model(model or ALLOWED_MODEL)
        chosen_effort = None
    else:
        raise ValueError(f"unknown provider {provider!r}")
    row = _base_row(str(task.get("id") or ""))
    if not str(api_key or "").strip():
        row["skipped"] = True
        row["success_reason"] = (
            "OPENAI_API_KEY unset" if provider == "openai" else "ANTHROPIC_API_KEY unset"
        )
        if provider == "openai":
            row["provider"] = "openai"
            row["model"] = chosen
            row["effort"] = chosen_effort
            row["claude"] = False
        return row
    started = None
    launch_start = None
    run_finished = False
    browser = external_browser
    try:
        agent_cls, browser_cls, llm_cls = loader() if loader is not None else load_browser_use() if provider != "openai" else load_browser_use(provider)
        launch_start = time.perf_counter()
        if browser is None:
            browser = browser_cls(LOCAL_BROWSER, headless=headless, keep_alive=True)
        await browser.start()
        if external_target_id is not None:
            initial = await asyncio.to_thread(_attach_target, browser, external_target_id)
            row["browser_use_initial_url"] = initial.get("url", "")
            row["browser_use_initial_target_id"] = initial["targetId"]
            row["browser_use_cdp_url"] = browser.cdp_url
        row["browser_launch_ms"] = (time.perf_counter() - launch_start) * 1000
        started = time.perf_counter()
        llm = _chat_model(llm_cls, chosen, api_key, chosen_effort)
        # CU_BU_MODE=ultrafast runs browser-use's own fast mode as a control. Unset keeps its default.
        mode = os.environ.get("CU_BU_MODE", "").strip()
        extra = {"mode": mode} if mode else {}
        agent = agent_cls(
            task_text(task) if task_text_override is None else task_text_override,
            llm=llm,
            browser=browser,
            web_search=False,
            extend_system_message=prompt_for(ARM_BROWSER_USE),
            **extra,
        )
        result = await agent.run(max_steps=BROWSER_USE_MAX_STEPS)
        if external_browser is not None:
            row["_run_finished_at"] = time.perf_counter()
        row["wall_ms"] = (time.perf_counter() - started) * 1000
        run_finished = True
        grade_start = time.perf_counter()
        try:
            url, text, selector_text = await read_page(browser, selector=_task_selector(task))
        finally:
            row["grade_read_ms"] = (time.perf_counter() - grade_start) * 1000
        answer = _reported_answer(result)
        row.update(grade_fields(url, text, selector_text, answer))
        success, reason = _judge(
            task,
            url,
            text,
            selector_text=selector_text,
            answer=answer,
        )
        incoming, outgoing, steps = _usage(result)
        cached = 0
        usd = estimate_usd(incoming, outgoing)
        written = 0
        if provider == "openai":
            reported = getattr(result, "usage", {}) or {}
            requests = _request_usages(result, reported) if isinstance(reported, dict) else None
            incoming, outgoing, cached, written, usd = _priced_usage(chosen, reported, requests)
        row.update(
            {
                "success": success,
                "success_reason": reason,
                "skipped": False,
                "steps": steps,
                "input_tokens": incoming,
                "output_tokens": outgoing,
                "usd": usd,
                "claude": provider != "openai",
                "page_url": url,
                "claimed_answer": answer,
                "expected_value": selector_text,
                "model": chosen,
            }
        )
        if provider == "openai":
            row["provider"] = "openai"
            row["effort"] = chosen_effort
            row["cached_tokens"] = cached
            row["cache_write_30m_tokens"] = written
            row["cache_write_12h_tokens"] = 0
            row["usd_basis"] = "per_request" if requests else "aggregate"
        return row
    except Exception as exc:
        from bench.openai_spend import PriceUnknown

        if isinstance(exc, PriceUnknown):
            raise
        if isinstance(exc, ImportError) and external_browser is None:
            row["skipped"] = True
            row["success_reason"] = f"browser-use=={BROWSER_USE_VERSION} is not installed"
            return row
        row["success_reason"] = f"browser_use run failed: {type(exc).__name__}"
        if external_browser is not None:
            row["_run_finished_at"] = time.perf_counter()
            row["wall_ms"] = (time.perf_counter() - started) * 1000 if started else 0.0
            run_finished = True
            grade_start = time.perf_counter()
            url, text, selector_text = await read_page(browser, selector=_task_selector(task))
            row["grade_read_ms"] = (time.perf_counter() - grade_start) * 1000
            row.update(grade_fields(url, text, selector_text, ""))
            row["success"], row["grade_error_reason"] = _judge(task, url, text, selector_text=selector_text)
            row["page_url"] = url
        return row
    finally:
        if started is None and launch_start is not None:
            row["browser_launch_ms"] = (time.perf_counter() - launch_start) * 1000
        elif started is not None and not run_finished:
            row["wall_ms"] = (time.perf_counter() - started) * 1000
        if external_browser is None:
            await _stop(browser)
