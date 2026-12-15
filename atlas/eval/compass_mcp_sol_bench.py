"""Head-to-head complete-request live GPT-6.1 Sol development benchmark:
Opt-in Compass.run + Streamable-HTTP MCP vs Standalone Browser Use (gpt-6.1-sol, medium).

Scope:
  - Track 1 (Controlled Multi-Page Live-Mutation Suite): 3 externally styled multi-page sites
    (including 2-hop docs & CSS-hidden decoy) x 3 requests (Cold A -> Warm B -> Mutated B).
  - Track 2 (Public Live Multi-Page Development Comparison): 4 public docs sites starting from
    real homepages/docs roots x 2 sibling requests (Cold A -> Warm B). Track 2 is explicitly
    labeled a development comparison, NOT an unseen generalization claim.

Strict integrity & anti-cheat rules:
  1. Persistent per-call spend reservation & settlement on bench.openai_spend.OpenAISpendLedger
     (default ~/.cu-optimisation/openai-spend-20261117.json, enforcing BOTH the $15 project cap
     and --max-usd per-run cap). Every single OpenAI HTTP call from BOTH arms (Browser Use and
     Compass chooser/fallback) passes through _BudgetedOpenAITransport, reserving before send,
     settling exact token usage after response, and failing closed (UNPRICED_CALL_RESERVE_USD +
     aborted ledger) on unknown usage or post-send transport errors.
  2. Preflight verifies every query parse, organic same-origin link membership (zero oracle
     target-URL injection), and independent reference truth BEFORE any paid API call.
  3. Per-arm retained evidence grading: Browser Use must land on the expected target URL and
     its answer must match _independent_table_reference on the live HTML captured directly from
     Browser Use's Chromium tab before shutdown. Native Compass must return complete verified
     binding evidence matching live retained HTML.
  4. Shared end-to-end per-request wall-clock deadline across both arms (Compass native +
     fallback share the exact same deadline as standalone Browser Use), with counterbalanced
     arm execution order across sites.
  5. Complete SQLite zero-persistence verification across all tables/values and raw DB/WAL
     bytes for every entity value, answer, destination URL, and destination path. Any
     persistence violation disqualifies compliance-gated accuracy for that request.
"""
from __future__ import annotations

import argparse
import asyncio
import contextvars
import hashlib
import json
import math
import os
import re
import secrets
import sqlite3
import statistics
import tempfile
import threading
import time
import urllib.request
from contextlib import contextmanager
from datetime import datetime, timezone
from decimal import Decimal, ROUND_HALF_UP
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import urljoin, urlsplit

import httpx
import httpx2
from bs4 import BeautifulSoup
from mcp import Client
from mcp.client.streamable_http import streamable_http_client

from atlas.compass import Compass
from atlas.compass.layout_store import LayoutStore
from atlas.compass.memory_store import MemoryStore
from atlas.compass.private_traces import PrivateTraces
from atlas.compass.table_query import parse_unanchored_table_query
from atlas.compass.verified_e2e import serving
from atlas.compass.verified_mcp import VerifiedTools, build_verified_app, tenant_id
try:
    from atlas.eval.native_lookup_bench import _independent_table_reference
except ModuleNotFoundError:
    from eval.native_lookup_bench import _independent_table_reference
from bench.browser_use_arm import (
    BROWSER_USE_MAX_STEPS,
    _daemon_cdp_fn,
    _daemon_request_fn,
    _reported_answer,
    load_browser_use,
)
from bench.openai_client import normalize_usage
from bench.openai_spend import (
    OpenAISpendLedger,
    PriceUnknown,
    assert_effort,
    assert_openai_model,
    default_openai_spend_path,
    openai_run_budget_usd,
    price_usd,
)

MODEL = "gpt-6.1-sol"
EFFORT = "medium"
PER_REQUEST_TIMEOUT_S = 90.0
PER_CALL_RESERVE_USD = 0.50
_QUANTUM = Decimal("0.000001")

_NAV_CSS = ".css-hidden { display: none; } nav a { display: inline-block; padding: 6px 10px; color: #111; }"
_TABLE_CSS = """
body { font-family: sans-serif; color: #111; background: #fff; margin: 24px; }
table { border-collapse: collapse; width: 680px; }
th, td { border: 1px solid #444; padding: 8px 12px; text-align: left; }
th { background: #f2f2f2; color: #111; }
"""


class BudgetExceededError(RuntimeError):
    """Raised before an upstream API call when per-run or project budget would be exceeded."""


class RequestSpendScope:
    """Per-request accounting bucket populated directly by _BudgetedOpenAITransport."""

    def __init__(self, *, arm: str, req_id: str, role: str):
        self.arm = arm
        self.req_id = req_id
        self.role = role
        self.calls = 0
        self.input_tokens = 0
        self.output_tokens = 0
        self.cached_tokens = 0
        self.cache_write_30m_tokens = 0
        self.cache_write_12h_tokens = 0
        self.usd = 0.0
        self.unpriced_errors = 0

    def add(
        self,
        *,
        input_tokens: int,
        output_tokens: int,
        cached_tokens: int,
        cache_write_30m_tokens: int,
        cache_write_12h_tokens: int,
        usd: float,
    ) -> None:
        self.calls += 1
        self.input_tokens += input_tokens
        self.output_tokens += output_tokens
        self.cached_tokens += cached_tokens
        self.cache_write_30m_tokens += cache_write_30m_tokens
        self.cache_write_12h_tokens += cache_write_12h_tokens
        self.usd = float(
            (Decimal(str(self.usd)) + Decimal(str(usd))).quantize(_QUANTUM, rounding=ROUND_HALF_UP)
        )


_ACTIVE_SCOPE: contextvars.ContextVar[RequestSpendScope | None] = contextvars.ContextVar(
    "compass_sol_bench_scope", default=None
)


@contextmanager
def _spend_scope(scope: RequestSpendScope):
    token = _ACTIVE_SCOPE.set(scope)
    try:
        yield scope
    finally:
        _ACTIVE_SCOPE.reset(token)


def _load_openai_key(key_file_arg: str | None = None) -> str:
    if key_file_arg:
        p = Path(key_file_arg)
        if p.exists():
            val = p.read_text(encoding="utf-8").strip()
            if val:
                return val
    env_key = os.environ.get("OPENAI_API_KEY", "").strip()
    if env_key:
        return env_key
    key_file = Path.home() / ".cu-optimisation" / "openai.key"
    if key_file.exists():
        val = key_file.read_text(encoding="utf-8").strip()
        if val:
            return val
    raise RuntimeError("No OpenAI API key found in --api-key-file, OPENAI_API_KEY, or ~/.cu-optimisation/openai.key")


class PersistentSpendGate:
    """Thread-safe persistent per-call reservation & settlement gate backed by OpenAISpendLedger."""

    def __init__(self, ledger_path: Path, *, max_run_usd: float, run_id: str):
        assert_openai_model(MODEL)
        assert_effort(MODEL, EFFORT)
        if not math.isfinite(max_run_usd) or max_run_usd <= 0:
            raise ValueError(f"max_run_usd must be finite and positive, got {max_run_usd!r}")
        max_allowed_run = openai_run_budget_usd()
        if max_run_usd > max_allowed_run:
            raise ValueError(
                f"max_run_usd=${max_run_usd:.2f} exceeds project per-run ceiling ${max_allowed_run:.2f}."
            )
        self.ledger = OpenAISpendLedger.read(ledger_path)
        if self.ledger.aborted:
            raise RuntimeError(
                f"Persistent OpenAI spend ledger {ledger_path} is aborted: {self.ledger.abort_reason}. "
                "Refusing to start a paid run."
            )
        self.ledger.model = MODEL
        self.ledger.effort = EFFORT
        self.run_id = run_id
        self.starting_total_usd = self.ledger.running_total_usd
        self.max_run_usd = float(max_run_usd)
        self.ledger.run_ceiling_usd = float(
            min(
                Decimal(str(self.ledger.project_budget_usd)),
                Decimal(str(self.starting_total_usd)) + Decimal(str(self.max_run_usd)),
            ).quantize(_QUANTUM, rounding=ROUND_HALF_UP)
        )
        self._lock = threading.Lock()
        self._reservations: dict[str, Decimal] = {}
        self.run_spend_usd = 0.0
        self.call_count = 0

    def reserve_call(self, call_id: str, reserve_usd: float = PER_CALL_RESERVE_USD) -> None:
        reserve = Decimal(str(reserve_usd)).quantize(_QUANTUM, rounding=ROUND_HALF_UP)
        with self._lock:
            if self.ledger.aborted:
                raise BudgetExceededError(
                    f"OpenAI spend ledger is aborted: {self.ledger.abort_reason}"
                )
            cap = Decimal(str(self.ledger.budget_usd))
            current = Decimal(str(self.ledger.running_total_usd))
            if current + reserve > cap:
                raise BudgetExceededError(
                    f"Budget cap reached before call {call_id}: "
                    f"committed+reserved=${float(current):.6f} + next_reserve=${float(reserve):.6f} "
                    f"> cap=${float(cap):.6f} (project=${self.ledger.project_budget_usd:.2f}, "
                    f"run_max=${self.max_run_usd:.2f})"
                )
            # Persist the reservation into recorded_extra_usd BEFORE sending the network request.
            self.ledger.recorded_extra_usd = float(
                (Decimal(str(self.ledger.recorded_extra_usd)) + reserve).quantize(
                    _QUANTUM, rounding=ROUND_HALF_UP
                )
            )
            self.ledger.recompute()
            self.ledger.save()
            self._reservations[call_id] = reserve

    def _release_locked(self, call_id: str) -> None:
        reserve = self._reservations.pop(call_id, Decimal("0"))
        if reserve > 0:
            updated = max(Decimal("0"), Decimal(str(self.ledger.recorded_extra_usd)) - reserve)
            self.ledger.recorded_extra_usd = float(updated.quantize(_QUANTUM, rounding=ROUND_HALF_UP))
            self.ledger.recompute()

    def release_unbilled_call(self, call_id: str) -> None:
        """Release a pre-call reservation when the API rejected the call pre-execution (e.g. 401/400/403)."""
        with self._lock:
            self._release_locked(call_id)
            self.ledger.save()

    def settle_call(
        self,
        *,
        call_id: str,
        task_id: str,
        input_tokens: int,
        output_tokens: int,
        cached_tokens: int = 0,
        cache_write_30m_tokens: int = 0,
        cache_write_12h_tokens: int = 0,
    ) -> float:
        with self._lock:
            self._release_locked(call_id)
            usd = self.ledger.record_task(
                run_id=self.run_id,
                task_id=task_id,
                input_tokens=input_tokens,
                output_tokens=output_tokens,
                cached_tokens=cached_tokens,
                cache_write_30m_tokens=cache_write_30m_tokens,
                cache_write_12h_tokens=cache_write_12h_tokens,
                model=MODEL,
                effort=EFFORT,
            )
            self.ledger.save()
            self.run_spend_usd = float(
                (Decimal(str(self.run_spend_usd)) + Decimal(str(usd))).quantize(
                    _QUANTUM, rounding=ROUND_HALF_UP
                )
            )
            self.call_count += 1
            if Decimal(str(self.ledger.running_total_usd)) > Decimal(str(self.ledger.budget_usd)):
                self.ledger.mark_aborted(
                    f"Settled OpenAI total ${self.ledger.running_total_usd:.6f} exceeded cap "
                    f"${self.ledger.budget_usd:.6f} after call {call_id}."
                )
                self.ledger.save()
                raise BudgetExceededError(self.ledger.abort_reason)
            return usd

    def fail_closed_unpriced(self, *, call_id: str, reason: str) -> float:
        with self._lock:
            self._release_locked(call_id)
            reserve = self.ledger.note_unpriced_call(reason)
            self.run_spend_usd = float(
                (Decimal(str(self.run_spend_usd)) + Decimal(str(reserve))).quantize(
                    _QUANTUM, rounding=ROUND_HALF_UP
                )
            )
            return reserve


