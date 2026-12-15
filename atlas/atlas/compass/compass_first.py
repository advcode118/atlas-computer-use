"""Local, explicitly opted-in Compass-first read-only session over authenticated loopback MCP.

This module provides a usable caller-facing composition layer on top of the existing
verified MCP server, ``Compass`` client, ``LayoutStore``, ``PrivateTraces``, and
Chromium ``native_lookup`` verifier — keeping ``native_lookup_opt_in=False`` by default
and leaving ``verified_server.py`` (hosted pilot) and all approval boundaries untouched.

Architectural invariant:
  - Native verified success returns immediately with zero Browser Use calls.
  - Uncertainty / abstention optionally hands off the original ``(task, start_url)``
    to a caller-owned ``browse`` callback (e.g. Browser Use) at most once, preserving
    ``native_outcome="native_attempted_abstained"`` and ``completion_source="browser_use"``.
  - Disabled or unsupported safe requests report ``native_outcome="not_eligible_or_disabled"``
    with zero native dispatch or learning.
  - Unsafe, unapproved, mismatched, or volatile requests fail closed without routing
    around the restriction through fallback.
"""
from __future__ import annotations

import os
import re
import secrets
import stat
import time
from collections.abc import Awaitable, Callable, Iterable
from contextlib import AsyncExitStack, ExitStack
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from .connector import _blocked_url
from .journey_client import (
    Chooser,
    Compass,
    classify_lookup_request,
)

__all__ = ["CompassFirst", "CompassFirstResult"]

_FAIL_CLOSED_REASONS = frozenset({
    "unsafe_request",
    "mismatched_url",
    "unapproved_url",
    "volatile_route",
})

_TELEMETRY_OUTCOMES = frozenset({
    "verified_native_success",
    "native_attempted_abstained",
    "not_eligible_or_disabled",
})
_TELEMETRY_REASONS = frozenset({
    "verified",
    "not_enabled",
    "unsupported_task",
    "unsafe_request",
    "mismatched_url",
    "unapproved_url",
    "volatile_route",
    "uncertain",
    "timeout",
    "transport_error",
    "chooser_refused",
    "invalid_evidence",
})
_TELEMETRY_SOURCES = frozenset({"native", "browser_use", "none"})
_TELEMETRY_STATUSES = frozenset({"answer", "unsure", "fallback", "error"})
_SDDL_DACL_RE = re.compile(r"^([A-Z]*)(\(.*\))$")
_SDDL_ACE_RE = re.compile(r"\(([^()]+)\)")
_FILE_ATTRIBUTE_REPARSE_POINT = 0x0400


@dataclass(frozen=True)
class CompassFirstResult:
    """Structured outcome for one read-only Compass-first request.

    ``native_outcome`` is exhaustive:
      - ``"verified_native_success"``: live evidence accepted by ``_valid_native_answer()``.
      - ``"native_attempted_abstained"``: native workflow dispatched over MCP, no verified answer.
      - ``"not_eligible_or_disabled"``: no native dispatch (disabled, unsupported, or blocked).

    ``completion_source`` independently records ``"native" | "browser_use" | "none"``.
    A successful fallback never upgrades ``native_outcome`` or populates native ``evidence``.
    """

    native_outcome: str
    reason: str
    completion_source: str
    status: str
    answer: str | None = None
    evidence: dict[str, Any] | None = None
    fallback_result: Any = None
    reused_method: bool = False
    reused_answer: bool = False
    chooser_calls: int = 0
    chooser_ms: float = 0.0
    mcp_calls: int = 0
    fallback_calls: int = 0
    native_ms: float = 0.0
    fallback_ms: float = 0.0
    wall_ms: float = 0.0

    def to_dict(self) -> dict[str, Any]:
        """Full transient result envelope (never persist wholesale)."""
        return {
            "native_outcome": self.native_outcome,
            "reason": self.reason,
            "completion_source": self.completion_source,
            "status": self.status,
            "answer": self.answer,
            "evidence": self.evidence,
            "reused_method": self.reused_method,
            "reused_answer": self.reused_answer,
            "chooser_calls": self.chooser_calls,
            "chooser_ms": self.chooser_ms,
            "mcp_calls": self.mcp_calls,
            "fallback_calls": self.fallback_calls,
            "native_ms": self.native_ms,
            "fallback_ms": self.fallback_ms,
            "wall_ms": self.wall_ms,
        }

    def to_telemetry_dict(self) -> dict[str, Any]:
        """Content-free operational telemetry (strictly allowlisted codes; zero task/URL/entity/answer fields)."""
        return {
            "native_outcome": (
                self.native_outcome if self.native_outcome in _TELEMETRY_OUTCOMES else "not_eligible_or_disabled"
            ),
            "reason": self.reason if self.reason in _TELEMETRY_REASONS else "uncertain",
            "completion_source": (
                self.completion_source if self.completion_source in _TELEMETRY_SOURCES else "none"
            ),
            "status": self.status if self.status in _TELEMETRY_STATUSES else "fallback",
            "reused_method": bool(self.reused_method),
            "reused_answer": bool(self.reused_answer),
            "chooser_calls": int(self.chooser_calls),
            "chooser_ms": float(self.chooser_ms),
            "mcp_calls": int(self.mcp_calls),
            "fallback_calls": int(self.fallback_calls),
            "native_ms": float(self.native_ms),
            "fallback_ms": float(self.fallback_ms),
            "wall_ms": float(self.wall_ms),
        }


