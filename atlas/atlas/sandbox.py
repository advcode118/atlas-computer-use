"""Process, filesystem and Python-runtime sandbox primitives for untrusted Atlas scripts."""
from __future__ import annotations

import contextlib
import ctypes
import os
import shutil
import sys
import tempfile
import threading
from pathlib import Path

_SECRET_ENV_EXACT = {
    "OPENAI_API_KEY", "ANTHROPIC_API_KEY", "ATLAS_OPENAI_KEY_FILE", "ATLAS_ANTHROPIC_KEY_FILE", "ATLAS_STORAGE_STATE",
    "GITHUB_TOKEN", "GH_TOKEN", "SPIDER_SESSION_KEY", "CLAUDE_API_KEY", "CLAUDE_CODE_OAUTH_TOKEN",
}
_SECRET_ENV_PREFIXES = ("AWS_", "CLAUDE_")
_ATLAS_EXECUTION_ENV = {
    "ATLAS_SIMULATE", "ATLAS_BLOCK_MEDIA", "ATLAS_CONTACT", "ATLAS_COMMIT_GUARD",
    "ATLAS_DOWNLOAD_EGRESS_NETS", "ATLAS_ACTION_TIMEOUT_MS", "ATLAS_EFFECT_CLASS", "ATLAS_COMMIT_APPROVED",
    "ATLAS_PARAMS", "ATLAS_ALLOWED_HOST", "ATLAS_START_URL", "ATLAS_WORKER", "ATLAS_WORKERS",
    "ATLAS_INFRA_RESTARTS", "ATLAS_SANDBOX", "ATLAS_SANDBOX_BACKEND", "ATLAS_SANDBOX_MAX_MEM_MB",
    "ATLAS_SANDBOX_MAX_PROCESSES", "ATLAS_SANDBOX_PROXY_URL", "ATLAS_SANDBOX_PROXY_PORT",
    "ATLAS_WORKER_SCRATCH",
}
_SECRET_DIRS = {".cu-optimisation", ".ssh", ".aws", ".gnupg"}


def sandbox_enabled() -> bool:
    return os.environ.get("ATLAS_SANDBOX", "1") != "0"


def make_sandbox_enabled_latch():
    enabled = os.environ.get("ATLAS_SANDBOX", "1") != "0"

    def latched() -> bool:
        return enabled

    return latched


def requested_backend() -> str:
    value = (os.environ.get("ATLAS_SANDBOX_BACKEND") or "auto").strip().lower()
    return value if value in {"auto", "process", "docker", "bwrap"} else "auto"


def sandbox_capabilities() -> dict:
    return {
        "enabled": sandbox_enabled(),
        "platform": sys.platform,
        "requested_backend": requested_backend(),
        "active_backend": "process",
        "windows_job_objects": sys.platform == "win32",
        "posix_rlimits": os.name == "posix",
        "bwrap": shutil.which("bwrap"),
        "docker": shutil.which("docker"),
    }


def _secret_env_key(key: str) -> bool:
    upper = key.upper()
    return (upper in _SECRET_ENV_EXACT or upper.startswith(_SECRET_ENV_PREFIXES)
            or upper.endswith(("_API_KEY", "_SECRET", "_TOKEN", "_PASSWORD", "_KEY_FILE", "_KEYFILE")))


def _case_insensitive_get(source: dict, key: str) -> str | None:
    if key in source:
        return source[key]
    if sys.platform == "win32":
        upper = key.upper()
        for existing, value in source.items():
            if existing.upper() == upper:
                return value
    return None