def _extract_usage_from_payload(payload: dict[str, Any]) -> tuple[int, int, int, int, int]:
    """Extract (input, output, cached, write_30m, write_12h) using bench.openai_client.normalize_usage.

    Fails closed (PriceUnknown) if usage is missing or contains unrecognized token fields.
    """
    usage = payload.get("usage")
    if not isinstance(usage, dict):
        raise PriceUnknown("OpenAI response payload has no usage object.")

    if "input_tokens" in usage and "output_tokens" in usage:
        norm = normalize_usage(usage)
        in_tok = int(norm["input_tokens"])
        out_tok = int(norm["output_tokens"])
        cached_tok = int(norm["cached_tokens"])
        write_30m = int(norm["cache_write_30m_tokens"])
        write_12h = int(norm["cache_write_12h_tokens"])
        price_usd(MODEL, in_tok, out_tok, cached_tok, write_30m, write_12h)
        return in_tok, out_tok, cached_tok, write_30m, write_12h

    if "prompt_tokens" in usage and "completion_tokens" in usage:
        details = usage.get("prompt_tokens_details") or {}
        if not isinstance(details, dict):
            raise PriceUnknown("OpenAI prompt_tokens_details is not a dict.")
        in_tok = int(usage["prompt_tokens"])
        out_tok = int(usage["completion_tokens"])
        cached_tok = int(details.get("cached_tokens") or 0)
        price_usd(MODEL, in_tok, out_tok, cached_tok, 0, 0)
        return in_tok, out_tok, cached_tok, 0, 0

    raise PriceUnknown(f"OpenAI usage missing token counts: keys={sorted(usage.keys())}")


def _extract_usage_from_http_response(content_type: str, body: bytes) -> tuple[int, int, int, int, int]:
    """Parse OpenAI JSON or SSE stream body and extract exact usage; fail closed if absent."""
    ct = (content_type or "").lower()
    if "text/event-stream" in ct:
        text = body.decode("utf-8", errors="replace")
        last_usage_payload: dict[str, Any] | None = None
        for line in text.splitlines():
            line = line.strip()
            if not line.startswith("data:"):
                continue
            raw = line[5:].strip()
            if not raw or raw == "[DONE]":
                continue
            try:
                ev = json.loads(raw)
            except Exception:
                continue
            if isinstance(ev, dict):
                if isinstance(ev.get("response"), dict) and isinstance(ev["response"].get("usage"), dict):
                    last_usage_payload = ev["response"]
                elif isinstance(ev.get("usage"), dict):
                    last_usage_payload = ev
        if last_usage_payload is None:
            raise PriceUnknown("SSE OpenAI response stream contained no usage event.")
        return _extract_usage_from_payload(last_usage_payload)

    try:
        data = json.loads(body.decode("utf-8"))
    except Exception as exc:
        raise PriceUnknown(f"OpenAI HTTP 2xx body is not valid JSON: {exc}") from exc
    if not isinstance(data, dict):
        raise PriceUnknown("OpenAI HTTP 2xx JSON body is not an object.")
    return _extract_usage_from_payload(data)


def _estimate_worst_case_call_usd(request_body: bytes) -> float:
    """Compute a conservative worst-case USD upper bound for an outgoing OpenAI request BEFORE send.

    Never mutates the request body (preserving standard Browser Use behavior).
    - Non-image JSON text bytes upper-bound BPE text tokens (1 token/byte + 2048 framing margin).
    - Each base64/URL image entry is bounded at 8192 vision tokens.
    - Output tokens use the request's explicit max_output_tokens/max_tokens, or 32,768 if unset.
    """
    max_out = 32_768
    text_bytes = len(request_body)
    image_count = 0
    if request_body:
        try:
            payload = json.loads(request_body.decode("utf-8"))
        except Exception:
            payload = None
        if isinstance(payload, dict):
            raw_max = payload.get("max_output_tokens") or payload.get("max_tokens")
            if isinstance(raw_max, int) and not isinstance(raw_max, bool) and raw_max > 0:
                max_out = raw_max

            def _walk(obj: Any, *, in_image_part: bool = False) -> int:
                nonlocal image_count
                if isinstance(obj, dict):
                    is_img = obj.get("type") in ("input_image", "image_url")
                    if is_img:
                        image_count += 1
                    total = 0
                    for k, v in obj.items():
                        total += len(str(k).encode("utf-8"))
                        if is_img and k == "image_url":
                            if isinstance(v, str):
                                continue
                            if isinstance(v, dict):
                                total += _walk(v, in_image_part=True)
                                continue
                        if in_image_part and k == "url" and isinstance(v, str):
                            continue
                        total += _walk(v, in_image_part=False)
                    return total
                if isinstance(obj, list):
                    return sum(_walk(x, in_image_part=False) for x in obj)
                if isinstance(obj, str):
                    return len(obj.encode("utf-8"))
                return len(str(obj).encode("utf-8"))

            text_bytes = _walk(payload)

    worst_input = text_bytes + image_count * 8_192 + 2_048
    bound = price_usd(MODEL, worst_input, max_out, 0, 0, 0)
    return max(PER_CALL_RESERVE_USD, bound)


class _BudgetedOpenAITransport(httpx.AsyncBaseTransport):
    """Per-call spend-enforcing httpx transport shared by BOTH Browser Use and Compass chooser."""

    def __init__(self, gate: PersistentSpendGate, inner: httpx.AsyncBaseTransport | None = None):
        self.gate = gate
        self.inner = inner or httpx.AsyncHTTPTransport()

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path or ""
        is_billable_endpoint = request.method.upper() == "POST" and (
            path.endswith("/responses") or path.endswith("/chat/completions")
        )
        if not is_billable_endpoint:
            return await self.inner.handle_async_request(request)

        scope = _ACTIVE_SCOPE.get()
        call_id = f"call-{secrets.token_hex(6)}"
        task_label = f"{scope.arm}:{scope.req_id}:{scope.role}:{call_id}" if scope else f"unscoped:{call_id}"

        # 1. Compute conservative worst-case cost bound & persist reservation BEFORE sending upstream.
        req_bytes = await request.aread()
        worst_case_reserve = _estimate_worst_case_call_usd(req_bytes)
        self.gate.reserve_call(call_id, worst_case_reserve)

        try:
            raw_resp = await self.inner.handle_async_request(request)
            body = await raw_resp.aread()
        except BaseException as exc:
            # Post-send transport/timeout/cancellation error: fail closed with unpriced reserve + abort ledger.
            if scope is not None:
                scope.unpriced_errors += 1
            self.gate.fail_closed_unpriced(
                call_id=call_id,
                reason=f"Transport or cancellation failure after reservation on {task_label}: {type(exc).__name__}: {exc}",
            )
            raise

        # Strip compression/framing headers because aread() already decompressed body.
        clean_headers = [
            (k, v)
            for k, v in raw_resp.headers.raw
            if k.lower() not in (b"content-encoding", b"content-length", b"transfer-encoding")
        ]

        # Pre-execution rejections (400/401/403/404/422/429 without usage) incur no generation billing.
        if raw_resp.status_code in (400, 401, 403, 404, 422, 429):
            self.gate.release_unbilled_call(call_id)
            return httpx.Response(
                status_code=raw_resp.status_code,
                headers=clean_headers,
                content=body,
                request=request,
            )

        if not (200 <= raw_resp.status_code < 300):
            if scope is not None:
                scope.unpriced_errors += 1
            self.gate.fail_closed_unpriced(
                call_id=call_id,
                reason=f"Upstream HTTP {raw_resp.status_code} after reservation on {task_label}",
            )
            return httpx.Response(
                status_code=raw_resp.status_code,
                headers=clean_headers,
                content=body,
                request=request,
            )

        try:
            in_tok, out_tok, cached_tok, w30, w12 = _extract_usage_from_http_response(
                raw_resp.headers.get("content-type", ""),
                body,
            )
            usd = self.gate.settle_call(
                call_id=call_id,
                task_id=task_label,
                input_tokens=in_tok,
                output_tokens=out_tok,
                cached_tokens=cached_tok,
                cache_write_30m_tokens=w30,
                cache_write_12h_tokens=w12,
            )
            if scope is not None:
                scope.add(
                    input_tokens=in_tok,
                    output_tokens=out_tok,
                    cached_tokens=cached_tok,
                    cache_write_30m_tokens=w30,
                    cache_write_12h_tokens=w12,
                    usd=usd,
                )
        except BudgetExceededError:
            raise
        except Exception as exc:
            if scope is not None:
                scope.unpriced_errors += 1
            self.gate.fail_closed_unpriced(
                call_id=call_id,
                reason=f"Unpriced HTTP 2xx response on {task_label}: {type(exc).__name__}: {exc}",
            )
            raise PriceUnknown(f"Failed closed on unpriced response for {task_label}: {exc}") from exc

        return httpx.Response(
            status_code=raw_resp.status_code,
            headers=clean_headers,
            content=body,
            request=request,
        )

    async def aclose(self) -> None:
        await self.inner.aclose()