def _validate_single_url(raw: str, *, allow_local_fixtures: bool) -> str:
    if not isinstance(raw, str) or not raw or len(raw) > 200 or any(ch.isspace() for ch in raw):
        raise ValueError(f"Invalid approved URL: {raw!r}")
    parts = urlsplit(raw)
    if parts.username or parts.password or parts.query or parts.fragment or not parts.hostname:
        raise ValueError(f"Approved URL must not contain credentials/query/fragment and must have a host: {raw!r}")
    host = parts.hostname.lower()
    is_local = host in {"127.0.0.1", "localhost"}
    if is_local:
        if not allow_local_fixtures or parts.scheme not in {"http", "https"}:
            raise ValueError(f"Local URL requires explicit allow_local_fixtures=True: {raw!r}")
    else:
        if parts.scheme != "https" or parts.port not in (None, 443) or _blocked_url(raw):
            raise ValueError(f"Approved public URL must be exact public HTTPS: {raw!r}")
    return raw


def _validate_approved_urls(urls: Iterable[str], *, allow_local_fixtures: bool) -> frozenset[str]:
    validated: set[str] = set()
    for raw in urls:
        validated.add(_validate_single_url(raw, allow_local_fixtures=allow_local_fixtures))
    if not validated:
        raise ValueError("approved_urls must contain at least one explicitly approved URL")
    return frozenset(validated)


def _start_url_policy_failure(start_url: str, *, allow_local_fixtures: bool) -> str | None:
    """Validate ``start_url`` under local request-scoped discovery policy before classification."""
    if not isinstance(start_url, str) or not start_url.strip() or len(start_url) > 200 or any(ch.isspace() for ch in start_url):
        return "unsafe_request"
    parts = urlsplit(start_url)
    if parts.username or parts.password or parts.query or parts.fragment or not parts.hostname:
        return "unsafe_request"
    host = parts.hostname.lower()
    is_local = host in {"127.0.0.1", "localhost"}
    if is_local:
        if not allow_local_fixtures or parts.scheme not in {"http", "https"}:
            return "unapproved_url"
        return None
    if parts.scheme != "https" or parts.port not in (None, 443):
        return "unapproved_url"
    if _blocked_url(start_url):
        return "unsafe_request"
    return None