def scrub_worker_env(source: dict | None = None, scratch_dir: str | os.PathLike | None = None,
                     extra: dict | None = None) -> dict[str, str]:
    """Build the minimal worker process environment; credentials are never copied."""
    source = dict(os.environ if source is None else source)
    root = Path(scratch_dir or tempfile.gettempdir()).resolve()
    tmp = root / "tmp"
    home = root / "home"
    cache = root / "cache"
    for directory in (tmp, home, cache):
        directory.mkdir(parents=True, exist_ok=True)

    env: dict[str, str] = {}
    essentials = ["PATH", "PYTHONIOENCODING", "PLAYWRIGHT_BROWSERS_PATH"]
    if sys.platform == "win32":
        essentials += ["SYSTEMROOT", "WINDIR", "SYSTEMDRIVE", "COMSPEC", "PATHEXT", "OS",
                       "PROCESSOR_ARCHITECTURE", "NUMBER_OF_PROCESSORS", "USERPROFILE", "APPDATA", "LOCALAPPDATA"]
    else:
        essentials += ["HOME", "LANG", "LC_ALL", "LC_CTYPE", "TZ", "XDG_CACHE_HOME"]
    for key in essentials:
        value = _case_insensitive_get(source, key)
        if value:
            env[key] = value
    env.setdefault("PATH", os.defpath)
    env["PYTHONIOENCODING"] = env.get("PYTHONIOENCODING") or "utf-8"
    env["TEMP"] = str(tmp)
    env["TMP"] = str(tmp)
    env["TMPDIR"] = str(tmp)
    if sys.platform.startswith("linux") and "PLAYWRIGHT_BROWSERS_PATH" not in env:
        # Playwright finds its browsers under the user cache, which is redirected to the empty scratch dir below.
        user_cache = env.get("XDG_CACHE_HOME") or (env.get("HOME") and os.path.join(env["HOME"], ".cache"))
        if user_cache:
            env["PLAYWRIGHT_BROWSERS_PATH"] = os.path.join(user_cache, "ms-playwright")
    if sys.platform != "win32":
        env.setdefault("HOME", str(home))
        env.setdefault("XDG_CACHE_HOME", str(cache))

    for key in sorted(_ATLAS_EXECUTION_ENV):
        value = source.get(key)
        if value is not None and not _secret_env_key(key):
            env[key] = str(value)
    for key, value in (extra or {}).items():
        if value is None or _secret_env_key(key):
            continue
        env[key] = str(value)
    return env


def _int_env(name: str, default: int) -> int:
    try:
        return max(1, int(os.environ.get(name) or default))
    except (TypeError, ValueError):
        return default


class SandboxError(RuntimeError):
    pass


if sys.platform == "win32":
    _DWORD = ctypes.c_ulong
    _SIZE_T = ctypes.c_size_t
    _LARGE_INTEGER = ctypes.c_longlong
    _HANDLE = ctypes.c_void_p

    class _JOBOBJECT_BASIC_LIMIT_INFORMATION(ctypes.Structure):
        _fields_ = [
            ("PerProcessUserTimeLimit", _LARGE_INTEGER),
            ("PerJobUserTimeLimit", _LARGE_INTEGER),
            ("LimitFlags", _DWORD),
            ("MinimumWorkingSetSize", _SIZE_T),
            ("MaximumWorkingSetSize", _SIZE_T),
            ("ActiveProcessLimit", _DWORD),
            ("Affinity", _SIZE_T),
            ("PriorityClass", _DWORD),
            ("SchedulingClass", _DWORD),
        ]

    class _IO_COUNTERS(ctypes.Structure):
        _fields_ = [(name, ctypes.c_ulonglong) for name in
                    ("ReadOperationCount", "WriteOperationCount", "OtherOperationCount",
                     "ReadTransferCount", "WriteTransferCount", "OtherTransferCount")]

    class _JOBOBJECT_EXTENDED_LIMIT_INFORMATION(ctypes.Structure):
        _fields_ = [
            ("BasicLimitInformation", _JOBOBJECT_BASIC_LIMIT_INFORMATION),
            ("IoInfo", _IO_COUNTERS),
            ("ProcessMemoryLimit", _SIZE_T),
            ("JobMemoryLimit", _SIZE_T),
            ("PeakProcessMemoryUsed", _SIZE_T),
            ("PeakJobMemoryUsed", _SIZE_T),
        ]

    class _JOBOBJECT_BASIC_UI_RESTRICTIONS(ctypes.Structure):
        _fields_ = [("UIRestrictionsClass", _DWORD)]