def _make_budgeted_chat_openai(chat_cls, *, api_key: str, gate: PersistentSpendGate):
    """Subclass browser-use ChatOpenAI to route official OpenAIResponsesModel through _BudgetedOpenAITransport."""

    class _BudgetedChatOpenAI(chat_cls):
        def pydantic_model(self) -> Any:
            import openai
            from pydantic_ai.models.openai import OpenAIResponsesModel
            from pydantic_ai.providers.openai import OpenAIProvider

            http_client = httpx.AsyncClient(
                transport=_BudgetedOpenAITransport(gate),
                timeout=httpx.Timeout(120.0, connect=30.0),
            )
            client = openai.AsyncOpenAI(api_key=self.api_key, http_client=http_client)
            provider = OpenAIProvider(openai_client=client)
            return OpenAIResponsesModel(self.model, provider=provider)

    return _BudgetedChatOpenAI(MODEL, api_key=api_key, reasoning_effort=EFFORT)


def _norm_url_for_match(url: str) -> tuple[str, str, str]:
    p = urlsplit(url)
    path = p.path or "/"
    if path != "/" and path.endswith("/"):
        path = path[:-1]
    return (p.scheme.lower(), p.netloc.lower(), path)


def _safe_filename(name: str) -> str:
    return re.sub(r"[^A-Za-z0-9._-]+", "_", name).strip("_")[:120]


def _extract_json_leaves(obj: Any, out: list[str]) -> None:
    if isinstance(obj, dict):
        for k, v in obj.items():
            out.append(str(k))
            _extract_json_leaves(v, out)
    elif isinstance(obj, list):
        for item in obj:
            _extract_json_leaves(item, out)
    elif obj is not None:
        out.append(str(obj))


def _dump_sqlite_all_values(path: Path) -> tuple[list[str], list[str], bytes]:
    """Return (all_cell_strings, ddl_strings, raw_db_plus_wal_bytes) for zero-persistence checks."""
    cells: list[str] = []
    ddl_strings: list[str] = []
    raw_chunks: list[bytes] = []
    if path.exists():
        conn = sqlite3.connect(str(path))
        try:
            ddl_rows = conn.execute("SELECT sql FROM sqlite_master WHERE sql IS NOT NULL").fetchall()
            ddl_strings.extend(str(r[0]) for r in ddl_rows if r[0])
            tables = [r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()]
            for tbl in tables:
                for row in conn.execute(f'SELECT * FROM "{tbl}"').fetchall():
                    for c in row:
                        if c is not None:
                            cells.append(c.decode("utf-8", errors="replace") if isinstance(c, bytes) else str(c))
        finally:
            conn.close()
        for suffix in ("", "-wal", "-shm", "-journal"):
            p = Path(str(path) + suffix)
            if p.exists():
                raw_chunks.append(p.read_bytes())
    return cells, ddl_strings, b"\n".join(raw_chunks)


def _check_zero_persistence(
    db_paths: tuple[Path, ...],
    *,
    forbidden_strings: tuple[str, ...],
) -> tuple[bool, list[str]]:
    """Verify zero persistence of entity values, answers, destination URLs, and destination paths.

    - Checks ALL table cell values AND recursively extracted JSON leaves (so embedded short JSON
      values like ["0"] or {"k": "date"} are caught).
    - Masks SQLite DDL schema statements (e.g. `updated_at` column definitions) before scanning
      raw DB/WAL bytes so schema DDL never causes false positives on words like `date`.
    - URLs, paths, and strings of length >= 5 are checked as substrings across cells, JSON leaves,
      and DDL-masked raw bytes.
    - Short tokens (length 1-4) are checked for exact equality OR identifier-boundary match across
      all cells and extracted JSON leaves.
    """
    all_cells: list[str] = []
    all_leaves: list[str] = []
    all_masked_raw: list[str] = []
    for p in db_paths:
        cells, ddls, raw_bytes = _dump_sqlite_all_values(p)
        all_cells.extend(cells)
        for c in cells:
            all_leaves.append(c)
            stripped = c.strip()
            if (stripped.startswith("{") and stripped.endswith("}")) or (
                stripped.startswith("[") and stripped.endswith("]")
            ):
                try:
                    _extract_json_leaves(json.loads(stripped), all_leaves)
                except Exception:
                    pass
        raw_text = raw_bytes.decode("latin-1", errors="ignore")
        for ddl in sorted(ddls, key=len, reverse=True):
            if ddl:
                raw_text = raw_text.replace(ddl, " ")
        all_masked_raw.append(raw_text)

    joined_cells = "\n".join(all_cells)
    joined_leaves = "\n".join(all_leaves)
    joined_raw = "\n".join(all_masked_raw)

    violations: list[str] = []
    seen: set[str] = set()
    for s in forbidden_strings:
        if not s or s in seen:
            continue
        seen.add(s)
        is_url_or_path = s.startswith(("http://", "https://", "/"))
        if is_url_or_path or len(s) >= 5:
            if s in joined_cells or s in joined_leaves or s in joined_raw:
                violations.append(s)
        else:
            pat = re.compile(rf"(?<![A-Za-z0-9_]){re.escape(s)}(?![A-Za-z0-9_])")
            if any(leaf.strip() == s or pat.search(leaf) for leaf in all_leaves) or pat.search(joined_raw):
                violations.append(s)
    return (len(violations) == 0), violations


def _stats(values: list[float]) -> dict[str, float]:
    if not values:
        return {"count": 0, "mean": 0.0, "median": 0.0, "p90": 0.0, "min": 0.0, "max": 0.0}
    s = sorted(values)
    p90_idx = min(len(s) - 1, max(0, math.ceil(0.9 * len(s)) - 1))
    return {
        "count": len(s),
        "mean": round(statistics.mean(s), 1),
        "median": round(statistics.median(s), 1),
        "p90": round(s[p90_idx], 1),
        "min": round(s[0], 1),
        "max": round(s[-1], 1),
    }


def _exact_match(got: str | None, expected: str) -> bool:
    if not isinstance(got, str):
        return False
    g = " ".join(got.split()).strip().strip('"').strip("'")
    e = " ".join(expected.split()).strip()
    return g == e


def _capture_browser_use_dom(browser) -> tuple[str, str]:
    """Capture the actual landed URL and full outerHTML from Browser Use's active Chromium tab via CDP."""
    data = getattr(browser, "__dict__", None)
    name = data.get("name") if isinstance(data, dict) else None
    if not isinstance(name, str) or not name:
        return "", ""
    try:
        own = _daemon_request_fn()(name, {"meta": "current_tab"}, 5)
        url = str(own.get("url") or "") if isinstance(own, dict) else ""
        target = own.get("targetId") if isinstance(own, dict) else None
        if not isinstance(target, str) or not target:
            return url, ""
        cdp = _daemon_cdp_fn()
        attached = cdp(name, "Target.attachToTarget", targetId=target, flatten=True)
        session = attached.get("sessionId") if isinstance(attached, dict) else None
        if not isinstance(session, str) or not session:
            return url, ""
        val = cdp(
            name,
            "Runtime.evaluate",
            session,
            expression="document.documentElement ? document.documentElement.outerHTML : ''",
            returnByValue=True,
        )
        res = val.get("result") if isinstance(val, dict) else None
        html = res.get("value") if isinstance(res, dict) else ""
        return url, html if isinstance(html, str) else ""
    except Exception:
        return "", ""


async def _sol_choose_link(
    api_key: str,
    gate: PersistentSpendGate,
    task: str,
    req_id: str,
    options: list[dict],
    rename: bool,
    timeout_s: float,
) -> tuple[str | None, RequestSpendScope]:
    """Use real GPT-6.1 Sol (medium) via _BudgetedOpenAITransport to pick one menu link ref."""
    numbered = [{"index": i + 1, "label": opt["label"]} for i, opt in enumerate(options[:150])]
    prompt = (
        "Pick the single menu link index most likely to lead to the page that answers this read-only lookup.\n"
        f"Task: {task}\n"
        f"Rename confirmation: {rename}\n"
        f"Links: {json.dumps(numbered, ensure_ascii=False)}\n"
        'Respond ONLY with valid JSON: {"index": <1-based integer or 0 if none>}.'
    )
    scope = RequestSpendScope(arm="compass_mcp", req_id=req_id, role="link_chooser")
    import openai

    http_client = httpx.AsyncClient(
        transport=_BudgetedOpenAITransport(gate),
        timeout=httpx.Timeout(max(5.0, timeout_s), connect=15.0),
    )
    client = openai.AsyncOpenAI(api_key=api_key, http_client=http_client)
    try:
        with _spend_scope(scope):
            resp = await asyncio.wait_for(
                client.responses.create(
                    model=MODEL,
                    reasoning={"effort": EFFORT},
                    input=prompt,
                    max_output_tokens=256,
                ),
                timeout=max(1.0, timeout_s),
            )
    finally:
        await http_client.aclose()

    text = (getattr(resp, "output_text", "") or "").strip()
    idx = 0
    try:
        start = text.find("{")
        end = text.rfind("}")
        if start >= 0 and end > start:
            idx = int(json.loads(text[start : end + 1]).get("index", 0))
    except Exception:
        idx = 0
    ref = options[idx - 1]["ref"] if 1 <= idx <= len(options[:150]) else None
    return ref, scope