def _windows_current_user_sid() -> str:
    """Return the SID string (e.g. ``S-1-5-21-...``) of the current Windows process user."""
    import ctypes
    import ctypes.wintypes as wt

    advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

    class _SidAndAttributes(ctypes.Structure):
        _fields_ = [("Sid", ctypes.c_void_p), ("Attributes", wt.DWORD)]

    class _TokenUser(ctypes.Structure):
        _fields_ = [("User", _SidAndAttributes)]

    get_current_process = kernel32.GetCurrentProcess
    get_current_process.restype = wt.HANDLE
    close_handle = kernel32.CloseHandle
    close_handle.argtypes = [wt.HANDLE]
    close_handle.restype = wt.BOOL
    local_free = kernel32.LocalFree
    local_free.argtypes = [ctypes.c_void_p]
    local_free.restype = ctypes.c_void_p

    open_process_token = advapi32.OpenProcessToken
    open_process_token.argtypes = [wt.HANDLE, wt.DWORD, ctypes.POINTER(wt.HANDLE)]
    open_process_token.restype = wt.BOOL
    get_token_info = advapi32.GetTokenInformation
    get_token_info.argtypes = [wt.HANDLE, wt.DWORD, ctypes.c_void_p, wt.DWORD, ctypes.POINTER(wt.DWORD)]
    get_token_info.restype = wt.BOOL
    convert_sid = advapi32.ConvertSidToStringSidW
    convert_sid.argtypes = [ctypes.c_void_p, ctypes.POINTER(wt.LPWSTR)]
    convert_sid.restype = wt.BOOL

    tok = wt.HANDLE()
    if not open_process_token(get_current_process(), 0x0008, ctypes.byref(tok)):
        raise PermissionError("Failed to query current Windows process token")
    try:
        needed = wt.DWORD(0)
        get_token_info(tok, 1, None, 0, ctypes.byref(needed))
        if not needed.value:
            raise PermissionError("Failed to size current Windows user token")
        buf = ctypes.create_string_buffer(needed.value)
        if not get_token_info(tok, 1, buf, needed.value, ctypes.byref(needed)):
            raise PermissionError("Failed to read current Windows user SID")
        token_user = ctypes.cast(buf, ctypes.POINTER(_TokenUser)).contents
        sid_ptr = wt.LPWSTR()
        if not convert_sid(token_user.User.Sid, ctypes.byref(sid_ptr)) or not sid_ptr.value:
            raise PermissionError("Failed to format current Windows user SID")
        try:
            return sid_ptr.value
        finally:
            local_free(sid_ptr)
    finally:
        close_handle(tok)


def _windows_set_private_acl(path: Path, user_sid: str) -> None:
    """Apply a protected owner-only DACL ``D:P(A;;FA;;;<user_sid>)`` on Windows."""
    import ctypes
    import ctypes.wintypes as wt

    advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

    convert_sddl = advapi32.ConvertStringSecurityDescriptorToSecurityDescriptorW
    convert_sddl.argtypes = [wt.LPCWSTR, wt.DWORD, ctypes.POINTER(ctypes.c_void_p), ctypes.POINTER(wt.ULONG)]
    convert_sddl.restype = wt.BOOL
    set_file_sec = advapi32.SetFileSecurityW
    set_file_sec.argtypes = [wt.LPCWSTR, wt.DWORD, ctypes.c_void_p]
    set_file_sec.restype = wt.BOOL
    local_free = kernel32.LocalFree
    local_free.argtypes = [ctypes.c_void_p]
    local_free.restype = ctypes.c_void_p

    sd = ctypes.c_void_p()
    sddl = f"D:P(A;;FA;;;{user_sid})"
    if not convert_sddl(sddl, 1, ctypes.byref(sd), None):
        raise PermissionError(f"Failed to construct private Windows security descriptor for {path}")
    try:
        # DACL_SECURITY_INFORMATION = 0x00000004 (D:P sets SE_DACL_PROTECTED and strips inherited ACEs).
        if not set_file_sec(str(path), 0x00000004, sd):
            raise PermissionError(f"Failed to apply private Windows ACL to {path}")
    finally:
        local_free(sd)