class WindowsJobObject:
    JOB_OBJECT_LIMIT_ACTIVE_PROCESS = 0x00000008
    JOB_OBJECT_LIMIT_JOB_MEMORY = 0x00000200
    JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x00002000
    JOB_OBJECT_UILIMIT_READCLIPBOARD = 0x00000002
    JOB_OBJECT_UILIMIT_WRITECLIPBOARD = 0x00000004
    JOB_OBJECT_UILIMIT_SYSTEMPARAMETERS = 0x00000008
    JOB_OBJECT_UILIMIT_GLOBALATOMS = 0x00000020
    JOB_OBJECT_UILIMIT_DESKTOP = 0x00000040
    JOB_OBJECT_UILIMIT_EXITWINDOWS = 0x00000080
    _JOB_OBJECT_EXTENDED_LIMIT_INFORMATION = 9
    _JOB_OBJECT_BASIC_UI_RESTRICTIONS = 4
    _PROCESS_SET_QUOTA = 0x0100
    _PROCESS_TERMINATE = 0x0001

    def __init__(self, max_mem_mb: int | None = None, max_processes: int | None = None):
        if sys.platform != "win32":
            raise SandboxError("Windows Job Objects require win32")
        self._kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        self._kernel32.CreateJobObjectW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p]
        self._kernel32.CreateJobObjectW.restype = ctypes.c_void_p
        self._kernel32.SetInformationJobObject.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p, ctypes.c_ulong]
        self._kernel32.SetInformationJobObject.restype = ctypes.c_int
        self._kernel32.AssignProcessToJobObject.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
        self._kernel32.AssignProcessToJobObject.restype = ctypes.c_int
        self._kernel32.OpenProcess.argtypes = [ctypes.c_ulong, ctypes.c_int, ctypes.c_ulong]
        self._kernel32.OpenProcess.restype = ctypes.c_void_p
        self._kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
        self._kernel32.CloseHandle.restype = ctypes.c_int
        self._handle = self._kernel32.CreateJobObjectW(None, None)
        if not self._handle:
            raise SandboxError(f"CreateJobObjectW failed: {ctypes.get_last_error()}")
        try:
            self._configure(max_mem_mb or 2048, max_processes or 64)
        except Exception:
            self.close()
            raise

    def _check(self, ok: int, what: str) -> None:
        if not ok:
            err = ctypes.get_last_error()
            raise SandboxError(f"{what} failed: Windows error {err}")

    def _configure(self, max_mem_mb: int, max_processes: int) -> None:
        info = _JOBOBJECT_EXTENDED_LIMIT_INFORMATION()
        info.BasicLimitInformation.LimitFlags = (self.JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
                                                 | self.JOB_OBJECT_LIMIT_JOB_MEMORY
                                                 | self.JOB_OBJECT_LIMIT_ACTIVE_PROCESS)
        info.BasicLimitInformation.ActiveProcessLimit = int(max_processes)
        info.JobMemoryLimit = int(max_mem_mb) * 1024 * 1024
        self._check(self._kernel32.SetInformationJobObject(
            self._handle, self._JOB_OBJECT_EXTENDED_LIMIT_INFORMATION,
            ctypes.byref(info), ctypes.sizeof(info)), "SetInformationJobObject(extended limits)")
        ui = _JOBOBJECT_BASIC_UI_RESTRICTIONS()
        ui.UIRestrictionsClass = (self.JOB_OBJECT_UILIMIT_READCLIPBOARD
                                  | self.JOB_OBJECT_UILIMIT_WRITECLIPBOARD
                                  | self.JOB_OBJECT_UILIMIT_DESKTOP
                                  | self.JOB_OBJECT_UILIMIT_SYSTEMPARAMETERS
                                  | self.JOB_OBJECT_UILIMIT_EXITWINDOWS
                                  | self.JOB_OBJECT_UILIMIT_GLOBALATOMS)
        self._check(self._kernel32.SetInformationJobObject(
            self._handle, self._JOB_OBJECT_BASIC_UI_RESTRICTIONS,
            ctypes.byref(ui), ctypes.sizeof(ui)), "SetInformationJobObject(UI restrictions)")

    def assign_pid(self, pid: int) -> None:
        process = self._kernel32.OpenProcess(self._PROCESS_SET_QUOTA | self._PROCESS_TERMINATE, False, int(pid))
        if not process:
            raise SandboxError(f"OpenProcess({pid}) failed: Windows error {ctypes.get_last_error()}")
        try:
            self._check(self._kernel32.AssignProcessToJobObject(self._handle, process), "AssignProcessToJobObject")
        finally:
            self._kernel32.CloseHandle(process)

    def close(self) -> None:
        handle = getattr(self, "_handle", None)
        if handle:
            self._handle = None
            self._kernel32.CloseHandle(handle)

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.close()

    def __del__(self):
        with contextlib.suppress(Exception):
            self.close()