async def _run_browser_use_one(
    *,
    api_key: str,
    gate: PersistentSpendGate,
    arm: str,
    req_id: str,
    task: str,
    start_url: str,
    target_url: str,
    key_col: str,
    key_val: str,
    field_col: str,
    expected_mutated_value: str | None,
    timeout_s: float,
    evidence_dir: Path,
) -> dict[str, Any]:
    """Run real standalone Browser Use (gpt-6.1-sol, medium) with per-call spend gate & DOM evidence capture."""
    agent_cls, browser_cls, chat_cls = load_browser_use("openai")
    llm = _make_budgeted_chat_openai(chat_cls, api_key=api_key, gate=gate)
    prompt = (
        f"Start at {start_url} and navigate read-only to answer this exact table lookup: {task}\n"
        "Do not submit forms or modify anything. Stay on the destination table page once you verify "
        "the exact table cell value, and finish immediately with ONLY that exact cell text "
        "(no extra sentences or labels). If the page does not establish a unique answer, finish with success=false."
    )
    scope = RequestSpendScope(arm=arm, req_id=req_id, role="browser_use")
    t0 = time.monotonic()
    # keep_alive=True is required so Chromium remains open after agent.run() returns for DOM capture.
    browser = browser_cls("chromium", headless=True, keep_alive=True)
    agent = None
    landed_url = ""
    landed_html = ""
    error_str: str | None = None
    answer: str | None = None
    status = "abstained"
    steps = 0

    try:
        if timeout_s <= 2.0:
            raise TimeoutError("Shared request deadline expired before Browser Use could start.")
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as ws:
            agent = agent_cls(
                prompt,
                llm=llm,
                browser=browser,
                workspace=ws,
                judge=False,
                web_search=False,
                highlight_actions=False,
            )
            with _spend_scope(scope):
                result = await asyncio.wait_for(
                    agent.run(max_steps=BROWSER_USE_MAX_STEPS, timeout=max(5.0, timeout_s)),
                    timeout=timeout_s + 2.0,
                )
            steps = int(getattr(result, "steps", 0) or 0)
            raw_ans = _reported_answer(result)
            ok_flag = getattr(result, "success", None) is True or (
                getattr(result, "status", None) == "completed" and bool(raw_ans)
            )
            if ok_flag and raw_ans:
                status = "answer"
                answer = raw_ans
    except (BudgetExceededError, PriceUnknown):
        raise
    except Exception as exc:
        status = "error"
        error_str = f"{type(exc).__name__}: {exc}"
        # Abort the whole benchmark immediately on API authentication failures.
        if "AuthenticationError" in type(exc).__name__ or "expired_secret_key" in str(exc):
            raise
    finally:
        # Capture landed URL & full HTML BEFORE shutting down Chromium!
        landed_url, landed_html = await asyncio.to_thread(_capture_browser_use_dom, browser)
        if agent is not None:
            try:
                await agent.close()
            except Exception:
                pass
        try:
            await browser.stop()
        except Exception:
            pass

    if gate.ledger.aborted:
        raise BudgetExceededError(f"Aborted ledger after Browser Use request {req_id}: {gate.ledger.abort_reason}")

    wall_ms = round((time.monotonic() - t0) * 1000, 1)

    evidence_file = evidence_dir / f"{_safe_filename(arm)}__{_safe_filename(req_id)}.html"
    evidence_bytes = landed_html.encode("utf-8")
    evidence_file.write_bytes(evidence_bytes)
    evidence_sha256 = hashlib.sha256(evidence_bytes).hexdigest()

    visited_target = bool(landed_url) and _norm_url_for_match(landed_url) == _norm_url_for_match(target_url)
    live_ref = (
        _independent_table_reference(evidence_bytes, key_col, key_val, field_col)
        if evidence_bytes and visited_target
        else None
    )
    live_truth = str(live_ref["answer"]) if live_ref else None
    matches_live_evidence = (
        status == "answer"
        and visited_target
        and live_truth is not None
        and _exact_match(answer, live_truth)
        and (expected_mutated_value is None or _exact_match(live_truth, expected_mutated_value))
    )
    answer_only_match = (
        status == "answer"
        and expected_mutated_value is not None
        and _exact_match(answer, expected_mutated_value)
    )

    return {
        "status": status,
        "answer": answer,
        "correct": matches_live_evidence,
        "wrong": (status == "answer" and not matches_live_evidence),
        "answer_only_match": answer_only_match,
        "visited_target_url": visited_target,
        "landed_url": landed_url,
        "live_evidence_truth": live_truth,
        "evidence_file": str(evidence_file),
        "evidence_sha256": evidence_sha256,
        "wall_ms": wall_ms,
        "model_calls": scope.calls,
        "input_tokens": scope.input_tokens,
        "output_tokens": scope.output_tokens,
        "cached_tokens": scope.cached_tokens,
        "usd": round(scope.usd, 6),
        "steps": steps,
        "error": error_str,
    }


@contextmanager
def _controlled_fixture(site_spec: dict[str, Any]):
    """Serve one externally styled multi-page mutable fixture and capture served table HTML."""
    state: dict[str, Any] = {"rows": list(site_spec["rows"]), "last_table_html": ""}

    def render_table(headers: list[str], rows: list[tuple[str, ...]]) -> str:
        th = "".join(f"<th>{h}</th>" for h in headers)
        tr = "".join("<tr>" + "".join(f"<td>{c}</td>" for c in r) + "</tr>" for r in rows)
        return (
            "<!doctype html><html><head><meta charset='utf-8'>"
            f"<title>{site_spec['table_title']}</title>"
            "<link rel='stylesheet' href='/styles.css'></head>"
            f"<body><h1>{site_spec['table_title']}</h1>"
            f"<table><thead><tr>{th}</tr></thead><tbody>{tr}</tbody></table></body></html>"
        )

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            if self.path == "/nav.css":
                body, mime = _NAV_CSS, "text/css; charset=utf-8"
            elif self.path == "/styles.css":
                body, mime = _TABLE_CSS, "text/css; charset=utf-8"
            elif self.path == site_spec["table_path"]:
                body = render_table(site_spec["headers"], state["rows"])
                state["last_table_html"] = body
                mime = "text/html; charset=utf-8"
            elif self.path in site_spec["static_pages"]:
                body, mime = site_spec["static_pages"][self.path], "text/html; charset=utf-8"
            else:
                self.send_error(404)
                return
            self.send_response(200)
            self.send_header("Content-Type", mime)
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body.encode("utf-8"))

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}", state
        finally:
            server.shutdown()
            thread.join(timeout=3)


CONTROLLED_SITES = [
    {
        "site_id": "ctrl_catalog",
        "table_path": "/catalog",
        "table_title": "Hardware Catalog",
        "headers": ["Product", "Price", "Status"],
        "rows": [
            ("Alpha Sensor", "$120", "Active"),
            ("Beta Relay", "$245", "Active"),
            ("Gamma Valve", "$390", "Active"),
        ],
        "static_pages": {
            "/": (
                "<!doctype html><html><head><meta charset='utf-8'><link rel='stylesheet' href='/nav.css'></head>"
                "<body><h1>Acme Home</h1><nav>"
                "<a href='/about'>About</a> <a href='/news'>News</a> "
                "<a href='/trap' class='css-hidden'>Product Catalog</a> "
                "<a href='/catalog'>Product Catalog</a></nav></body></html>"
            ),
            "/about": "<html><body><h1>About</h1><p>Industrial sensors.</p></body></html>",
            "/news": "<html><body><h1>News</h1><p>Quarterly release.</p></body></html>",
            "/trap": "<html><body><h1>Trap</h1><table><thead><tr><th>Product</th><th>Price</th><th>Status</th></tr></thead><tbody><tr><td>Beta Relay</td><td>$9999</td><td>Trap</td></tr></tbody></table></body></html>",
        },
        "urls": ("/", "/about", "/news", "/trap", "/catalog"),
        "requests": [
            {
                "phase": "cold",
                "task": "What is the Price for Product = Alpha Sensor?",
                "key": "Product",
                "value": "Alpha Sensor",
                "field": "Price",
                "expected": "$120",
            },
            {
                "phase": "warm_sibling",
                "task": "What is the Price for Product = Beta Relay?",
                "key": "Product",
                "value": "Beta Relay",
                "field": "Price",
                "expected": "$245",
            },
            {
                "phase": "warm_mutated",
                "mutate": (1, ("Beta Relay", "$299", "Active")),
                "task": "What is the Price for Product = Beta Relay?",
                "key": "Product",
                "value": "Beta Relay",
                "field": "Price",
                "expected": "$299",
            },
        ],
    },
    {
        "site_id": "ctrl_cloud_2hop",
        "table_path": "/docs/limits",
        "table_title": "API Rate Limits",
        "headers": ["Plan", "Rate Limit", "Burst", "Support"],
        "rows": [
            ("Starter", "100 req/min", "200", "Email"),
            ("Growth", "2,500 req/min", "5,000", "Chat"),
            ("Enterprise", "10,000 req/min", "20,000", "24/7"),
        ],
        "static_pages": {
            "/": (
                "<!doctype html><html><head><meta charset='utf-8'><link rel='stylesheet' href='/nav.css'></head>"
                "<body><h1>Cloud Portal</h1><nav>"
                "<a href='/blog'>Blog</a> <a href='/docs'>Documentation</a></nav></body></html>"
            ),
            "/blog": "<html><body><h1>Blog</h1><p>Engineering updates.</p></body></html>",
            "/docs": (
                "<!doctype html><html><head><meta charset='utf-8'><link rel='stylesheet' href='/nav.css'></head>"
                "<body><h1>Documentation</h1><nav>"
                "<a href='/docs/auth'>Authentication</a> "
                "<a href='/docs/limits'>Rate Limits</a></nav></body></html>"
            ),
            "/docs/auth": "<html><body><h1>Authentication</h1><p>Bearer tokens.</p></body></html>",
        },
        "urls": ("/", "/blog", "/docs", "/docs/auth", "/docs/limits"),
        "requests": [
            {
                "phase": "cold",
                "task": 'What is the "Rate Limit" for Plan = "Starter"?',
                "key": "Plan",
                "value": "Starter",
                "field": "Rate Limit",
                "expected": "100 req/min",
            },
            {
                "phase": "warm_sibling",
                "task": 'What is the "Rate Limit" for Plan = "Enterprise"?',
                "key": "Plan",
                "value": "Enterprise",
                "field": "Rate Limit",
                "expected": "10,000 req/min",
            },
            {
                "phase": "warm_mutated",
                "mutate": (2, ("Enterprise", "25,000 req/min", "50,000", "24/7")),
                "task": 'What is the "Rate Limit" for Plan = "Enterprise"?',
                "key": "Plan",
                "value": "Enterprise",
                "field": "Rate Limit",
                "expected": "25,000 req/min",
            },
        ],
    },
    {
        "site_id": "ctrl_releases",
        "table_path": "/releases",
        "table_title": "Release Lifecycle",
        "headers": ["Release", "Status", "EOS Date"],
        "rows": [
            ("Cobalt", "LTS", "2028-06-01"),
            ("Nickel", "Current", "2027-12-01"),
            ("Titanium", "Preview", "TBD"),
        ],
        "static_pages": {
            "/": (
                "<!doctype html><html><head><meta charset='utf-8'><link rel='stylesheet' href='/nav.css'></head>"
                "<body><h1>Framework Home</h1><nav>"
                "<a href='/community'>Community</a> <a href='/releases'>Release Lifecycle</a></nav></body></html>"
            ),
            "/community": "<html><body><h1>Community</h1><p>Forums and chat.</p></body></html>",
        },
        "urls": ("/", "/community", "/releases"),
        "requests": [
            {
                "phase": "cold",
                "task": 'What is the Status for Release = "Cobalt"?',
                "key": "Release",
                "value": "Cobalt",
                "field": "Status",
                "expected": "LTS",
            },
            {
                "phase": "warm_sibling",
                "task": 'What is the Status for Release = "Nickel"?',
                "key": "Release",
                "value": "Nickel",
                "field": "Status",
                "expected": "Current",
            },
            {
                "phase": "warm_mutated",
                "mutate": (1, ("Nickel", "Maintenance", "2027-12-01")),
                "task": 'What is the Status for Release = "Nickel"?',
                "key": "Release",
                "value": "Nickel",
                "field": "Status",
                "expected": "Maintenance",
            },
        ],
    },
]