def _windows_verify_private_acl(path: Path, user_sid: str) -> None:
    """Verify ``path`` is owned by ``user_sid`` with a protected DACL granting access only to ``user_sid``."""
    import ctypes
    import ctypes.wintypes as wt

    advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

    get_named_sec = advapi32.GetNamedSecurityInfoW
    get_named_sec.argtypes = [
        wt.LPCWSTR, wt.DWORD, wt.DWORD,
        ctypes.POINTER(ctypes.c_void_p), ctypes.POINTER(ctypes.c_void_p),
        ctypes.POINTER(ctypes.c_void_p), ctypes.POINTER(ctypes.c_void_p),
        ctypes.POINTER(ctypes.c_void_p),
    ]
    get_named_sec.restype = wt.DWORD
    convert_sid = advapi32.ConvertSidToStringSidW
    convert_sid.argtypes = [ctypes.c_void_p, ctypes.POINTER(wt.LPWSTR)]
    convert_sid.restype = wt.BOOL
    sd_to_sddl = advapi32.ConvertSecurityDescriptorToStringSecurityDescriptorW
    sd_to_sddl.argtypes = [
        ctypes.c_void_p, wt.DWORD, wt.DWORD,
        ctypes.POINTER(wt.LPWSTR), ctypes.POINTER(wt.ULONG),
    ]
    sd_to_sddl.restype = wt.BOOL
    local_free = kernel32.LocalFree
    local_free.argtypes = [ctypes.c_void_p]
    local_free.restype = ctypes.c_void_p

    owner_sid_ptr = ctypes.c_void_p()
    sd = ctypes.c_void_p()
    # SE_FILE_OBJECT=1, OWNER_SECURITY_INFORMATION|DACL_SECURITY_INFORMATION=0x5
    err = get_named_sec(
        str(path), 1, 0x00000005,
        ctypes.byref(owner_sid_ptr), None, None, None, ctypes.byref(sd),
    )
    if err != 0:
        raise PermissionError(f"Unable to inspect Windows ACL for {path} (error={err})")
    try:
        sid_str_ptr = wt.LPWSTR()
        if not convert_sid(owner_sid_ptr, ctypes.byref(sid_str_ptr)) or not sid_str_ptr.value:
            raise PermissionError(f"Unable to resolve owner SID for {path}")
        try:
            owner_sid = sid_str_ptr.value
        finally:
            local_free(sid_str_ptr)
        if owner_sid != user_sid:
            raise PermissionError(f"Token file {path} is not owned by the current user")

        sddl_ptr = wt.LPWSTR()
        if not sd_to_sddl(sd, 1, 0x00000004, ctypes.byref(sddl_ptr), None) or not sddl_ptr.value:
            raise PermissionError(f"Unable to read DACL SDDL for {path}")
        try:
            dacl_sddl = sddl_ptr.value
        finally:
            local_free(sddl_ptr)
    finally:
        local_free(sd)

    if not dacl_sddl.startswith("D:"):
        raise PermissionError(f"Token file {path} has missing DACL")
    body = dacl_sddl[2:]
    sacl_idx = body.find("S:")
    if sacl_idx != -1:
        body = body[:sacl_idx]
    m = _SDDL_DACL_RE.match(body)
    if not m or "P" not in m.group(1):
        raise PermissionError(f"Token file {path} must have a protected (non-inherited) private DACL")
    ace_blob = m.group(2)
    aces = _SDDL_ACE_RE.findall(ace_blob)
    if not aces or "".join(f"({a})" for a in aces) != ace_blob:
        raise PermissionError(f"Token file {path} has unexpected DACL entries")
    for ace in aces:
        parts = ace.split(";")
        if len(parts) != 6 or parts[0] != "A" or parts[5] != user_sid:
            raise PermissionError(f"Token file {path} grants access beyond the current user")


def _check_existing_token_file(token_file: Path) -> str:
    """Validate that an existing token file is a regular private file and return its token."""
    st = os.lstat(token_file)
    if stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode):
        raise PermissionError(f"Token file {token_file} must be a regular file, not a symlink")
    if (getattr(st, "st_file_attributes", 0) & _FILE_ATTRIBUTE_REPARSE_POINT) != 0:
        raise PermissionError(f"Token file {token_file} must not be a reparse point")

    if os.name == "nt":
        user_sid = _windows_current_user_sid()
        _windows_verify_private_acl(token_file, user_sid)
        raw_text = token_file.read_text(encoding="utf-8")
    else:
        flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
        fd = os.open(token_file, flags)
        try:
            fst = os.fstat(fd)
            if not stat.S_ISREG(fst.st_mode):
                raise PermissionError(f"Token file {token_file} must be a regular file")
            if hasattr(os, "geteuid") and fst.st_uid != os.geteuid():
                raise PermissionError(f"Token file {token_file} is not owned by the current user")
            if (stat.S_IMODE(fst.st_mode) & 0o077) != 0:
                raise PermissionError(f"Token file {token_file} permissions are too permissive (require 0600)")
            with os.fdopen(fd, "r", encoding="utf-8") as fh:
                fd = -1
                raw_text = fh.read()
        finally:
            if fd != -1:
                os.close(fd)

    token = raw_text.strip()
    if len(token) < 32 or not token.isascii() or any(ch.isspace() for ch in token):
        raise ValueError(f"Corrupt or invalid bearer token in {token_file}")
    return token


