"""wrapper: run every saved model-written script under TODAY's runtime (rt.py), and say which runtime it was saved with.

scriptgen.write_file saves a model script as one self-contained file (this layout since 6997b65, 19 Nov):

    # Atlas model-written script (shot N). Task: ...    header: one comment line
    <rt.py as it was that day>                          runtime: ends with the line "# --- end helpers ---"
    <blank line><payload>                               the model's code (scriptgen.guard)
    \\n\\n\\n_OBS_JS = ...<OBS_MAIN>                       observation suffix (scriptgen._MODEL_SUFFIX)

Executing that file runs the runtime copied into it on the day it was saved. A script saved on 21 Nov runs without
COMMIT_GUARD_JS, the download sandbox and ATLAS_ACTION_TIMEOUT_MS. rewrap() puts the payload under today's runtime
and suffix before it runs. It does that only when the saved runtime and suffix are both recognised: either today's,
or one listed in rt_history.json (every version in git history, by the sha256 of its LF-normalised text). Anything
else is refused and never runs (UNKNOWN_RUNTIME): an edited runtime or suffix, or a header off line 1. A payload put
under a runtime it was not written against must first pass today's guard (REWRAP_GUARD). In particular it must not
rebind a name today's runtime defines: COMMIT_GUARD_JS did not exist on 21 Nov, so an old payload could have bound it.

ATLAS_REWRAP=0 turns rewrapping off WITHOUT bringing back the old behaviour, so the old runtime is never run. A
script on an older runtime is refused instead (LEGACY_RUNTIME). Every model-written script, including one on today's
runtime, passes today's guard with the caller's trusted task and is executed only as rewrapped content-addressed
bytes. Plain scripts run only when the caller explicitly marks them trusted; unreadable scripts fail closed.

Rewrapped files go to SCRIPT_CACHE/rewrap/<sha256 of the content>_<name>. They are content-addressed, written
atomically and checked byte for byte before each use. They hold code only: cookies still travel in
ATLAS_STORAGE_STATE.

rt_history.json is generated from git, never edited by hand. After changing rt.py or the observation suffix in
scriptgen.py, regenerate it (tests/test_wrapper.py fails until you do):

  python -m atlas.wrapper history            what git history has that rt_history.json lacks (exit 1 if anything)
  python -m atlas.wrapper history --write    merge it in (entries are never dropped)

Each entry is the sha256 of one version's LF-normalised text: rt.py as committed, or the suffix that commit's
scriptgen.py writes. The text comes from `git log --full-history <rev> -- atlas/atlas/rt.py` (and scriptgen.py), and
each entry is labelled with the first commit that has it.
"""
from __future__ import annotations

import argparse
import ast
import contextlib
import functools
import hashlib
import json
import os
import re
import subprocess
import sys
import threading
import time
from dataclasses import dataclass
from pathlib import Path

from . import store

HERE = Path(__file__).resolve().parent
HISTORY = HERE / "rt_history.json"
RT_PATH, SG_PATH = "atlas/atlas/rt.py", "atlas/atlas/scriptgen.py"
MODEL_HEADER = "# Atlas model-written script (shot "
END_HELPERS = "# --- end helpers ---\n"
SEP = "\n\n"  # runtime -> payload (scriptgen._MODEL_PREFIX = RT + "\n\n")
SUFFIX_START = "\n\n\n_OBS_JS = "
# model-written content anywhere in a file whose first line is not the header: never run it as a plain script
_SHAPED = re.compile(r"(?m)^(# Atlas model-written script \(shot |# Atlas rewrapped model script$|_OBS_JS = )")

PLAIN, CURRENT, HISTORICAL = "plain", "current", "historical"
UNKNOWN_RUNTIME, UNKNOWN_SUFFIX = "unknown_runtime", "unknown_suffix"
REWRAPPED_HEADER = "# -*- coding: utf-8 -*-\n# Atlas rewrapped model script\n"


def sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def normalize(src: str) -> str:
    """The source as Python reads it: a leading BOM dropped, CRLF and a bare CR as LF (both end a line for Python,
    inside string literals too), so hashing and rewrapping never change what the code means."""
    return src.removeprefix("﻿").replace("\r\n", "\n").replace("\r", "\n")


@functools.lru_cache(maxsize=1)
def current() -> tuple[str, str]:
    """(runtime, suffix) exactly as scriptgen writes them today."""
    from . import scriptgen  # lazy: scriptgen imports runtime, which imports this module
    return scriptgen.RT, scriptgen._MODEL_SUFFIX