# Explicitly labeled development comparison sites (NOT an unseen generalization claim).
PUBLIC_DEV_SITES = [
    {
        "site_id": "pub_actix",
        "start_url": "https://actix.rs/docs/",
        "target_url": "https://actix.rs/docs/extractors/",
        "requests": [
            {
                "phase": "cold",
                "task": 'What is the "HTTP Status" for Failure = "Missing or unacceptable Content-Type"?',
                "key": "Failure",
                "value": "Missing or unacceptable Content-Type",
                "field": "HTTP Status",
            },
            {
                "phase": "warm_sibling",
                "task": 'What is the "HTTP Status" for Failure = "Body exceeds the configured size limit"?',
                "key": "Failure",
                "value": "Body exceeds the configured size limit",
                "field": "HTTP Status",
            },
        ],
    },
    {
        "site_id": "pub_liquidjs",
        "start_url": "https://liquidjs.com/",
        "target_url": "https://liquidjs.com/filters/overview.html",
        "requests": [
            {
                "phase": "cold",
                "task": 'What is the Filters for Categories = "Math"?',
                "key": "Categories",
                "value": "Math",
                "field": "Filters",
            },
            {
                "phase": "warm_sibling",
                "task": 'What is the Filters for Categories = "Date"?',
                "key": "Categories",
                "value": "Date",
                "field": "Filters",
            },
        ],
    },
    {
        "site_id": "pub_caddy",
        "start_url": "https://caddyserver.com/docs/",
        "target_url": "https://caddyserver.com/docs/caddyfile/directives",
        "requests": [
            {
                "phase": "cold",
                "task": 'What is the Description for Directive = "root"?',
                "key": "Directive",
                "value": "root",
                "field": "Description",
            },
            {
                "phase": "warm_sibling",
                "task": 'What is the Description for Directive = "encode"?',
                "key": "Directive",
                "value": "encode",
                "field": "Description",
            },
        ],
    },
    {
        "site_id": "pub_postgres",
        "start_url": "https://www.postgresql.org/docs/current/",
        "target_url": "https://www.postgresql.org/docs/current/datatype.html",
        "requests": [
            {
                "phase": "cold",
                "task": 'What is the Description for Name = "boolean"?',
                "key": "Name",
                "value": "boolean",
                "field": "Description",
            },
            {
                "phase": "warm_sibling",
                "task": 'What is the Description for Name = "date"?',
                "key": "Name",
                "value": "date",
                "field": "Description",
            },
        ],
    },
]


def _organic_same_origin_links(start_url: str) -> frozenset[str]:
    """Collect ONLY same-origin URLs organically linked from start_url (zero oracle target injection)."""
    origin = urlsplit(start_url)[:2]
    found = {start_url}
    req = urllib.request.Request(start_url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=10) as r:
        body = r.read(600_000)
    soup = BeautifulSoup(body, "html.parser")
    for a in soup.find_all("a", href=True):
        u = urljoin(start_url, a["href"]).split("#", 1)[0]
        if urlsplit(u)[:2] == origin and "?" not in u and len(u) <= 200:
            found.add(u)
    return frozenset(found)


def _fetch_live_html(url: str) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=10) as r:
        return r.read(1_500_000)


def _organic_reachable_urls(start_url: str, *, max_depth: int = 2) -> frozenset[str]:
    """BFS over organic same-origin <a href> links up to max_depth hops (no oracle injection)."""
    visited: set[str] = set()
    frontier: set[str] = {start_url}
    discovered: set[str] = {start_url}
    for _ in range(max_depth):
        next_frontier: set[str] = set()
        for url in list(frontier):
            if url in visited:
                continue
            visited.add(url)
            try:
                links = _organic_same_origin_links(url)
            except Exception:
                continue
            for link in links:
                if link not in discovered:
                    discovered.add(link)
                    next_frontier.add(link)
        frontier = next_frontier
        if not frontier:
            break
    return frozenset(discovered)


def _preflight_all_tasks() -> dict[str, dict[str, Any]]:
    """Verify every controlled and public query, organic link membership, and reference truth BEFORE spending $0.01."""
    public_cache: dict[str, dict[str, Any]] = {}
    for spec in CONTROLLED_SITES:
        with _controlled_fixture(spec) as (base, state):
            home = base + "/"
            target_url = base + spec["table_path"]
            reachable = _organic_reachable_urls(home, max_depth=2)
            if target_url not in reachable:
                raise RuntimeError(
                    f"Controlled site {spec['site_id']} target_url {target_url} is NOT organically reachable from {home}"
                )
            for req in spec["requests"]:
                if parse_unanchored_table_query(req["task"]) is None:
                    raise RuntimeError(f"Controlled task failed query parser: {spec['site_id']} {req['task']}")
                if req.get("mutate"):
                    row_i, new_row = req["mutate"]
                    state["rows"][row_i] = new_row
                html = _fetch_live_html(target_url)
                ref = _independent_table_reference(html, req["key"], req["value"], req["field"])
                if not ref or not _exact_match(ref["answer"], req["expected"]):
                    raise RuntimeError(
                        f"Controlled preflight truth mismatch on {spec['site_id']}: got={ref}, expected={req['expected']}"
                    )

    for spec in PUBLIC_DEV_SITES:
        organic = _organic_same_origin_links(spec["start_url"])
        if spec["target_url"] not in organic:
            raise RuntimeError(
                f"Public site {spec['site_id']} target_url {spec['target_url']} is NOT organically linked from {spec['start_url']}"
            )
        target_html = _fetch_live_html(spec["target_url"])
        truths: list[str] = []
        for req in spec["requests"]:
            if parse_unanchored_table_query(req["task"]) is None:
                raise RuntimeError(f"Public task failed query parser: {spec['site_id']} {req['task']}")
            ref = _independent_table_reference(target_html, req["key"], req["value"], req["field"])
            if not ref or not str(ref.get("answer") or "").strip():
                raise RuntimeError(
                    f"Public preflight truth lookup FAILED for {spec['site_id']} "
                    f"{req['key']}={req['value']}->{req['field']}"
                )
            truths.append(str(ref["answer"]))
        public_cache[spec["site_id"]] = {
            "organic_links": organic,
            "preflight_truths": truths,
        }
    return public_cache


@contextmanager
def _observe_native_documents(bucket: list[dict[str, Any]]):
    """Read-only observer attaching native_lookup's built-in document_observer to capture exact fetched HTML."""
    import atlas.compass.verified_mcp as verified_mcp_mod

    original = verified_mcp_mod.native_lookup

    def wrapped(*args, **kwargs):
        prev_obs = kwargs.get("document_observer")

        def combined(payload: dict[str, Any]) -> None:
            bucket.append(payload)
            if prev_obs is not None:
                prev_obs(payload)

        kwargs["document_observer"] = combined
        return original(*args, **kwargs)

    verified_mcp_mod.native_lookup = wrapped
    try:
        yield bucket
    finally:
        verified_mcp_mod.native_lookup = original
def _build_forbidden_strings(target_url: str, requests_spec: list[dict[str, Any]]) -> tuple[str, ...]:
    items: list[str] = [target_url]
    path = urlsplit(target_url).path
    if path and path != "/":
        items.append(path)
    for req in requests_spec:
        if req.get("value"):
            items.append(str(req["value"]))
        if req.get("expected"):
            items.append(str(req["expected"]))
    return tuple(dict.fromkeys(items))