def _ensure_regular_state_dir(state_dir: Path) -> None:
    """Ensure ``state_dir`` is a regular directory (never a symlink or Windows reparse point)."""
    try:
        st = os.lstat(state_dir)
    except FileNotFoundError:
        state_dir.mkdir(parents=True, exist_ok=True)
        if os.name != "nt":
            os.chmod(state_dir, 0o700)
        st = os.lstat(state_dir)
    if (
        stat.S_ISLNK(st.st_mode)
        or not stat.S_ISDIR(st.st_mode)
        or (getattr(st, "st_file_attributes", 0) & _FILE_ATTRIBUTE_REPARSE_POINT) != 0
    ):
        raise PermissionError(
            f"State directory {state_dir} must be a regular directory, not a symlink or reparse point"
        )


def _load_or_create_local_token(state_dir: Path) -> str:
    """Maintain a stable private local bearer token per state directory for cross-session reuse.

    Enforces private permissions before any secret bytes are written and validates existing
    file permissions (POSIX 0600 owner-only; Windows protected owner-only DACL) on every load.
    """
    _ensure_regular_state_dir(state_dir)
    token_file = state_dir / ".tenant_token"

    try:
        os.lstat(token_file)
    except FileNotFoundError:
        pass
    else:
        return _check_existing_token_file(token_file)

    token = secrets.token_urlsafe(32)
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(token_file, flags, 0o600)
    except FileExistsError:
        return _check_existing_token_file(token_file)

    written_ok = False
    try:
        if os.name == "nt":
            user_sid = _windows_current_user_sid()
            _windows_set_private_acl(token_file, user_sid)
            _windows_verify_private_acl(token_file, user_sid)
        else:
            if hasattr(os, "fchmod"):
                os.fchmod(fd, 0o600)
            else:
                os.chmod(token_file, 0o600)
            fst = os.fstat(fd)
            if (stat.S_IMODE(fst.st_mode) & 0o077) != 0:
                raise PermissionError(f"Failed to enforce private 0600 permissions on {token_file}")
        os.write(fd, (token + "\n").encode("ascii"))
        written_ok = True
    finally:
        os.close(fd)
        if not written_ok:
            try:
                token_file.unlink()
            except OSError:
                pass
    return token


def _extract_fallback_answer(raw: Any) -> tuple[str, str | None]:
    """Extract transient status/answer from a caller fallback without trusting arbitrary strings."""
    if isinstance(raw, dict):
        raw_status = raw.get("status")
        status = raw_status if isinstance(raw_status, str) and raw_status in {"unsure", "error"} else "fallback"
        ans = raw.get("answer")
        if isinstance(ans, str) and ans.strip():
            return status, ans
        return status, None
    if isinstance(raw, str) and raw.strip():
        return "fallback", raw.strip()
    return "fallback", None