@functools.lru_cache(maxsize=1)
def history() -> dict:
    """Known older runtimes and suffixes. A missing or unreadable registry recognises only today's (fail closed)."""
    try:
        d = json.loads(HISTORY.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        d = {}
    return {"runtimes": dict(d.get("runtimes") or {}), "suffixes": dict(d.get("suffixes") or {})}


def _label(entry: dict) -> str:
    return f"{entry.get('commit', '?')} {entry.get('date', '?')}"


@dataclass(frozen=True)
class Split:
    kind: str  # PLAIN | CURRENT | HISTORICAL | UNKNOWN_RUNTIME | UNKNOWN_SUFFIX
    why: str = ""
    header: str = ""
    payload: str = ""
    runtime_sha: str = ""
    suffix_sha: str = ""
    runtime_label: str = ""  # "current", or "<first commit> <date>" from rt_history.json
    suffix_label: str = ""

    @property
    def model_written(self) -> bool:
        return self.kind != PLAIN

    @property
    def recognised(self) -> bool:
        return self.kind in (CURRENT, HISTORICAL)

    @property
    def runtime_current(self) -> bool:
        return self.runtime_label == "current"

    @property
    def suffix_current(self) -> bool:
        return self.suffix_label == "current"

    @property
    def legacy_label(self) -> str:
        """What is old about a HISTORICAL script, for reports."""
        if self.runtime_current:
            return f"suffix {self.suffix_label}"
        return self.runtime_label + ("" if self.suffix_current else f" (suffix {self.suffix_label})")

    @property
    def task(self) -> str:
        return self.header.partition("). Task: ")[2]


def split(src: str) -> Split:
    """Header, runtime, payload and suffix of a saved script, and whether its runtime and suffix are recognised."""
    text = normalize(src)
    header, _, body = text.partition("\n")
    if not header.startswith(MODEL_HEADER):
        if _SHAPED.search(text):
            return Split(UNKNOWN_RUNTIME,
                         "unrecognised runtime: model-written script whose header is not its first line")
        return Split(PLAIN)
    i = body.find(END_HELPERS)
    if i < 0:
        return Split(UNKNOWN_RUNTIME, "unrecognised runtime: no '# --- end helpers ---' line after the header", header)
    runtime, rest = body[:i + len(END_HELPERS)], body[i + len(END_HELPERS):]
    cur_rt, cur_suffix = current()
    known = history()
    rt_sha = sha(runtime)
    if rt_sha == sha(cur_rt):
        rt_label = "current"
    elif rt_sha in known["runtimes"]:
        rt_label = _label(known["runtimes"][rt_sha])
    else:
        return Split(UNKNOWN_RUNTIME, f"unrecognised runtime: sha256 {rt_sha[:12]} is neither today's rt.py nor a "
                     "known older one (rt_history.json)", header, runtime_sha=rt_sha)
    j = rest.rfind(SUFFIX_START)
    if not rest.startswith(SEP) or j < len(SEP):
        return Split(UNKNOWN_SUFFIX, "unrecognised observation suffix: no blank line, payload and '_OBS_JS = ' line "
                     "after the runtime", header, runtime_sha=rt_sha, runtime_label=rt_label)
    payload, suffix = rest[len(SEP):j], rest[j:]
    suf_sha = sha(suffix)
    if suf_sha == sha(cur_suffix):
        suf_label = "current"
    elif suf_sha in known["suffixes"]:
        suf_label = _label(known["suffixes"][suf_sha])
    else:
        return Split(UNKNOWN_SUFFIX, f"unrecognised observation suffix: sha256 {suf_sha[:12]} is neither today's nor a "
                     "known older one (rt_history.json)", header, runtime_sha=rt_sha, suffix_sha=suf_sha,
                     runtime_label=rt_label)
    kind = CURRENT if rt_label == suf_label == "current" else HISTORICAL
    return Split(kind, "", header, payload, rt_sha, suf_sha, rt_label, suf_label)


class Refused(RuntimeError):
    """The script must not run. code: SCRIPT_UNREADABLE | UNTRUSTED_PLAIN | UNKNOWN_RUNTIME | LEGACY_RUNTIME |
    REWRAP_GUARD | REWRAP_FAILED."""

    def __init__(self, code: str, why: str):
        super().__init__(f"{code}: {why}")
        self.code, self.why = code, why


def enabled() -> bool:
    return os.environ.get("ATLAS_REWRAP", "1") != "0"


def rewrap(path, *, task: str = "", site: str = "", require_model_wrapper: bool = False,
           trusted_plain: bool = False) -> str:
    """The file to execute for the saved script at `path`. A model-written script — including one already on today's
    runtime and suffix — is guarded with the caller's trusted `task`/`site` and copied under today's runtime into the
    content-addressed cache; the original path is never executed. A plain script runs only for a trusted plain-script
    caller. Raises Refused when the script must not run at all, including when it cannot be read as UTF-8."""
    p = Path(path)
    try:
        raw = p.read_bytes()
    except OSError as e:
        raise Refused("SCRIPT_UNREADABLE", f"could not read {p}: {e}") from None
    try:
        src = raw.decode("utf-8")
    except UnicodeDecodeError as e:
        raise Refused("SCRIPT_UNREADABLE", f"script is not UTF-8: {e}") from None
    w = split(src)
    if w.kind == PLAIN:
        if require_model_wrapper:
            raise Refused("UNKNOWN_RUNTIME", "plain script where a wrapped model-written script was required")
        if not trusted_plain:
            raise Refused("UNTRUSTED_PLAIN", "plain scripts run only for a caller that passes trusted_plain=True")
        return str(p)
    if not w.recognised:
        raise Refused("UNKNOWN_RUNTIME", w.why)
    from . import scriptgen
    try:
        scriptgen.guard(w.payload, task_text=task or "")
        if site:
            off = scriptgen.off_site_urls(w.payload, site)
            if off:
                raise scriptgen.GuardError(f"URL(s) not on {site}: {off[:3]}")
    except scriptgen.GuardError as e:
        label = "current runtime" if w.kind == CURRENT else w.legacy_label
        raise Refused("REWRAP_GUARD", f"payload saved under {label} fails today's guard: {e}") from None
    if w.kind == HISTORICAL and not enabled():
        raise Refused("LEGACY_RUNTIME", f"saved under the older runtime {w.legacy_label}; ATLAS_REWRAP=0 turns "
                      "rewrapping off, and a saved older runtime is never run")
    cur_rt, cur_suffix = current()
    return str(_cache(REWRAPPED_HEADER + cur_rt + SEP + w.payload + cur_suffix, p.name))


def _bytes_match(path: Path, data: bytes) -> bool:
    with contextlib.suppress(OSError):
        return path.read_bytes() == data
    return False


def _publish(tmp: Path, f: Path, data: bytes) -> None:
    """Link `tmp` into place without overwriting an existing file. A corrupt existing cache file is atomically
    replaced; on Windows a concurrent reader keeps that corrupt file open and the publish fails closed unless another
    writer has already put the exact expected bytes there."""
    try:
        os.link(tmp, f)
        return
    except FileExistsError:
        if _bytes_match(f, data):
            return
        try:
            os.replace(tmp, f)  # corrupt cache file: atomic on POSIX; on Windows this fails while a reader has it open
            return
        except (FileExistsError, PermissionError):
            if _bytes_match(f, data):
                return
            raise
    except PermissionError:
        if _bytes_match(f, data):
            return
        raise


def _cache(text: str, name: str) -> Path:
    """SCRIPT_CACHE/rewrap/<sha256>_<name>, holding exactly `text`: reused when its bytes match, else written to an
    exclusively created temp file and published without ever exposing half-written content."""
    data = text.encode("utf-8")
    d = Path(store.SCRIPT_CACHE) / "rewrap"
    f = d / f"{hashlib.sha256(data).hexdigest()[:20]}_{re.sub(r'[^A-Za-z0-9_.-]', '_', name)[-80:]}"
    if _bytes_match(f, data):
        return f
    tmp = d / f".{f.name}.{os.getpid()}.{threading.get_ident()}.{time.time_ns()}.tmp"
    try:
        d.mkdir(parents=True, exist_ok=True)
        fd = os.open(tmp, os.O_CREAT | os.O_EXCL | os.O_WRONLY | getattr(os, "O_BINARY", 0), 0o600)
        try:
            view = memoryview(data)
            while len(view):
                written = os.write(fd, view)
                if written <= 0:
                    raise OSError("short write")
                view = view[written:]
        finally:
            os.close(fd)
        _publish(tmp, f, data)
    except OSError as e:
        raise Refused("REWRAP_FAILED", f"could not write {f}: {e}") from None
    finally:
        with contextlib.suppress(OSError):
            tmp.unlink()
    return f


# --- rt_history.json from git history -------------------------------------------------------------------------------

# how scriptgen.py has built the suffix: inline until 26 Nov, then as _MODEL_SUFFIX (same text either way)
_ASSEMBLY = (
    (r'src = hdr + RT + "\n\n" + code.strip() + "\n\n\n" + f"_OBS_JS = {OBS_JS!r}\n" + OBS_MAIN + "\n"',),
    (r'_MODEL_PREFIX = RT + "\n\n"', r'_MODEL_SUFFIX = "\n\n\n" + f"_OBS_JS = {OBS_JS!r}\n" + OBS_MAIN + "\n"',
     r"src = hdr + _MODEL_PREFIX + code.strip() + _MODEL_SUFFIX"),
)


def suffix_of(scriptgen_src: str) -> str | None:
    """The observation suffix a scriptgen.py source writes, or None when it does not build one in a known way."""
    if not any(all(line in scriptgen_src for line in way) for way in _ASSEMBLY):
        return None
    vals = {}
    for node in ast.parse(scriptgen_src).body:
        if (isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name)
                and node.targets[0].id in ("OBS_JS", "OBS_MAIN") and isinstance(node.value, ast.Constant)
                and isinstance(node.value.value, str)):
            vals[node.targets[0].id] = node.value.value
    if len(vals) != 2:
        return None
    return "\n\n\n" + f"_OBS_JS = {vals['OBS_JS']!r}\n" + vals["OBS_MAIN"] + "\n"