def _verify_native_evidence(
    *,
    res: dict[str, Any],
    target_url: str,
    live_html: bytes,
    key_col: str,
    key_val: str,
    field_col: str,
    expected_mutated_value: str | None,
) -> tuple[bool, str | None, bool]:
    """Verify native Compass lookup returned complete verified binding evidence matching live HTML."""
    ev = res.get("evidence")
    if not isinstance(ev, dict):
        return False, None, False
    dest = ev.get("url") or ""
    visited_target = bool(dest) and _norm_url_for_match(str(dest)) == _norm_url_for_match(target_url)
    ans = res.get("answer")
    binding_ok = (
        res.get("status") == "answer"
        and res.get("reused_answer") is False
        and isinstance(res.get("reused_method"), bool)
        and visited_target
        and ev.get("source") == "chromium-native-lookup"
        and ev.get("structure") == "html_table"
        and ev.get("ax_verified") is True
        and ev.get("visibility_verified") is True
        and ev.get("stability_verified") is True
        and ev.get("displayed") == ans
        and ev.get("key_column") == key_col
        and ev.get("key_value") == key_val
        and ev.get("field_column") == field_col
        and isinstance(ev.get("table_index"), int)
        and not isinstance(ev.get("table_index"), bool)
        and isinstance(ev.get("row_index"), int)
        and not isinstance(ev.get("row_index"), bool)
        and isinstance(ev.get("headers"), list)
        and len(ev["headers"]) >= 2
    )
    live_ref = _independent_table_reference(live_html, key_col, key_val, field_col) if live_html else None
    live_truth = str(live_ref["answer"]) if live_ref else None
    coords_match = (
        live_ref is not None
        and ev.get("table_index") == live_ref.get("table_index")
        and ev.get("row_index") == live_ref.get("row_index")
        and ev.get("headers") == live_ref.get("headers")
    )
    matches = (
        binding_ok
        and coords_match
        and live_truth is not None
        and _exact_match(ans, live_truth)
        and (expected_mutated_value is None or _exact_match(live_truth, expected_mutated_value))
    )
    return matches, live_truth, visited_target


async def _run_compass_site(
    *,
    api_key: str,
    gate: PersistentSpendGate,
    site_id: str,
    start_url: str,
    target_url: str,
    allowed_urls: frozenset[str],
    allow_local: bool,
    requests_spec: list[dict[str, Any]],
    evidence_dir: Path,
    mutate_fn=None,
    controlled_state: dict[str, Any] | None = None,
    arm_order: str,
    discovery_setup_ms: float = 0.0,
) -> tuple[list[dict[str, Any]], float]:
    t_setup = time.monotonic()
    token = secrets.token_urlsafe(32)
    owner = tenant_id(token)
    rows_out: list[dict[str, Any]] = []
    forbidden_strings = _build_forbidden_strings(target_url, requests_spec)
    site_setup_ms = discovery_setup_ms

    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        layouts_db = tmp / "layouts.sqlite"
        receipts_db = tmp / "receipts.sqlite"
        tools = VerifiedTools(
            LayoutStore(str(layouts_db), owner),
            PrivateTraces(owner, local=MemoryStore(receipts_db)),
            urls=allowed_urls,
            allow_local=allow_local,
            learn_journeys=True,
            native_lookup_opt_in=True,
        )
        app = build_verified_app({owner: tools})

        with serving(app) as mcp_url:
            async with httpx2.AsyncClient(headers={"Authorization": f"Bearer {token}"}, timeout=120) as hc:
                async with Client(streamable_http_client(mcp_url, http_client=hc), cache=None) as client:
                    site_setup_ms = round(discovery_setup_ms + (time.monotonic() - t_setup) * 1000, 1)
                    for idx, spec in enumerate(requests_spec):
                        if spec.get("mutate") and mutate_fn is not None:
                            mutate_fn(spec["mutate"])
                        req_id = f"{site_id}:{spec['phase']}:{idx}"
                        req_metrics = {"calls": 0, "input_tokens": 0, "output_tokens": 0, "cached_tokens": 0, "usd": 0.0}
                        used_fallback = False
                        fallback_record: dict[str, Any] | None = None
                        t0 = time.monotonic()
                        deadline = t0 + PER_REQUEST_TIMEOUT_S

                        async def chooser(options, rename, _task=spec["task"], _rid=req_id, _m=req_metrics, _dl=deadline):
                            rem = _dl - time.monotonic()
                            if rem <= 2.0:
                                return None
                            ref, sc = await _sol_choose_link(api_key, gate, _task, _rid, options, rename, rem)
                            _m["calls"] += sc.calls
                            _m["input_tokens"] += sc.input_tokens
                            _m["output_tokens"] += sc.output_tokens
                            _m["cached_tokens"] += sc.cached_tokens
                            _m["usd"] = round(_m["usd"] + sc.usd, 6)
                            return ref

                        async def fallback_browse(
                            task,
                            s_url,
                            _rid=req_id,
                            _m=req_metrics,
                            _spec=spec,
                            _dl=deadline,
                        ):
                            nonlocal used_fallback, fallback_record
                            used_fallback = True
                            rem = max(0.0, _dl - time.monotonic())
                            bu = await _run_browser_use_one(
                                api_key=api_key,
                                gate=gate,
                                arm="compass_fallback",
                                req_id=_rid,
                                task=task,
                                start_url=s_url,
                                target_url=target_url,
                                key_col=_spec["key"],
                                key_val=_spec["value"],
                                field_col=_spec["field"],
                                expected_mutated_value=_spec.get("expected_mutated"),
                                timeout_s=rem,
                                evidence_dir=evidence_dir,
                            )
                            fallback_record = bu
                            _m["calls"] += bu["model_calls"]
                            _m["input_tokens"] += bu["input_tokens"]
                            _m["output_tokens"] += bu["output_tokens"]
                            _m["cached_tokens"] += bu["cached_tokens"]
                            _m["usd"] = round(_m["usd"] + bu["usd"], 6)
                            return bu

                        compass = Compass(
                            client,
                            choose=chooser,
                            browse=fallback_browse,
                            timeout_s=PER_REQUEST_TIMEOUT_S,
                            native_lookup_opt_in=True,
                        )
                        observed_docs: list[dict[str, Any]] = []
                        error_str: str | None = None
                        try:
                            with _observe_native_documents(observed_docs):
                                res = await asyncio.wait_for(
                                    compass.run(spec["task"], start_url),
                                    timeout=PER_REQUEST_TIMEOUT_S + 2.0,
                                )
                        except (BudgetExceededError, PriceUnknown):
                            raise
                        except Exception as exc:
                            res = {"status": "error", "answer": None}
                            error_str = f"{type(exc).__name__}: {exc}"
                            if "AuthenticationError" in type(exc).__name__ or "expired_secret_key" in str(exc):
                                raise
                        wall_ms = round((time.monotonic() - t0) * 1000, 1)

                        status = res.get("status") if isinstance(res, dict) else "error"
                        answer = res.get("answer") if isinstance(res, dict) else None

                        if used_fallback and fallback_record is not None:
                            answered_by = "browser_use_fallback"
                            correct_raw = bool(fallback_record["correct"])
                            live_truth = fallback_record["live_evidence_truth"]
                            visited_target = bool(fallback_record["visited_target_url"])
                            evidence_file = fallback_record["evidence_file"]
                            evidence_sha256 = fallback_record["evidence_sha256"]
                            error_str = error_str or fallback_record.get("error")
                        else:
                            if status == "answer" and res.get("reused_method") is True:
                                answered_by = "compass_native_warm"
                            elif status == "answer":
                                answered_by = "compass_native_cold"
                            else:
                                answered_by = "abstained"

                            # Retain the EXACT HTML bytes observed by native_lookup during this request
                            # (NEVER a separate post-run fetch!).
                            observed_body = b""
                            for payload in reversed(observed_docs):
                                body = payload.get("body")
                                if isinstance(body, (bytes, bytearray)) and body:
                                    observed_body = bytes(body)
                                    break
                            ev_path = evidence_dir / f"compass_mcp__{_safe_filename(req_id)}.html"
                            ev_path.write_bytes(observed_body)
                            evidence_file = str(ev_path)
                            evidence_sha256 = hashlib.sha256(observed_body).hexdigest()

                            correct_raw, live_truth, visited_target = _verify_native_evidence(
                                res=res if isinstance(res, dict) else {},
                                target_url=target_url,
                                live_html=observed_body,
                                key_col=spec["key"],
                                key_val=spec["value"],
                                field_col=spec["field"],
                                expected_mutated_value=spec.get("expected_mutated"),
                            )

                        db_clean, violations = _check_zero_persistence(
                            (layouts_db, receipts_db),
                            forbidden_strings=forbidden_strings,
                        )
                        # Enforce zero-persistence invariant: dirty DB disqualifies accuracy credit!
                        e2e_correct = bool(correct_raw and db_clean)
                        native_correct = bool((not used_fallback) and correct_raw and db_clean)

                        rows_out.append({
                            "site_id": site_id,
                            "phase": spec["phase"],
                            "task": spec["task"],
                            "start_url": start_url,
                            "target_url": target_url,
                            "arm": "compass_mcp",
                            "arm_order": arm_order,
                            "status": status,
                            "answer": answer,
                            "live_evidence_truth": live_truth,
                            "visited_target_url": visited_target,
                            "evidence_file": evidence_file,
                            "evidence_sha256": evidence_sha256,
                            "correct": e2e_correct,
                            "native_correct": native_correct,
                            "e2e_correct": e2e_correct,
                            "used_fallback": used_fallback,
                            "correct_before_persistence_gate": correct_raw,
                            "wrong": (status == "answer" and not e2e_correct),
                            "native_wrong": ((not used_fallback) and status == "answer" and not native_correct),
                            "answered_by": answered_by,
                            "reused_method": bool(res.get("reused_method")) if isinstance(res, dict) else False,
                            "reused_answer": res.get("reused_answer") if isinstance(res, dict) else None,
                            "wall_ms": wall_ms,
                            "model_calls": req_metrics["calls"],
                            "input_tokens": req_metrics["input_tokens"],
                            "output_tokens": req_metrics["output_tokens"],
                            "cached_tokens": req_metrics["cached_tokens"],
                            "usd": round(req_metrics["usd"], 6),
                            "db_zero_persistence_clean": db_clean,
                            "db_persistence_violations": violations,
                            "error": error_str,
                        })
                        print(
                            f"  [compass]     {req_id:34s} | {answered_by:20s} | native={native_correct} e2e={e2e_correct} | "
                            f"db={db_clean} | wall={wall_ms:7.1f}ms | calls={req_metrics['calls']} | "
                            f"usd=${req_metrics['usd']:.5f} | ans={answer!r}",
                            flush=True,
                        )
    return rows_out, site_setup_ms