def create_windows_job(max_mem_mb: int | None = None, max_processes: int | None = None) -> WindowsJobObject:
    return WindowsJobObject(max_mem_mb or _int_env("ATLAS_SANDBOX_MAX_MEM_MB", 2048),
                            max_processes or _int_env("ATLAS_SANDBOX_MAX_PROCESSES", 64))


def posix_resource_limits() -> None:
    if os.name != "posix":
        return
    import resource
    with contextlib.suppress(Exception):
        resource.setrlimit(resource.RLIMIT_NOFILE, (256, 256))
    with contextlib.suppress(Exception):
        cpu_seconds = _int_env("ATLAS_SANDBOX_MAX_CPU_SECONDS", 300)
        resource.setrlimit(resource.RLIMIT_CPU, (cpu_seconds, cpu_seconds))
    with contextlib.suppress(Exception):
        os.setsid()


def _make_audit_system():
    state_lock = threading.RLock()
    state = {"depth": 0}
    install_lock = threading.RLock()
    config_lock = threading.RLock()
    config = {
        "scratch": "", "proxy_port": 0, "script_path": "", "read_roots": (),
        "playwright_roots": (), "rt_path": "", "denied_paths": set(), "loopback_origins": set(), "network_origins": set(),
    }
    trusted_ipc_ports: set[int] = set()
    network_allowlist: set[str] = set()
    installed = False

    def depth() -> int:
        with state_lock:
            return int(state["depth"])

    @contextlib.contextmanager
    def guard(script_path: str | os.PathLike | None = None,
              storage_state_path: str | os.PathLike | None = None):
        with state_lock:
            outermost = state["depth"] == 0
        if outermost:
            with config_lock:
                config["script_path"] = canonical(str(script_path)) if script_path else ""
                if storage_state_path:
                    config["denied_paths"].add(canonical(str(storage_state_path)))
        with state_lock:
            state["depth"] += 1
        try:
            yield
        finally:
            with state_lock:
                state["depth"] = max(0, state["depth"] - 1)
                now_outermost = state["depth"] == 0
            if now_outermost:
                with config_lock:
                    config["script_path"] = ""

    def blocked(reason: str) -> None:
        raise PermissionError(f"SANDBOX_BLOCKED: {reason}")

    def path_text(value) -> str:
        if value is None or isinstance(value, int):
            return ""
        try:
            return os.fsdecode(value)
        except (TypeError, ValueError):
            return ""

    def canonical(path: str) -> str:
        try:
            return os.path.normcase(os.path.realpath(path))
        except (OSError, ValueError):
            return os.path.normcase(os.path.abspath(path))

    def canonical_parts(path: str) -> list[str]:
        return [part.lower() for part in canonical(path).replace("\\", "/").split("/") if part not in ("", ".")]

    def sensitive_path(path: str) -> bool:
        if not path:
            return False
        parts = canonical_parts(path)
        if not parts:
            return False
        name = parts[-1]
        denied_dirs = set(_SECRET_DIRS) | {"maps_private"}
        return (any(part in denied_dirs for part in parts)
                or name == ".env" or name.startswith(".env.") or name.endswith(".key")
                or name in {"openai.key", "anthropic.key"})

    def inside_root(path: str, root: str) -> bool:
        try:
            return os.path.commonpath([path, root]) == root
        except (OSError, ValueError):
            return False

    def inside_scratch(path: str) -> bool:
        with config_lock:
            root = config.get("scratch") or ""
        if not root or not path:
            return False
        return inside_root(canonical(path), root)

    def configured_denied(path: str) -> bool:
        if not path:
            return False
        target = canonical(path)
        with config_lock:
            denied = set(config.get("denied_paths") or ())
        return target in denied

    def read_allowed(path: str) -> bool:
        if not path:
            return True
        target = canonical(path)
        if sensitive_path(target) or configured_denied(target):
            return False
        if inside_scratch(target):
            return True
        with config_lock:
            script_path = config.get("script_path") or ""
            roots = tuple(config.get("read_roots") or ())
        if script_path and target == script_path:
            return True
        return any(inside_root(target, root) for root in roots)

    def mutation_allowed(path: str) -> bool:
        if sensitive_path(path) or configured_denied(path):
            return False
        return inside_scratch(path)

    def write_mode(mode, flags) -> bool:
        if isinstance(mode, str):
            return any(ch in mode for ch in "wax+")
        try:
            value = int(flags or 0)
        except (TypeError, ValueError):
            return True
        write_bits = os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC | os.O_APPEND
        return bool(value & write_bits)

    def check_open(args) -> None:
        path = path_text(args[0] if args else None)
        if not path:
            return
        mode = args[1] if len(args) > 1 else None
        flags = args[2] if len(args) > 2 else 0
        if sensitive_path(path) or configured_denied(path):
            blocked(f"sensitive file access: {path}")
        if write_mode(mode, flags):
            if not inside_scratch(path):
                blocked(f"file write outside worker scratch: {path}")
        elif not read_allowed(path):
            blocked(f"file read outside sandbox allowlist: {path}")

    def check_listing(args) -> None:
        path = path_text(args[0] if args else None) or "."
        if sensitive_path(path) or configured_denied(path):
            blocked(f"sensitive directory access: {path}")
        if not read_allowed(path):
            blocked(f"directory read outside sandbox allowlist: {path}")

    def check_chdir(args) -> None:
        path = path_text(args[0] if args else None)
        if path and not inside_scratch(path):
            blocked(f"working directory change outside worker scratch: {path}")

    def check_mutation(args) -> None:
        for value in args:
            path = path_text(value)
            if not path:
                continue
            if not mutation_allowed(path):
                blocked(f"file mutation outside worker scratch or sensitive path: {path}")

    def socket_host_port(address) -> tuple[str, int] | None:
        if not isinstance(address, tuple) or len(address) < 2:
            return None
        host, port = address[0], address[1]
        if isinstance(host, bytes):
            host = host.decode("utf-8", "ignore")
        try:
            return str(host), int(port)
        except (TypeError, ValueError):
            return None

    def loopback_host(host: str) -> bool:
        if host.lower() == "localhost":
            return True
        try:
            import ipaddress
            return ipaddress.ip_address(host.strip("[]")).is_loopback
        except ValueError:
            return False

    def normalized_host(host: object) -> str:
        text = str(host or "").strip().lower().rstrip(".")
        if not text:
            return ""
        if "://" in text:
            try:
                import urllib.parse
                text = urllib.parse.urlsplit(text).hostname or ""
            except ValueError:
                return ""
        elif text.startswith("[") and "]" in text:
            text = text[1:text.index("]")]
        elif text.count(":") == 1:
            maybe_host, maybe_port = text.rsplit(":", 1)
            if maybe_port.isdigit():
                text = maybe_host
        return text.strip("[]") if text.startswith("[") and text.endswith("]") else text

    def host_match(value: str, pattern: str) -> bool:
        return value == pattern or (pattern.startswith("*.") and value.endswith("." + pattern[2:]))

    def host_allowed(host: str) -> bool:
        value = normalized_host(host)
        with config_lock:
            allowed = set(network_allowlist)
        return any(host_match(value, pattern) for pattern in allowed)

    def normalized_origin(value) -> tuple[str, int | None]:
        if isinstance(value, (list, tuple)) and len(value) == 2:
            host = normalized_host(value[0])
            if value[1] in (None, ""):
                return host, None
            try:
                port = int(value[1])
            except (TypeError, ValueError):
                return "", None
            return (host, port) if host and 1 <= port <= 65535 else ("", None)
        text = str(value or "").strip()
        if not text:
            return "", None
        port = None
        if "://" in text:
            try:
                import urllib.parse
                parts = urllib.parse.urlsplit(text)
                text = parts.hostname or ""
                port = parts.port or {"http": 80, "https": 443}.get(parts.scheme.lower())
            except ValueError:
                return "", None
        elif text.count(":") == 1:
            host_text, port_text = text.rsplit(":", 1)
            if port_text.isdigit():
                text, port = host_text, int(port_text)
        host = normalized_host(text)
        return (host, port) if host else ("", None)

    def origin_allowed(host: str, port: int) -> bool:
        value = normalized_host(host)
        with config_lock:
            origins = set(config.get("network_origins") or ())
        return any((origin_port is None or int(origin_port) == int(port)) and host_match(value, pattern)
                   for pattern, origin_port in origins)

    def loopback_origin_allowed(host: str, port: int) -> bool:
        value = normalized_host(host)
        with config_lock:
            origins = set(config.get("loopback_origins") or ())
        return (value, int(port)) in origins

    def trusted_rt_peer_check() -> bool:
        with config_lock:
            rt_path = config.get("rt_path") or ""
        frame = sys._getframe()
        while frame is not None:
            code = frame.f_code
            try:
                filename = canonical(code.co_filename)
            except Exception:  # noqa: BLE001
                filename = ""
            if rt_path and filename == rt_path and code.co_name in {
                "_checked_connection", "_resolve_public", "download_file", "download_url", "_download_confined",
            }:
                return True
            frame = frame.f_back
        return False

    def trusted_playwright_peer_check() -> bool:
        with config_lock:
            roots = tuple(config.get("playwright_roots") or ())
        if not roots:
            return False
        frame = sys._getframe()
        while frame is not None:
            try:
                filename = canonical(frame.f_code.co_filename)
            except Exception:  # noqa: BLE001
                filename = ""
            if filename and any(inside_root(filename, root) for root in roots):
                return True
            frame = frame.f_back
        return False

    def outbound_allowed(host: str, port: int) -> bool:
        if loopback_host(host):
            with config_lock:
                proxy_port = int(config.get("proxy_port") or 0)
            if int(port) == proxy_port:
                return True
            if int(port) in trusted_ipc_ports and trusted_playwright_peer_check():
                return True
            return bool(trusted_rt_peer_check() and loopback_origin_allowed(host, port))
        return bool(origin_allowed(host, port) and trusted_rt_peer_check())

    def check_socket(args) -> None:
        parsed = socket_host_port(args[1] if len(args) > 1 else None)
        if parsed is None:
            if depth() > 0:
                blocked("non-IP socket connect")
            return
        host, port = parsed
        if depth() == 0:
            if loopback_host(host):
                trusted_ipc_ports.add(port)
            return
        if not outbound_allowed(host, port):
            blocked(f"unauthorized network connect to {host}:{port}")

    def check_http_client_connect(args) -> None:
        if len(args) < 3:
            if depth() > 0:
                blocked("unparseable http.client.connect")
            return
        try:
            host, port = str(args[1]), int(args[2])
        except (TypeError, ValueError):
            if depth() > 0:
                blocked("unparseable http.client.connect")
            return
        if depth() > 0 and not outbound_allowed(host, port):
            blocked(f"unauthorized http.client connection to {host}:{port}")

    def check_getaddrinfo(args) -> None:
        if depth() <= 0 or not args:
            return
        host = normalized_host(args[0])
        if not host:
            blocked("unparseable DNS resolution")
        if loopback_host(host) or host_allowed(host) or trusted_rt_peer_check():
            return
        blocked(f"unauthorized DNS resolution for {host}")

    def check_urllib_request(args) -> None:
        if depth() <= 0 or not args:
            return
        try:
            import urllib.parse
            parts = urllib.parse.urlsplit(str(args[0] or ""))
        except (TypeError, ValueError):
            blocked("unparseable urllib.Request")
            return
        host = normalized_host(parts.hostname)
        if parts.scheme.lower() not in {"http", "https"} or not host:
            blocked(f"unsupported urllib.Request target {parts.scheme!r}")
        if not host_allowed(host) and not trusted_rt_peer_check():
            blocked(f"unauthorized urllib.Request host {host}")

    def audit_hook(event: str, args) -> None:
        if event == "socket.connect":
            check_socket(args)
        elif event == "http.client.connect":
            check_http_client_connect(args)
        elif event == "socket.getaddrinfo":
            check_getaddrinfo(args)
        elif event == "urllib.Request":
            check_urllib_request(args)
        if depth() <= 0:
            return
        if event in {"socket.bind", "socket.sendto", "socket.sendmsg"}:
            blocked(f"unauthorized socket operation: {event}")
        if event == "subprocess.Popen" or event == "os.system" or event.startswith("os.spawn") \
                or event.startswith("os.exec") or event in {"os.fork", "os.posix_spawn", "os.popen"}:
            blocked(f"process spawning: {event}")
        if event.startswith("winreg."):
            blocked(f"registry access: {event}")
        if event in {"ctypes.dlopen", "ctypes.dlsym", "ctypes.call_function"}:
            blocked(f"native FFI escape: {event}")
        if event == "open":
            check_open(args)
        elif event in {"os.listdir", "os.scandir"}:
            check_listing(args)
        elif event == "os.chdir":
            check_chdir(args)
        elif event in {"os.remove", "os.unlink", "os.rmdir", "os.mkdir", "os.rename", "os.replace",
                       "os.link", "os.symlink", "os.chmod", "os.chown", "os.truncate"}:
            check_mutation(args)

    def set_network_allowlist(hosts, origins=None) -> None:
        if depth() > 0:
            blocked("sandbox network allowlist reconfiguration from untrusted code")
        if isinstance(hosts, (str, bytes)) or not hasattr(hosts, "__iter__"):
            hosts = [hosts]
        origin_values = list(origins) if origins is not None else list(hosts)
        normalized_origins = {normalized_origin(value) for value in origin_values}
        normalized_origins = {(host, port) for host, port in normalized_origins if host}
        normalized = {host for host, _port in normalized_origins}
        resolved = set(normalized)
        resolved_origins = set(normalized_origins)
        import ipaddress
        import socket
        for host in normalized:
            if host.startswith("*."):
                continue
            try:
                ipaddress.ip_address(host)
                continue
            except ValueError:
                pass
            try:
                infos = socket.getaddrinfo(host, None, type=socket.SOCK_STREAM)
            except OSError:
                continue
            for info in infos:
                with contextlib.suppress(ValueError):
                    ip_text = str(ipaddress.ip_address(str(info[4][0]).split("%")[0]))
                    resolved.add(ip_text)
                    for origin_host, origin_port in normalized_origins:
                        if origin_host == host:
                            resolved_origins.add((ip_text, origin_port))
        with config_lock:
            network_allowlist.clear()
            network_allowlist.update(resolved)
            config["network_origins"] = set(resolved_origins)
            config["loopback_origins"] = {(host, int(port)) for host, port in normalized_origins
                                          if port is not None and loopback_host(host)}

    def add_read_root(roots: list[str], value) -> None:
        if not value:
            return
        try:
            root = canonical(str(value))
        except (OSError, ValueError):
            return
        if root and root not in roots:
            roots.append(root)

    def compute_read_roots() -> tuple[tuple[str, ...], tuple[str, ...]]:
        roots: list[str] = []
        playwright_roots: list[str] = []
        for value in {
            getattr(sys, "prefix", ""), getattr(sys, "base_prefix", ""),
            getattr(sys, "exec_prefix", ""), getattr(sys, "base_exec_prefix", ""),
            str(Path(sys.executable).resolve().parent) if sys.executable else "",
        }:
            add_read_root(roots, value)
        with contextlib.suppress(Exception):
            import sysconfig
            for key in ("stdlib", "platstdlib", "purelib", "platlib"):
                add_read_root(roots, sysconfig.get_paths().get(key))
        with contextlib.suppress(Exception):
            import site
            for value in getattr(site, "getsitepackages", lambda: [])():
                add_read_root(roots, value)
            add_read_root(roots, site.getusersitepackages())
        with contextlib.suppress(Exception):
            import importlib.util
            spec = importlib.util.find_spec("playwright")
            locations = list(getattr(spec, "submodule_search_locations", None) or []) if spec else []
            for value in locations:
                add_read_root(roots, value)
                add_read_root(playwright_roots, value)
            if spec is not None and spec.origin and not locations:
                add_read_root(roots, Path(spec.origin).resolve().parent)
                add_read_root(playwright_roots, Path(spec.origin).resolve().parent)
        return tuple(roots), tuple(playwright_roots)

    def install(scratch_dir: str | os.PathLike | None = None, proxy_port: int | str | None = None):
        nonlocal installed
        if depth() > 0:
            blocked("sandbox reconfiguration from untrusted code")
        with install_lock:
            if not installed:
                scratch = scratch_dir if scratch_dir is not None else os.environ.get("ATLAS_WORKER_SCRATCH")
                port = proxy_port if proxy_port is not None else os.environ.get("ATLAS_SANDBOX_PROXY_PORT")
                read_roots, playwright_roots = compute_read_roots()
                with config_lock:
                    config["scratch"] = canonical(str(scratch)) if scratch else ""
                    try:
                        config["proxy_port"] = int(port or 0)
                    except (TypeError, ValueError):
                        config["proxy_port"] = 0
                    config["read_roots"] = read_roots
                    config["playwright_roots"] = playwright_roots
                    config["rt_path"] = canonical(str(Path(__file__).with_name("rt.py")))
                sys.addaudithook(audit_hook)
                installed = True
        return guard

    return install, guard, set_network_allowlist


install_python_sandbox_hook, untrusted_script_guard, set_network_allowlist = _make_audit_system()