class CompassFirst:
    """Explicitly opted-in local Compass-first session owning the authenticated loopback MCP lifecycle.

    Default ``native_lookup_opt_in=False`` keeps native execution and learning completely
    off until the caller opts in explicitly.
    """

    def __init__(
        self,
        *,
        approved_urls: Iterable[str] | None = None,
        native_lookup_opt_in: bool = False,
        choose: Chooser | None = None,
        browse: Callable[[str, str], Awaitable[Any]] | None = None,
        state_dir: str | Path | None = None,
        tenant_key: str | None = None,
        native_timeout_s: float = 30.0,
        explore_budget_s: float = 5.0,
        allow_local_fixtures: bool = False,
    ) -> None:
        self.approved_urls: frozenset[str] | None = (
            _validate_approved_urls(approved_urls, allow_local_fixtures=allow_local_fixtures)
            if approved_urls is not None
            else None
        )
        self.native_lookup_opt_in = bool(native_lookup_opt_in)
        self.choose = choose
        self.browse = browse
        self.state_dir = Path(state_dir) if state_dir is not None else None
        if tenant_key is not None:
            if len(tenant_key) < 32 or not tenant_key.isascii() or any(ch.isspace() for ch in tenant_key):
                raise ValueError("tenant_key must be at least 32 ASCII non-whitespace characters")
        self._tenant_key = tenant_key
        if not (0.5 <= float(native_timeout_s) <= 300.0):
            raise ValueError("native_timeout_s must be between 0.5 and 300.0 seconds")
        self.native_timeout_s = float(native_timeout_s)
        if not (0.5 <= float(explore_budget_s) <= 30.0):
            raise ValueError("explore_budget_s must be between 0.5 and 30.0 seconds")
        self.explore_budget_s = min(float(explore_budget_s), self.native_timeout_s)
        self.allow_local_fixtures = bool(allow_local_fixtures)

        self._sync_stack: ExitStack | None = None
        self._async_stack: AsyncExitStack | None = None
        self._compass: Compass | None = None
        self._entered = False
        self.setup_ms: float = 0.0

    async def __aenter__(self) -> CompassFirst:
        if self._entered:
            raise RuntimeError("CompassFirst session is already active")
        self._entered = True
        self.setup_ms = 0.0
        if not self.native_lookup_opt_in:
            # Default-off: do not start MCP server or open stores when native lookup is disabled.
            return self

        t0 = time.monotonic()
        # Lazy imports keep `from atlas.compass import CompassFirst` independent of hosted MCP extras.
        import httpx2
        from mcp import Client
        from mcp.client.streamable_http import streamable_http_client

        from .layout_store import LayoutStore
        from .memory_store import MemoryStore
        from .private_traces import PrivateTraces
        from .verified_e2e import serving
        from .verified_mcp import VerifiedTools, build_verified_app, tenant_id

        sync_stack = ExitStack()
        async_stack = AsyncExitStack()
        try:
            if self._tenant_key is not None:
                token = self._tenant_key
            elif self.state_dir is not None:
                token = _load_or_create_local_token(self.state_dir)
            else:
                token = secrets.token_urlsafe(32)
            owner = tenant_id(token)

            if self.state_dir is not None:
                _ensure_regular_state_dir(self.state_dir)
                layouts = LayoutStore(str(self.state_dir / "layouts.sqlite"), owner)
                receipts_store = MemoryStore(self.state_dir / "receipts.sqlite")
            else:
                layouts = LayoutStore(":memory:", owner)
                receipts_store = MemoryStore(":memory:")
            sync_stack.callback(layouts.close)
            traces = PrivateTraces(owner, local=receipts_store)
            sync_stack.callback(traces.close)

            tools = VerifiedTools(
                layouts,
                traces,
                urls=self.approved_urls if self.approved_urls is not None else frozenset(),
                allow_local=self.allow_local_fixtures,
                learn_journeys=True,
                native_lookup_opt_in=True,
                organic_discovery=(self.approved_urls is None),
                autonomous_lookup=(self.choose is None),
                explore_budget_s=self.explore_budget_s,
            )
            app = build_verified_app({owner: tools})
            mcp_url = sync_stack.enter_context(serving(app))
            http_client = await async_stack.enter_async_context(
                httpx2.AsyncClient(
                    headers={"Authorization": f"Bearer {token}"},
                    timeout=max(30.0, self.native_timeout_s + 15.0),
                )
            )
            mcp_client = await async_stack.enter_async_context(
                Client(streamable_http_client(mcp_url, http_client=http_client), cache=None)
            )
            self._compass = Compass(
                mcp_client,
                choose=self.choose,
                browse=None,  # CompassFirst owns fallback invocation & attribution exclusively.
                timeout_s=self.native_timeout_s,
                native_lookup_opt_in=True,
            )
            self._sync_stack = sync_stack
            self._async_stack = async_stack
            self.setup_ms = round((time.monotonic() - t0) * 1000.0, 2)
            return self
        except BaseException:
            await async_stack.aclose()
            sync_stack.close()
            self._entered = False
            raise

    async def __aexit__(self, exc_type, exc, tb) -> None:
        self._compass = None
        try:
            if self._async_stack is not None:
                await self._async_stack.aclose()
        finally:
            self._async_stack = None
            if self._sync_stack is not None:
                self._sync_stack.close()
                self._sync_stack = None
            self._entered = False

    async def _invoke_fallback(
        self,
        *,
        task: str,
        start_url: str,
        native_outcome: str,
        reason: str,
        chooser_calls: int = 0,
        chooser_ms: float = 0.0,
        mcp_calls: int = 0,
        native_ms: float = 0.0,
        started: float,
    ) -> CompassFirstResult:
        if self.browse is None:
            return CompassFirstResult(
                native_outcome=native_outcome,
                reason=reason,
                completion_source="none",
                status="unsure",
                answer=None,
                evidence=None,
                fallback_result=None,
                reused_method=False,
                reused_answer=False,
                chooser_calls=chooser_calls,
                chooser_ms=chooser_ms,
                mcp_calls=mcp_calls,
                fallback_calls=0,
                native_ms=native_ms,
                fallback_ms=0.0,
                wall_ms=round((time.monotonic() - started) * 1000.0, 2),
            )
        fb0 = time.monotonic()
        raw_fb = await self.browse(task, start_url)
        fb_ms = round((time.monotonic() - fb0) * 1000.0, 2)
        fb_status, fb_answer = _extract_fallback_answer(raw_fb)
        # Never allow a fallback payload to upgrade native_outcome or forge native evidence.
        return CompassFirstResult(
            native_outcome=native_outcome,
            reason=reason,
            completion_source="browser_use",
            status=fb_status,
            answer=fb_answer,
            evidence=None,
            fallback_result=raw_fb,
            reused_method=False,
            reused_answer=False,
            chooser_calls=chooser_calls,
            chooser_ms=chooser_ms,
            mcp_calls=mcp_calls,
            fallback_calls=1,
            native_ms=native_ms,
            fallback_ms=fb_ms,
            wall_ms=round((time.monotonic() - started) * 1000.0, 2),
        )

    async def run(self, task: str, start_url: str) -> CompassFirstResult:
        """Run one read-only Compass-first request with explicit native/fallback attribution."""
        if not self._entered:
            raise RuntimeError("Use `async with CompassFirst(...) as compass:` before calling run()")
        started = time.monotonic()

        if self.approved_urls is None:
            start_err = _start_url_policy_failure(start_url, allow_local_fixtures=self.allow_local_fixtures)
            if start_err is not None:
                return CompassFirstResult(
                    native_outcome="not_eligible_or_disabled",
                    reason=start_err,
                    completion_source="none",
                    status="unsure",
                    wall_ms=round((time.monotonic() - started) * 1000.0, 2),
                )

        cls = classify_lookup_request(
            task,
            start_url,
            native_lookup_opt_in=self.native_lookup_opt_in,
            approved_urls=self.approved_urls,
        )
        if not cls.eligible:
            if cls.reason in _FAIL_CLOSED_REASONS:
                # Never route around safety, approval, URL-mismatch, or volatility restrictions.
                return CompassFirstResult(
                    native_outcome="not_eligible_or_disabled",
                    reason=cls.reason,
                    completion_source="none",
                    status="unsure",
                    wall_ms=round((time.monotonic() - started) * 1000.0, 2),
                )
            # Safe disabled or unsupported requests may use caller-owned ordinary browsing if configured.
            return await self._invoke_fallback(
                task=task,
                start_url=start_url,
                native_outcome="not_eligible_or_disabled",
                reason=cls.reason,
                started=started,
            )

        assert self._compass is not None
        attempt = await self._compass.attempt_native(task, start_url, classification=cls)
        if attempt.native_outcome == "verified_native_success" and attempt.result is not None:
            res = attempt.result
            return CompassFirstResult(
                native_outcome="verified_native_success",
                reason="verified",
                completion_source="native",
                status="answer",
                answer=str(res["answer"]),
                evidence=dict(res["evidence"]),
                fallback_result=None,
                reused_method=bool(res["reused_method"]),
                reused_answer=bool(res["reused_answer"]),
                chooser_calls=attempt.chooser_calls,
                chooser_ms=attempt.chooser_ms,
                mcp_calls=attempt.mcp_calls,
                fallback_calls=0,
                native_ms=attempt.native_ms,
                fallback_ms=0.0,
                wall_ms=round((time.monotonic() - started) * 1000.0, 2),
            )

        if attempt.native_outcome == "not_eligible_or_disabled" and attempt.reason in _FAIL_CLOSED_REASONS:
            return CompassFirstResult(
                native_outcome="not_eligible_or_disabled",
                reason=attempt.reason,
                completion_source="none",
                status="unsure",
                answer=None,
                evidence=None,
                fallback_result=None,
                reused_method=False,
                reused_answer=False,
                chooser_calls=attempt.chooser_calls,
                chooser_ms=attempt.chooser_ms,
                mcp_calls=attempt.mcp_calls,
                fallback_calls=0,
                native_ms=attempt.native_ms,
                fallback_ms=0.0,
                wall_ms=round((time.monotonic() - started) * 1000.0, 2),
            )

        return await self._invoke_fallback(
            task=task,
            start_url=start_url,
            native_outcome="native_attempted_abstained",
            reason=attempt.reason,
            chooser_calls=attempt.chooser_calls,
            chooser_ms=attempt.chooser_ms,
            mcp_calls=attempt.mcp_calls,
            native_ms=attempt.native_ms,
            started=started,
        )