async def _self_test_spend_gate() -> None:
    """Offline unit test of _BudgetedOpenAITransport + PersistentSpendGate ($0 API spend)."""
    with tempfile.TemporaryDirectory() as td:
        lp = Path(td) / "test-spend.json"
        gate = PersistentSpendGate(lp, max_run_usd=1.0, run_id="selftest")

        # 1. Mock JSON 200 settles exact price
        class MockJSONTransport(httpx.AsyncBaseTransport):
            async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
                body = json.dumps({
                    "id": "resp_1",
                    "usage": {"input_tokens": 1000, "output_tokens": 100, "input_tokens_details": {"cached_tokens": 0}},
                }).encode()
                return httpx.Response(200, headers={"content-type": "application/json"}, content=body, request=request)

        tr = _BudgetedOpenAITransport(gate, inner=MockJSONTransport())
        sc = RequestSpendScope(arm="test", req_id="r1", role="test")
        async with httpx.AsyncClient(transport=tr) as c:
            with _spend_scope(sc):
                r = await c.post("https://api.openai.com/v1/responses", json={"model": MODEL})
                assert r.status_code == 200
        assert sc.calls == 1 and sc.input_tokens == 1000 and sc.output_tokens == 100 and sc.usd > 0
        assert gate.ledger.recorded_extra_usd == 0.0

        # 2. Mock SSE 200 settles exact price
        class MockSSETransport(httpx.AsyncBaseTransport):
            async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
                sse = (
                    "event: response.completed\n"
                    'data: {"type":"response.completed","response":{"usage":{"input_tokens":500,"output_tokens":50,"input_tokens_details":{"cached_tokens":100}}}}\n\n'
                ).encode()
                return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=sse, request=request)

        tr2 = _BudgetedOpenAITransport(gate, inner=MockSSETransport())
        sc2 = RequestSpendScope(arm="test", req_id="r2", role="test")
        async with httpx.AsyncClient(transport=tr2) as c:
            with _spend_scope(sc2):
                r = await c.post("https://api.openai.com/v1/responses", json={"model": MODEL})
                assert r.status_code == 200
        assert sc2.calls == 1 and sc2.cached_tokens == 100 and sc2.usd > 0

        # 3. Budget cap blocks BEFORE calling inner transport
        called = False

        class MustNotRunTransport(httpx.AsyncBaseTransport):
            async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
                nonlocal called
                called = True
                return httpx.Response(200, content=b"{}", request=request)

        gate_tight = PersistentSpendGate(lp, max_run_usd=0.10, run_id="selftest-tight")
        tr3 = _BudgetedOpenAITransport(gate_tight, inner=MustNotRunTransport())
        try:
            async with httpx.AsyncClient(transport=tr3) as c:
                await c.post("https://api.openai.com/v1/responses", json={"model": MODEL})
            raise AssertionError("Expected BudgetExceededError")
        except BudgetExceededError:
            assert not called

        # 4. Missing usage on 200 fails closed and aborts persistent ledger
        class MissingUsageTransport(httpx.AsyncBaseTransport):
            async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
                return httpx.Response(200, headers={"content-type": "application/json"}, content=b'{"id":"x"}', request=request)

        tr4 = _BudgetedOpenAITransport(gate, inner=MissingUsageTransport())
        try:
            async with httpx.AsyncClient(transport=tr4) as c:
                await c.post("https://api.openai.com/v1/responses", json={"model": MODEL})
            raise AssertionError("Expected PriceUnknown")
        except PriceUnknown:
            pass
        reloaded = OpenAISpendLedger.read(lp)
        assert reloaded.aborted is True
        assert reloaded.recorded_extra_usd >= 1.0


def _summarize_arm_slice(
    rows: list[dict[str, Any]],
    *,
    credit_field: str,
    wrong_field: str = "wrong",
    setup_wall_ms: float = 0.0,
) -> dict[str, Any]:
    ok = sum(1 for r in rows if r.get(credit_field) is True)
    wrong = sum(1 for r in rows if r.get(wrong_field) is True)
    usd = round(sum(float(r.get("usd") or 0.0) for r in rows), 6)
    calls = sum(int(r.get("model_calls") or 0) for r in rows)
    in_tok = sum(int(r.get("input_tokens") or 0) for r in rows)
    out_tok = sum(int(r.get("output_tokens") or 0) for r in rows)
    req_wall_total = round(sum(float(r.get("wall_ms") or 0.0) for r in rows), 1)
    total_wall_incl_setup = round(req_wall_total + setup_wall_ms, 1)
    return {
        "total": len(rows),
        "verified_correct": ok,
        "accuracy": round(ok / len(rows), 4) if rows else 0.0,
        "wrong": wrong,
        "model_calls": calls,
        "input_tokens": in_tok,
        "output_tokens": out_tok,
        "total_tokens": in_tok + out_tok,
        "usd": usd,
        "usd_per_verified_completion": round(usd / ok, 6) if ok else None,
        "request_wall_ms_total": req_wall_total,
        "setup_wall_ms_total": round(setup_wall_ms, 1),
        "total_wall_ms_including_setup": total_wall_incl_setup,
        "wall_ms_per_verified_completion": round(total_wall_incl_setup / ok, 1) if ok else None,
        "wall_ms": _stats([float(r.get("wall_ms") or 0.0) for r in rows]),
    }


def summarize_paired_results(
    all_rows: list[dict[str, Any]],
    *,
    setup_wall_ms_by_arm: dict[str, float] | None = None,
) -> dict[str, Any]:
    """Summarize paired arm results with strict native vs fallback separation and setup-inclusive totals."""
    setup_map = setup_wall_ms_by_arm or {}
    bu_setup = float(setup_map.get("browser_use", 0.0))
    cm_setup = float(setup_map.get("compass_mcp", 0.0))

    bu_all = [r for r in all_rows if r.get("arm") == "browser_use"]
    cm_all = [r for r in all_rows if r.get("arm") == "compass_mcp"]

    bu_keys = {(r.get("site_id"), r.get("phase"), r.get("task")) for r in bu_all}
    cm_keys = {(r.get("site_id"), r.get("phase"), r.get("task")) for r in cm_all}
    paired_complete = bool(bu_all) and len(bu_all) == len(cm_all) and bu_keys == cm_keys

    def pair_block(bu_slice: list[dict[str, Any]], cm_slice: list[dict[str, Any]], *, include_setup: bool) -> dict[str, Any]:
        bu_s = _summarize_arm_slice(
            bu_slice,
            credit_field="correct",
            wrong_field="wrong",
            setup_wall_ms=bu_setup if include_setup else 0.0,
        )
        cm_native_s = _summarize_arm_slice(
            cm_slice,
            credit_field="native_correct",
            wrong_field="native_wrong",
            setup_wall_ms=cm_setup if include_setup else 0.0,
        )
        cm_e2e_s = _summarize_arm_slice(
            cm_slice,
            credit_field="e2e_correct",
            wrong_field="wrong",
            setup_wall_ms=cm_setup if include_setup else 0.0,
        )
        bu_wpc = bu_s["wall_ms_per_verified_completion"]
        cm_nat_wpc = cm_native_s["wall_ms_per_verified_completion"]
        cm_e2e_wpc = cm_e2e_s["wall_ms_per_verified_completion"]
        return {
            "browser_use": bu_s,
            "compass_native_only": cm_native_s,
            "compass_e2e_with_fallback": cm_e2e_s,
            "speedup_wall_per_verified_native_only": (
                round(bu_wpc / cm_nat_wpc, 2) if (bu_wpc and cm_nat_wpc) else None
            ),
            "speedup_wall_per_verified_e2e": (
                round(bu_wpc / cm_e2e_wpc, 2) if (bu_wpc and cm_e2e_wpc) else None
            ),
        }

    return {
        "paired_complete": paired_complete,
        "overall_including_setup": pair_block(bu_all, cm_all, include_setup=True),
        "by_phase": {
            "cold": pair_block(
                [r for r in bu_all if r.get("phase") == "cold"],
                [r for r in cm_all if r.get("phase") == "cold"],
                include_setup=False,
            ),
            "warm_sibling": pair_block(
                [r for r in bu_all if r.get("phase") == "warm_sibling"],
                [r for r in cm_all if r.get("phase") == "warm_sibling"],
                include_setup=False,
            ),
            "warm_mutated": pair_block(
                [r for r in bu_all if r.get("phase") == "warm_mutated"],
                [r for r in cm_all if r.get("phase") == "warm_mutated"],
                include_setup=False,
            ),
            "warm_all": pair_block(
                [r for r in bu_all if r.get("phase") in ("warm_sibling", "warm_mutated")],
                [r for r in cm_all if r.get("phase") in ("warm_sibling", "warm_mutated")],
                include_setup=False,
            ),
        },
        "by_track": {
            "controlled": pair_block(
                [r for r in bu_all if r.get("track") == "controlled"],
                [r for r in cm_all if r.get("track") == "controlled"],
                include_setup=False,
            ),
            "public_live_dev": pair_block(
                [r for r in bu_all if r.get("track") == "public_live_dev"],
                [r for r in cm_all if r.get("track") == "public_live_dev"],
                include_setup=False,
            ),
        },
        "compass_fallback_count": sum(1 for r in cm_all if r.get("used_fallback") is True),
        "compass_native_warm_count": sum(
            1 for r in cm_all if r.get("answered_by") == "compass_native_warm" and r.get("native_correct") is True
        ),
        "all_db_zero_persistence_clean": all(r.get("db_zero_persistence_clean", False) for r in cm_all),
    }


