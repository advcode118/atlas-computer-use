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
    "OPENAI_API_KEY", "ANTHROPIC_API_KEY", "ATLAS_OPENAI_KEY_FILE", "ATLAS_ANTHROPIC_KEY_FILE",
    "GITHUB_TOKEN", "GH_TOKEN", "SPIDER_SESSION_KEY", "CLAUDE_API_KEY", "CLAUDE_CODE_OAUTH_TOKEN",
}
_SECRET_ENV_PREFIXES = ("AWS_", "CLAUDE_")
_ATLAS_EXECUTION_ENV = {
    "ATLAS_STORAGE_STATE", "ATLAS_SIMULATE", "ATLAS_BLOCK_MEDIA", "ATLAS_CONTACT", "ATLAS_COMMIT_GUARD",
    "ATLAS_DOWNLOAD_EGRESS_NETS", "ATLAS_ACTION_TIMEOUT_MS", "ATLAS_EFFECT_CLASS", "ATLAS_COMMIT_APPROVED",
    "ATLAS_PARAMS", "ATLAS_ALLOWED_HOST", "ATLAS_START_URL", "ATLAS_WORKER", "ATLAS_WORKERS",
    "ATLAS_INFRA_RESTARTS", "ATLAS_SANDBOX", "ATLAS_SANDBOX_BACKEND", "ATLAS_SANDBOX_MAX_MEM_MB",
    "ATLAS_SANDBOX_MAX_PROCESSES", "ATLAS_SANDBOX_PROXY_URL", "ATLAS_SANDBOX_PROXY_PORT",
    "ATLAS_WORKER_SCRATCH",
}
_SECRET_DIRS = {".cu-optimisation", ".ssh", ".aws", ".gnupg"}


def sandbox_enabled() -> bool:
    return os.environ.get("ATLAS_SANDBOX", "1") != "0"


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
    config = {"scratch": "", "proxy_port": 0}
    trusted_ipc_ports: set[int] = set()
    network_allowlist: set[str] = set()
    installed = False

    def depth() -> int:
        with state_lock:
            return int(state["depth"])

    @contextlib.contextmanager
    def guard():
        with state_lock:
            state["depth"] += 1
        try:
            yield
        finally:
            with state_lock:
                state["depth"] = max(0, state["depth"] - 1)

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

    def sensitive_path(path: str) -> bool:
        if not path:
            return False
        normalized = canonical(path).replace("\\", "/")
        parts = [part.lower() for part in normalized.split("/") if part not in ("", ".")]
        if not parts:
            return False
        name = parts[-1]
        return (any(part in _SECRET_DIRS for part in parts)
                or name == ".env" or name.startswith(".env.") or name.endswith(".key")
                or name in {"openai.key", "anthropic.key"})

    def inside_scratch(path: str) -> bool:
        with config_lock:
            root = config.get("scratch") or ""
        if not root or not path:
            return False
        try:
            target = canonical(path)
            root_canonical = canonical(root)
            return os.path.commonpath([target, root_canonical]) == root_canonical
        except (OSError, ValueError):
            return False

    def mutation_allowed(path: str) -> bool:
        if sensitive_path(path):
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
        if sensitive_path(path):
            blocked(f"sensitive file access: {path}")
        if write_mode(mode, flags) and not inside_scratch(path):
            blocked(f"file write outside worker scratch: {path}")

    def check_listing(args) -> None:
        path = path_text(args[0] if args else None) or "."
        if sensitive_path(path):
            blocked(f"sensitive directory access: {path}")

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

    def normalized_host(host: str) -> str:
        value = str(host or "").strip().lower().rstrip(".")
        if value.startswith("[") and value.endswith("]"):
            value = value[1:-1]
        return value

    def host_allowed(host: str) -> bool:
        value = normalized_host(host)
        with config_lock:
            allowed = set(network_allowlist)
        return any(value == pattern or (pattern.startswith("*.") and value.endswith("." + pattern[2:]))
                   for pattern in allowed)

    def trusted_rt_peer_check() -> bool:
        frame = sys._getframe()
        while frame is not None:
            code = frame.f_code
            if code.co_name == "_checked_connection" and code.co_filename.replace("\\", "/").endswith("atlas/rt.py"):
                return True
            frame = frame.f_back
        return False

    def check_socket(args) -> None:
        parsed = socket_host_port(args[1] if len(args) > 1 else None)
        if parsed is None:
            if depth() > 0:
                blocked("non-IP socket connect")
            return
        host, port = parsed
        with config_lock:
            proxy_port = int(config.get("proxy_port") or 0)
        if loopback_host(host):
            if depth() == 0:
                trusted_ipc_ports.add(port)
                return
            if port == proxy_port or port in trusted_ipc_ports:
                return
        if depth() > 0:
            if host_allowed(host) and trusted_rt_peer_check():
                return
            blocked(f"unauthorized network connect to {host}:{port}")

    def audit_hook(event: str, args) -> None:
        if event == "socket.connect":
            check_socket(args)
        if depth() <= 0:
            return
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
        elif event in {"os.remove", "os.unlink", "os.rmdir", "os.mkdir", "os.rename", "os.replace",
                       "os.link", "os.symlink", "os.chmod", "os.chown", "os.truncate"}:
            check_mutation(args)

    def set_network_allowlist(hosts) -> None:
        if depth() > 0:
            blocked("sandbox network allowlist reconfiguration from untrusted code")
        if isinstance(hosts, (str, bytes)) or not hasattr(hosts, "__iter__"):
            hosts = [hosts]
        normalized = {normalized_host(host) for host in hosts if normalized_host(host)}
        resolved = set(normalized)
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
                    resolved.add(str(ipaddress.ip_address(str(info[4][0]).split("%")[0])))
        with config_lock:
            network_allowlist.clear()
            network_allowlist.update(resolved)

    def install(scratch_dir: str | os.PathLike | None = None, proxy_port: int | str | None = None):
        nonlocal installed
        if depth() > 0:
            blocked("sandbox reconfiguration from untrusted code")
        with install_lock:
            if not installed:
                scratch = scratch_dir if scratch_dir is not None else os.environ.get("ATLAS_WORKER_SCRATCH")
                port = proxy_port if proxy_port is not None else os.environ.get("ATLAS_SANDBOX_PROXY_PORT")
                with config_lock:
                    config["scratch"] = os.path.realpath(str(scratch)) if scratch else ""
                    try:
                        config["proxy_port"] = int(port or 0)
                    except (TypeError, ValueError):
                        config["proxy_port"] = 0
                sys.addaudithook(audit_hook)
                installed = True
        return guard

    return install, guard, set_network_allowlist


install_python_sandbox_hook, untrusted_script_guard, set_network_allowlist = _make_audit_system()