def _runtime_of(rt_src: str) -> str | None:
    """rt.py as embedded: split() cuts at the first end-of-helpers line, so it must be the last and only one."""
    return rt_src if rt_src.endswith(END_HELPERS) and rt_src.count(END_HELPERS) == 1 else None


def build_history(repo: Path, rev: str = "HEAD") -> dict:
    """{"runtimes": {sha256: {"commit", "date"}}, "suffixes": {...}} for every version in `rev`'s history."""
    def git(*args) -> str:
        return subprocess.run(["git", *args], cwd=repo, capture_output=True, check=True).stdout.decode("utf-8")
    out = {"runtimes": {}, "suffixes": {}}
    for kind, path, extract in (("runtimes", RT_PATH, _runtime_of), ("suffixes", SG_PATH, suffix_of)):
        log = git("log", "--full-history", "--date=short", "--format=%H %ad", rev, "--", path)
        for line in reversed(log.splitlines()):  # oldest first: an entry names the first commit with that text
            commit, date = line.split()
            try:
                src = git("show", f"{commit}:{path}")
            except subprocess.CalledProcessError:  # the file is deleted in this commit
                continue
            text = extract(normalize(src))
            if text is not None:
                out[kind].setdefault(sha(text), {"commit": commit[:12], "date": date})
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python -m atlas.wrapper")
    sub = ap.add_subparsers(dest="cmd", required=True)
    h = sub.add_parser("history", help="rt.py / observation-suffix versions in git history vs rt_history.json")
    h.add_argument("--rev", action="append", help="history to read (default HEAD; repeat for more)")
    h.add_argument("--write", action="store_true", help="merge what is missing into rt_history.json")
    a = ap.parse_args(argv)
    got = {"runtimes": {}, "suffixes": {}}
    for rev in a.rev or ["HEAD"]:
        for kind, entries in build_history(HERE.parents[1], rev).items():
            for k, v in entries.items():
                got[kind].setdefault(k, v)
    reg = history()
    cur = {"runtimes": sha(current()[0]), "suffixes": sha(current()[1])}
    missing = {kind: sorted(k for k in got[kind] if k not in reg[kind] and k != cur[kind]) for kind in got}
    if a.write:
        merged = {kind: dict(sorted({**got[kind], **reg[kind]}.items())) for kind in got}
        HISTORY.write_text(json.dumps({
            "about": "Known Atlas runtimes (atlas/atlas/rt.py) and observation suffixes (the tail scriptgen.py "
                     "writes after a model's code), by sha256 of the LF-normalised text, with the first commit that "
                     "has each. Generated from git by `python -m atlas.wrapper history --write`; do not edit by hand. "
                     "atlas/atlas/wrapper.py runs a saved script only if its runtime and suffix are today's or listed "
                     "here, and then always under today's runtime.",
            "schema": 1, **merged}, indent=1, sort_keys=True) + "\n", encoding="utf-8", newline="\n")
        history.cache_clear()
        print(json.dumps({"written": str(HISTORY), "added": {k: len(v) for k, v in missing.items()},
                          "runtimes": len(merged["runtimes"]), "suffixes": len(merged["suffixes"])}, indent=1))
        return 0
    print(json.dumps({"missing": missing, "in_git": {k: len(v) for k, v in got.items()},
                      "in_registry": {k: len(v) for k, v in reg.items()}}, indent=1))
    return 1 if any(missing.values()) else 0


if __name__ == "__main__":
    sys.exit(main())