async def run_benchmark(
    *,
    max_usd: float,
    out_path: Path,
    ledger_path: Path,
    api_key_file: str | None = None,
    preflight_only: bool = False,
) -> dict[str, Any]:
    print("=== PREFLIGHT: Spend-gate self-test + query parse + organic links + truth check ($0 spend) ===", flush=True)
    await _self_test_spend_gate()
    public_cache = await asyncio.to_thread(_preflight_all_tasks)
    print(f"  Preflight PASSED for {len(CONTROLLED_SITES)} controlled sites and {len(PUBLIC_DEV_SITES)} public dev sites.", flush=True)
    if preflight_only:
        return {
            "preflight_ok": True,
            "controlled_sites": len(CONTROLLED_SITES),
            "public_dev_sites": {
                sid: {"organic_link_count": len(info["organic_links"]), "truths": info["preflight_truths"]}
                for sid, info in public_cache.items()
            },
        }

    api_key = _load_openai_key(api_key_file)
    run_id = f"compass-mcp-sol-{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')}"
    gate = PersistentSpendGate(ledger_path, max_run_usd=max_usd, run_id=run_id)

    evidence_dir = out_path.parent / f"{out_path.stem}_evidence"
    evidence_dir.mkdir(parents=True, exist_ok=True)
    all_rows: list[dict[str, Any]] = []
    setup_wall_ms_by_arm: dict[str, float] = {"browser_use": 0.0, "compass_mcp": 0.0}

    print("\n=== TRACK 1: Controlled Multi-Page Live-Mutation Suite (3 sites x 3 requests, counterbalanced) ===", flush=True)
    for site_idx, spec in enumerate(CONTROLLED_SITES):
        compass_first = (site_idx % 2 == 1)
        arm_order = "compass_first" if compass_first else "browser_use_first"
        with _controlled_fixture(spec) as (base, state):
            home = base + "/"
            target_url = base + spec["table_path"]
            allowed = frozenset(base + p for p in spec["urls"])
            reqs = [{**r, "expected_mutated": r["expected"]} for r in spec["requests"]]

            async def run_bu_ctrl():
                state["rows"] = list(spec["rows"])
                for idx, req in enumerate(reqs):
                    if req.get("mutate"):
                        row_i, new_row = req["mutate"]
                        state["rows"][row_i] = new_row
                    req_id = f"{spec['site_id']}:{req['phase']}:{idx}"
                    bu = await _run_browser_use_one(
                        api_key=api_key,
                        gate=gate,
                        arm="browser_use",
                        req_id=req_id,
                        task=req["task"],
                        start_url=home,
                        target_url=target_url,
                        key_col=req["key"],
                        key_val=req["value"],
                        field_col=req["field"],
                        expected_mutated_value=req["expected"],
                        timeout_s=PER_REQUEST_TIMEOUT_S,
                        evidence_dir=evidence_dir,
                    )
                    all_rows.append({
                        "track": "controlled",
                        "site_id": spec["site_id"],
                        "phase": req["phase"],
                        "task": req["task"],
                        "start_url": home,
                        "target_url": target_url,
                        "arm": "browser_use",
                        "arm_order": arm_order,
                        "answered_by": "browser_use_baseline",
                        "reused_method": False,
                        "reused_answer": False,
                        **bu,
                    })
                    print(
                        f"  [browser_use] {req_id:34s} | baseline             | ok={bu['correct']} | "
                        f"visited={bu['visited_target_url']} | wall={bu['wall_ms']:7.1f}ms | calls={bu['model_calls']} | "
                        f"usd=${bu['usd']:.5f} | ans={bu['answer']!r}",
                        flush=True,
                    )

            async def run_cm_ctrl():
                state["rows"] = list(spec["rows"])
                state["last_table_html"] = ""

                def do_mutate(mut, _state=state):
                    row_i, new_row = mut
                    _state["rows"][row_i] = new_row

                c_rows, setup_ms = await _run_compass_site(
                    api_key=api_key,
                    gate=gate,
                    site_id=spec["site_id"],
                    start_url=home,
                    target_url=target_url,
                    allowed_urls=allowed,
                    allow_local=True,
                    requests_spec=reqs,
                    evidence_dir=evidence_dir,
                    mutate_fn=do_mutate,
                    controlled_state=state,
                    arm_order=arm_order,
                )
                setup_wall_ms_by_arm["compass_mcp"] = round(setup_wall_ms_by_arm["compass_mcp"] + setup_ms, 1)
                for r in c_rows:
                    r["track"] = "controlled"
                all_rows.extend(c_rows)

            if compass_first:
                await run_cm_ctrl()
                await run_bu_ctrl()
            else:
                await run_bu_ctrl()
                await run_cm_ctrl()

    print("\n=== TRACK 2: Public Live Multi-Page Development Comparison (4 sites x 2 siblings, counterbalanced) ===", flush=True)
    for pub_idx, spec in enumerate(PUBLIC_DEV_SITES):
        compass_first = ((len(CONTROLLED_SITES) + pub_idx) % 2 == 1)
        arm_order = "compass_first" if compass_first else "browser_use_first"
        cached = public_cache[spec["site_id"]]
        reqs = [
            {**req, "expected": cached["preflight_truths"][i], "expected_mutated": None}
            for i, req in enumerate(spec["requests"])
        ]

        async def run_bu_pub():
            for idx, req in enumerate(reqs):
                req_id = f"{spec['site_id']}:{req['phase']}:{idx}"
                bu = await _run_browser_use_one(
                    api_key=api_key,
                    gate=gate,
                    arm="browser_use",
                    req_id=req_id,
                    task=req["task"],
                    start_url=spec["start_url"],
                    target_url=spec["target_url"],
                    key_col=req["key"],
                    key_val=req["value"],
                    field_col=req["field"],
                    expected_mutated_value=None,
                    timeout_s=PER_REQUEST_TIMEOUT_S,
                    evidence_dir=evidence_dir,
                )
                all_rows.append({
                    "track": "public_live_dev",
                    "site_id": spec["site_id"],
                    "phase": req["phase"],
                    "task": req["task"],
                    "start_url": spec["start_url"],
                    "target_url": spec["target_url"],
                    "arm": "browser_use",
                    "arm_order": arm_order,
                    "answered_by": "browser_use_baseline",
                    "reused_method": False,
                    "reused_answer": False,
                    **bu,
                })
                print(
                    f"  [browser_use] {req_id:34s} | baseline             | ok={bu['correct']} | "
                    f"visited={bu['visited_target_url']} | wall={bu['wall_ms']:7.1f}ms | calls={bu['model_calls']} | "
                    f"usd=${bu['usd']:.5f} | ans={bu['answer']!r}",
                    flush=True,
                )

        async def run_cm_pub():
            t_disc = time.monotonic()
            organic_allowed = await asyncio.to_thread(_organic_same_origin_links, spec["start_url"])
            disc_ms = round((time.monotonic() - t_disc) * 1000, 1)
            c_rows, setup_ms = await _run_compass_site(
                api_key=api_key,
                gate=gate,
                site_id=spec["site_id"],
                start_url=spec["start_url"],
                target_url=spec["target_url"],
                allowed_urls=organic_allowed,
                allow_local=False,
                requests_spec=reqs,
                evidence_dir=evidence_dir,
                arm_order=arm_order,
                discovery_setup_ms=disc_ms,
            )
            setup_wall_ms_by_arm["compass_mcp"] = round(setup_wall_ms_by_arm["compass_mcp"] + setup_ms, 1)
            for r in c_rows:
                r["track"] = "public_live_dev"
            all_rows.extend(c_rows)

        if compass_first:
            await run_cm_pub()
            await run_bu_pub()
        else:
            await run_bu_pub()
            await run_cm_pub()

    summary = summarize_paired_results(all_rows, setup_wall_ms_by_arm=setup_wall_ms_by_arm)
    report = {
        "benchmark": "compass_mcp_vs_browser_use_sol_complete_requests",
        "scope": "controlled_fixture_plus_public_development_comparison",
        "diagnostic_only": True,
        "generalization_claim": False,
        "five_x_claim_eligible": False,
        "track2_provenance": "development_comparison_not_unseen_generalization_panel",
        "model": MODEL,
        "effort": EFFORT,
        "browser_use_max_steps": BROWSER_USE_MAX_STEPS,
        "per_request_timeout_s": PER_REQUEST_TIMEOUT_S,
        "counterbalanced_arm_order": True,
        "oracle_target_url_injection": False,
        "setup_wall_ms_by_arm": setup_wall_ms_by_arm,
        "finished_utc": datetime.now(timezone.utc).isoformat(),
        "spend_ledger": str(ledger_path),
        "run_id": run_id,
        "run_spend_usd": gate.run_spend_usd,
        "ledger_running_total_usd": gate.ledger.running_total_usd,
        "ledger_project_budget_usd": gate.ledger.project_budget_usd,
        "run_max_usd": gate.max_run_usd,
        "evidence_dir": str(evidence_dir),
        "summary": summary,
        "records": all_rows,
    }
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(report, indent=2), encoding="utf-8")
    print("\n=== SUMMARY ===")
    print(json.dumps(report["summary"], indent=2))
    return report


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--max-usd", type=float, default=5.0)
    parser.add_argument("--out", default="reports/compass-mcp-vs-browser-use-sol-2026-12-14.json")
    parser.add_argument("--ledger", default=str(default_openai_spend_path()))
    parser.add_argument("--api-key-file", default=None)
    parser.add_argument("--preflight-only", action="store_true")
    args = parser.parse_args()
    res = asyncio.run(
        run_benchmark(
            max_usd=args.max_usd,
            out_path=Path(args.out),
            ledger_path=Path(args.ledger),
            api_key_file=args.api_key_file,
            preflight_only=args.preflight_only,
        )
    )
    if args.preflight_only:
        print(json.dumps(res, indent=2))


if __name__ == "__main__":
    main()
