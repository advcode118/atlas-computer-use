"""Reuse by task shape on dev3: does a verified script answer later tasks of the same shape, safely and cheaply?

Phases, in this order, on a COPY of the map store (data/atlas_shape_eval.db; maps kept, every saved script dropped):
  A  original   the 40 dev3 tasks, empty script library: every task is a first write (Sol script-arm number)
  B  reworded   same question and answer, new wording (eval/tasks/dev3_shape.json): should reuse via the matcher
  C  new_value  same shape, different item and answer: should reuse with new slot values
  D  repeat     the A tasks again, word for word: exact replays, 0 model calls
Each row records the reuse path taken (exact / shape / write), grade, false accept (verified but wrong), model
calls, $, wall time and seconds per phase (solve_script timing_s). Rows append to a JSONL so a run can resume.

python -m eval.shape_eval --model gpt-6.1-sol [--phases A,B,C,D] [--tasks ids] [--max-usd 4] [--fresh]
"""
from __future__ import annotations

import argparse
import contextlib
import errno
import json
import os
import shutil
import statistics
import sys
import tempfile
import threading
import time
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from atlas import llm, store  # noqa: E402

SRC_DB = ROOT / "data" / "atlas.db"
EVAL_DB = ROOT / "data" / "atlas_shape_eval.db"
RESULTS = ROOT / "eval" / "results"
PHASES = {"A": "original", "B": "reworded", "C": "new_value", "D": "repeat"}
BUNDLES: dict | None = None  # --bundles: {"dir", "run_id"}; failure bundles for rows that did not pass


def fresh_store() -> None:
    """Copy the map store and drop every saved script, so phase A starts from an empty library."""
    shutil.copyfile(SRC_DB, EVAL_DB)
    store.DB = EVAL_DB
    c = store.conn()
    for t in ("scripts", "shapes", "task_index"):
        c.execute(f"DELETE FROM {t}")
    c.commit()


def tasks_for(phase: str, ids: set[str] | None) -> list[dict]:
    from eval.dev3 import load_tasks
    if os.environ.get("ATLAS_SHAPE_TASKS"):
        # A non-dev3 set. With "original" rows (heldout5): A/D originals, B reworded, C new_value. Without (new15):
        # A/D run its __rw rows, C its __nv rows.
        from eval.dev3_shape import load_shape_tasks
        has_orig = bool(load_shape_tasks("original"))
        if phase == "C":
            ts = load_shape_tasks("new_value")
        elif phase == "B":
            ts = load_shape_tasks("reworded") if has_orig else []
        else:
            ts = load_shape_tasks("original" if has_orig else "reworded")
    elif phase in ("A", "D"):
        ts = [{**t, "base_id": t["id"], "variant": "original"} for t in load_tasks()]
    else:
        from eval.dev3_shape import load_shape_tasks
        ts = load_shape_tasks(PHASES[phase])
    return [t for t in ts if not ids or t["id"] in ids or t["base_id"] in ids]


def run_one(task: dict, phase: str, model: str) -> dict:
    from atlas.scriptgen import solve_script
    from eval.dev3 import grade
    t0, started = time.perf_counter(), time.time()
    cli0 = llm.claude_overhead_s()
    try:
        r = solve_script(task, model, reuse=True, legacy=False)
    except (llm.BudgetExceeded, llm.NotSubscription):
        raise  # a spend cap or a lost subscription login stops the run; it is not a failed row
    except Exception as e:  # noqa: BLE001 - a crashed row is recorded, the run goes on
        r = {"errors": [f"{type(e).__name__}: {e}"], "verified": False, "llm_calls": 0, "usd": 0.0, "timing_s": {}}
    g = grade(task, r) if r.get("last_run") or r.get("answer") else {"pass": False, "verdict": "no_run"}
    from eval.fault import fault_of
    fault, external = fault_of(task, r, g.get("pass"))
    if BUNDLES and g.get("pass") is not True:  # observe only: after grade and fault are decided
        from eval import bundles
        bundles.solve_bundle(BUNDLES["dir"], BUNDLES["run_id"], "shape_eval", {**task, "id": f"{phase}_{task['id']}"},
                             r, bundles.solve_status(r, g.get("pass")), started_at=bundles.iso(started),
                             finished_at=bundles.utc_now(), duration_s=round(time.perf_counter() - t0, 2),
                             phase=phase, grade_reason=g.get("reason"), fault=fault, model=model)
    return {"phase": phase, "variant": task["variant"], "task_id": task["id"], "base_id": task["base_id"],
            "kind": task["kind"], "site": task["site"], "model": model,
            "path": r.get("reuse") or ("write" if r.get("shots") else "none"),
            "verified": bool(r.get("verified")), "correct": g.get("pass"),
            "false_accept": bool(r.get("verified")) and g.get("pass") is False,
            "answer": r.get("answer"), "llm_calls": r.get("llm_calls", 0), "shots": r.get("shots", 0),
            "usd": r.get("usd", 0.0), "latency_s": round(time.perf_counter() - t0, 2), "timing_s": r.get("timing_s"),
            # CLI startup beyond the model's API time; exact only when tasks run one at a time (--batch 0).
            "cli_overhead_s": round(llm.claude_overhead_s() - cli0, 2),
            "shape_key": r.get("shape_key"), "shape": r.get("shape"), "params": r.get("params"),
            "match": r.get("match"), "match_batch_call": r.get("match_batch_call"),
            "shapes_seen": r.get("shapes_seen"), "errors": (r.get("errors") or [])[-4:],
            "grade_reason": g.get("reason"), "fault": fault, "external": external,
            "ts": time.strftime("%Y-%m-%dT%H:%M:%S")}


def row_key(row: dict) -> tuple:
    return row.get("phase"), row.get("task_id")


def done_keys(rows: list[dict]) -> set[tuple]:
    """Rows safe to skip on resume. A provisional batch row was written before its match spend was settled."""
    return {row_key(r) for r in rows if not r.get("provisional") and r.get("settled", True) is not False}


def _read_jsonl_unlocked(path: Path) -> list[dict]:
    """Read complete JSONL rows, discarding only a corrupt trailing fragment left by a crashed append."""
    if not path.exists():
        return []
    lines = path.read_text(encoding="utf-8").splitlines()
    last = max((i for i, line in enumerate(lines) if line.strip()), default=-1)
    rows = []
    for i, line in enumerate(lines):
        if not line.strip():
            continue
        try:
            rows.append(json.loads(line))
        except json.JSONDecodeError:
            if i != last:
                raise
    return rows


def _read_rows_unlocked(out: Path) -> list[dict]:
    return _read_jsonl_unlocked(out)


def read_rows(out: Path, timeout: float = 120.0) -> list[dict]:
    with _jsonl_lock(out, timeout=timeout):
        return _read_rows_unlocked(out)


def _lock_fd(fd: int, owner: Path, timeout: float) -> None:
    """Take an OS-owned lock. The OS releases it when the process dies, so no stale-lock eviction is needed."""
    deadline = time.monotonic() + timeout
    while True:
        try:
            if os.name == "nt":
                import msvcrt
                os.lseek(fd, 0, os.SEEK_SET)
                msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return
        except OSError as e:
            if os.name != "nt" and e.errno not in (errno.EACCES, errno.EAGAIN):
                raise
            if time.monotonic() >= deadline:
                raise TimeoutError(f"results lock {owner}") from e
            time.sleep(0.05)


def _unlock_fd(fd: int) -> None:
    if os.name == "nt":
        import msvcrt
        os.lseek(fd, 0, os.SEEK_SET)
        msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
    else:
        import fcntl
        fcntl.flock(fd, fcntl.LOCK_UN)


@contextlib.contextmanager
def _jsonl_lock(out: Path, timeout: float = 120.0):
    """Cross-process lock for read-modify-write and append operations on one results JSONL."""
    out.parent.mkdir(parents=True, exist_ok=True)
    path = str(out) + ".lock"
    fd = os.open(path, os.O_CREAT | os.O_RDWR)
    try:
        if os.fstat(fd).st_size == 0:
            os.write(fd, b"\0")
        _lock_fd(fd, out, timeout)
        try:
            yield
        finally:
            _unlock_fd(fd)
    finally:
        os.close(fd)


def _replace_with_retry(tmp: str, path: Path, timeout: float = 2.0) -> None:
    """Windows can transiently deny replace while another process closes a sharing handle; retry inside the lock."""
    deadline = time.monotonic() + timeout
    while True:
        try:
            os.replace(tmp, path)
            return
        except PermissionError as e:
            if getattr(e, "winerror", None) not in (5, 32) or time.monotonic() >= deadline:
                raise
            time.sleep(0.05)


def _atomic_write(path: Path, text: str) -> None:
    fd, tmp = tempfile.mkstemp(prefix=path.name + ".", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
        _replace_with_retry(tmp, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise


def _truncate_torn_tail(path: Path) -> None:
    """Make the file newline-clean: keep a complete final row, drop a torn one. Caller holds the JSONL lock."""
    if not path.exists():
        return
    with path.open("rb+") as fh:
        fh.seek(0, os.SEEK_END)
        size = fh.tell()
        if not size:
            return
        fh.seek(size - 1)
        if fh.read(1) == b"\n":
            return
        pos, newline = size, -1
        while pos:
            step = min(8192, pos)
            pos -= step
            fh.seek(pos)
            chunk = fh.read(step)
            i = chunk.rfind(b"\n")
            if i >= 0:
                newline = pos + i
                break
        cut = newline + 1 if newline >= 0 else 0
        fh.seek(cut)
        tail = fh.read()
        try:
            json.loads(tail.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            fh.truncate(cut)
        else:
            fh.seek(0, os.SEEK_END)
            fh.write(b"\n")


def _append_jsonl_locked(path: Path, row: dict) -> None:
    _truncate_torn_tail(path)
    with path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(row, ensure_ascii=False) + "\n")


def append_row(out: Path, row: dict) -> None:
    with _jsonl_lock(out):
        _append_jsonl_locked(out, row)


def upsert_row(out: Path, row: dict) -> None:
    """Append a row, replacing any earlier row with the same resume key (used when a provisional row is rerun)."""
    key = row_key(row)
    with _jsonl_lock(out):
        merged, inserted = [], False
        for old in _read_rows_unlocked(out):
            if row_key(old) == key:
                if not inserted:
                    merged.append(row)
                    inserted = True
            else:
                merged.append(old)
        if not inserted:
            merged.append(row)
        _atomic_write(out, "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in merged))


def batch_journal_path(out: Path) -> Path:
    return Path(str(out) + ".batch_journal.jsonl")


def append_batch_journal(out: Path, rec: dict) -> None:
    """Persist one batch-match charge under the results file's lock, as soon as its paid call completes."""
    rec = {**rec, "ts": time.strftime("%Y-%m-%dT%H:%M:%S")}
    with _jsonl_lock(out):
        _append_jsonl_locked(batch_journal_path(out), rec)


def _read_batch_journal_unlocked(out: Path) -> list[dict]:
    return _read_jsonl_unlocked(batch_journal_path(out))


def _is_provisional(row: dict) -> bool:
    return bool(row.get("provisional")) or row.get("settled", True) is False


def _pid_alive_windows(pid: int) -> bool:
    """Windows liveness probe. Never os.kill(pid, 0): on Windows that can deliver CTRL_C_EVENT."""
    import ctypes
    from ctypes import wintypes

    kernel32 = ctypes.windll.kernel32
    kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
    kernel32.GetExitCodeProcess.restype = wintypes.BOOL
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel32.CloseHandle.restype = wintypes.BOOL
    handle = kernel32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not handle:
        return False
    try:
        exit_code = wintypes.DWORD()
        ok = kernel32.GetExitCodeProcess(handle, ctypes.byref(exit_code))
        return bool(ok) and exit_code.value == 259  # STILL_ACTIVE
    finally:
        kernel32.CloseHandle(handle)


def _pid_alive(pid) -> bool:
    try:
        pid = int(pid)
    except (TypeError, ValueError):
        return False
    if pid <= 0:
        return False
    if sys.platform == "win32":
        return _pid_alive_windows(pid)
    try:
        os.kill(pid, 0)
    except PermissionError:
        return True
    except OSError:
        return False
    return True


def _live_other_pid(pid) -> bool:
    return bool(pid) and str(pid) != str(os.getpid()) and _pid_alive(pid)


def _active_batch_ids(rows: list[dict]) -> set[str]:
    active = set()
    for row in rows:
        if not _is_provisional(row) or not row.get("batch_id"):
            continue
        if _live_other_pid(row.get("batch_pid")):
            active.add(str(row["batch_id"]))
    return active


def in_flight_keys(rows: list[dict]) -> set[tuple]:
    """Provisional rows owned by another live batch process: neither done nor safe to rerun now."""
    active = _active_batch_ids(rows)
    return {row_key(r) for r in rows if _is_provisional(r) and str(r.get("batch_id") or "") in active}


def _batch_task_index(row: dict) -> int:
    i = row.get("batch_task_index")
    return i if isinstance(i, int) else 1_000_000_000


def _charge(plan: dict, i: int, usd: float, calls: float, wasted: bool = False) -> None:
    p = plan.setdefault(i, {"usd": 0.0, "calls": 0.0, "wasted_usd": 0.0})
    p["usd"] += usd
    p["calls"] += calls
    if wasted:
        p["wasted_usd"] += usd


def _reconcile_rows(rows: list[dict], journal: list[dict]) -> tuple[list[dict], bool]:
    """Settle durable provisional rows without rerunning them against a warmed script store.

    The rows carry their own pre-match spend/calls; the journal carries each paid batch-match call. Replaying the
    original BatchMatches.settle rule from those two durable inputs is deterministic. If a legacy row has no
    journal entry, its own measured spend is preserved rather than erased by a zero-cost exact replay.
    """
    active = _active_batch_ids(rows)
    targets = {i for i, row in enumerate(rows)
               if _is_provisional(row) and str(row.get("batch_id") or "") not in active}
    target_batches = {str(rows[i].get("batch_id") or "") for i in targets}

    # A crash can happen after the paid call's journal write but before even one provisional task row. Those
    # batches are invisible in `rows`, so use each journal record's pid to decide whether their spend is orphaned.
    row_batches = {str(row.get("batch_id") or "") for row in rows if row.get("batch_id")}
    journal_pids = {}
    for rec in journal:
        if rec.get("record_type") != "batch_match_call":
            continue
        bid = str(rec.get("batch_id") or "")
        if bid and bid not in row_batches:
            journal_pids.setdefault(bid, []).append(rec.get("pid"))
    orphan_batches = set()
    for bid, pids in journal_pids.items():
        if bid in active:
            continue
        if any(_live_other_pid(pid) for pid in pids):
            active.add(bid)
        else:
            orphan_batches.add(bid)
    if not targets and not orphan_batches:
        return rows, False
    recover_batches = target_batches | orphan_batches

    calls = {}
    for rec in journal:
        if rec.get("record_type") != "batch_match_call":
            continue
        bid = str(rec.get("batch_id") or "")
        if bid not in recover_batches:
            continue
        try:
            cid = int(rec.get("call"))
        except (TypeError, ValueError):
            continue
        calls.setdefault((bid, cid), rec)

    from atlas.scriptgen import _split_units

    plan = {}
    unused = []
    for (bid, cid), rec in sorted(calls.items()):
        users = [i for i, row in enumerate(rows)
                 if not row.get("bookkeeping") and str(row.get("batch_id") or "") == bid
                 and row.get("match_batch_call") == cid]
        users.sort(key=lambda i: (_batch_task_index(rows[i]), i))
        usd = round(float(rec.get("usd") or 0.0), 6)
        ncalls = float(rec.get("llm_calls") or 1)
        if users:
            usd_shares = _split_units(usd, 1_000_000, len(users))
            call_shares = _split_units(ncalls, 1_000, len(users))
            for i, usd_share, call_share in zip(users, usd_shares, call_shares):
                _charge(plan, i, usd_share, call_share)
            continue
        trigger = [i for i, row in enumerate(rows)
                   if not row.get("bookkeeping") and str(row.get("batch_id") or "") == bid
                   and row.get("batch_task_index") == rec.get("by")]
        if trigger:
            _charge(plan, trigger[0], usd, ncalls, wasted=True)
        else:
            unused.append((bid, cid, rec))

    out = []
    for i, row in enumerate(rows):
        if i not in targets:
            out.append(row)
            continue
        final = {k: v for k, v in row.items() if k != "provisional"}
        final["settled"] = True
        own_usd = float(row.get("solve_usd", row.get("usd", 0.0)) or 0.0)
        own_calls = float(row.get("solve_llm_calls", row.get("llm_calls", 0)) or 0)
        charge = plan.get(i, {"usd": 0.0, "calls": 0.0, "wasted_usd": 0.0})
        final["usd"] = round(own_usd + charge["usd"], 6)
        final["llm_calls"] = round(own_calls + charge["calls"], 3)
        if charge["wasted_usd"]:
            final["wasted_usd"] = round(float(row.get("wasted_usd") or 0.0) + charge["wasted_usd"], 6)
        cid = row.get("match_batch_call")
        if cid is not None:
            key = (str(row.get("batch_id") or ""), cid)
            final["settlement"] = "journal" if key in calls else "journal_missing"
        elif charge["usd"] or charge["calls"]:
            final["settlement"] = "journal"
        else:
            final["settlement"] = "own"
        out.append(final)

    existing = {row.get("settlement_key") for row in rows if row.get("bookkeeping")}
    for bid, cid, rec in unused:
        key = f"{bid}:{cid}:batch_match_spend"
        if key in existing:
            continue
        task = dict(rec.get("by_task_meta") or (rec.get("task_meta") or [{}])[0] or {})
        if not task.get("id"):
            task["id"] = (rec.get("task_ids") or ["batch"])[0] or "batch"
        same_batch = [row for row in rows if str(row.get("batch_id") or "") == bid]
        ph = rec.get("phase") or (same_batch[0].get("phase") if same_batch else "A")
        model = rec.get("model") or (same_batch[0].get("model") if same_batch else "")
        usd = round(float(rec.get("usd") or 0.0), 6)
        pseudo = {"errors": ["batch interrupted before settlement"], "llm_calls": rec.get("llm_calls", 1),
                  "usd": usd, "batch": {"batch_id": bid, "index": rec.get("by"), "start_s": 0.0,
                                        "end_s": rec.get("latency_s") or 0.0},
                  "batch_charge_call": cid, "wasted_usd": usd}
        brow = _batch_spend_row(task, ph, model, pseudo)
        brow["settlement_key"] = key
        existing.add(key)
        out.append(brow)
    return out, True


def reconcile_provisional_rows(out: Path) -> list[dict]:
    """Read rows under the results lock and settle any dead batch's provisional rows in one atomic rewrite."""
    with _jsonl_lock(out):
        rows = _read_rows_unlocked(out)
        merged, changed = _reconcile_rows(rows, _read_batch_journal_unlocked(out))
        if changed:
            _atomic_write(out, "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in merged))
        return merged


def batch_phase(todo: list[dict], ph: str, model: str, concurrency: int, record, settled,
                journal_out: Path | None = None) -> None:
    """One phase through solve_batch. Batch-match rows are provisional until solve_batch settles their match spend."""
    from atlas import batch
    from atlas.scriptgen import MATCH_BATCH_ON
    defer = MATCH_BATCH_ON()
    batch_id = uuid.uuid4().hex
    positions = {id(t): i for i, t in enumerate(todo)}

    def solve(t):
        row = run_one(t, ph, model)
        if defer:
            row = {**row, "provisional": True, "settled": False, "batch_id": batch_id, "batch_pid": os.getpid(),
                   "batch_task_index": positions.get(id(t)), "solve_usd": row.get("usd", 0.0),
                   "solve_llm_calls": row.get("llm_calls", 0)}
        return record(row, log=not defer)

    journal = None
    if journal_out is not None:
        def journal(rec):
            append_batch_journal(journal_out, {**rec, "phase": ph, "model": model})

    rs = batch.solve_batch(todo, model, concurrency=concurrency, per_site=2, solve=solve,
                           batch_id=batch_id, match_journal=journal)
    if defer:
        final = _settled_rows(rs, todo, ph, model)
        for row in final:
            _patch_failure_bundle(row)
        settled(final)


def _settled_rows(rs: list[dict], todo: list[dict], ph: str, model: str) -> list[dict]:
    out = []
    for i, r in enumerate(rs):
        if "phase" in r:
            row = {k: v for k, v in r.items() if k not in ("batch", "provisional")}
            row["settled"] = True
            out.append(row)
        elif r.get("batch") and (r.get("usd", 0.0) or r.get("llm_calls", 0)) and i < len(todo):
            out.append(_batch_spend_row(todo[i], ph, model, r))
    return out


def _batch_spend_row(task: dict, ph: str, model: str, r: dict) -> dict:
    """Bookkeeping for batch-match spend whose triggering task left no eval row (normally BudgetExceeded)."""
    errs = r.get("errors") or []
    budget = any("BudgetExceeded" in str(e) for e in errs)
    b = r.get("batch") or {}
    latency = round(b.get("end_s", 0.0) - b.get("start_s", 0.0), 2)
    charge = r.get("batch_charge_call", r.get("match_batch_call"))
    batch_id = b.get("batch_id") or r.get("batch_id")
    attempt = f"{batch_id}_{charge}" if batch_id and charge is not None else uuid.uuid4().hex
    return {"phase": ph, "variant": task.get("variant"),
            "task_id": f"{task['id']}__batch_match_spend__{attempt}",
            "base_id": task.get("base_id"), "kind": task.get("kind"), "site": task.get("site"), "model": model,
            "path": "none", "verified": False, "correct": None, "false_accept": False, "answer": None,
            "llm_calls": r.get("llm_calls", 0), "shots": 0, "usd": r.get("usd", 0.0), "latency_s": latency,
            "timing_s": None, "cli_overhead_s": 0.0, "shape_key": None, "shape": None, "params": None,
            "match": None, "match_batch_call": r.get("match_batch_call"), "batch_charge_call": charge,
            "shapes_seen": None, "errors": errs[-4:],
            "grade_reason": "budget_exceeded" if budget else "batch_interrupted", "fault": "bookkeeping",
            "external": None, "bookkeeping": "batch_match_spend", "record_type": "batch_match_spend",
            "parent_task_id": task["id"], "batch_id": batch_id, "batch_task_index": b.get("index"),
            "attempt_id": attempt,
            "budget_exceeded": budget, "wasted_usd": r.get("wasted_usd", 0.0), "settled": True,
            "ts": time.strftime("%Y-%m-%dT%H:%M:%S")}


def _patch_failure_bundle(row: dict) -> None:
    if not BUNDLES or row.get("correct") is True:
        return
    from eval import bundles
    path = bundles.bundle_path(BUNDLES["dir"], BUNDLES["run_id"], f"{row.get('phase')}_{row.get('task_id')}")
    if not path.exists():
        return
    try:
        b = json.loads(path.read_text(encoding="utf-8"))
        b["atlas_spend"] = {"llm_calls": row.get("llm_calls", 0), "usd": row.get("usd", 0.0)}
        _atomic_write(path, json.dumps(b, sort_keys=True, indent=2, ensure_ascii=False) + "\n")
    except Exception as e:  # noqa: BLE001 - bundle bookkeeping must never break the eval
        print(f"[bundles] warning: could not update settled spend for {row.get('task_id')!r}: "
              f"{type(e).__name__}: {e}", file=sys.stderr)


def resettle(rows: list[dict], new: list[dict], out: Path) -> None:
    """Swap settled rows in for their provisional writes, merging into the current file so concurrent --tasks
    processes sharing it do not lose rows. Rows are keyed the same way resume keys them: (phase, task_id)."""
    final = []
    for r in new:
        row = {k: v for k, v in r.items() if k != "provisional"}
        row["settled"] = True
        final.append(row)
    by = {row_key(r): r for r in final}
    with _jsonl_lock(out):
        merged, seen, replaced = [], set(), set()
        for row in _read_rows_unlocked(out):
            key = row_key(row)
            if key in by:
                if key not in replaced:
                    merged.append(by[key])
                    replaced.add(key)
                    seen.add(key)
            elif key not in seen:
                merged.append(row)
                seen.add(key)
        for row in rows:
            key = row_key(row)
            if key not in seen and key not in by:
                merged.append(row)
                seen.add(key)
        for key, row in by.items():
            if key not in replaced:
                merged.append(row)
                replaced.add(key)
                seen.add(key)
        _atomic_write(out, "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in merged))
    rows[:] = merged
    for row in final:
        _patch_failure_bundle(row)


def _pct(xs, q):
    xs = sorted(xs)
    return xs[min(len(xs) - 1, round(q * (len(xs) - 1)))] if xs else None


def summarize(rows: list[dict]) -> str:
    from eval.fault import classify_rows
    book = [r for r in rows if r.get("bookkeeping")]
    rows = [r for r in rows if not r.get("bookkeeping")]
    classify_rows(rows)  # rows from before 21 Nov have no fault field: probe the site now
    L = ["Pass counts only tasks the site let us attempt: rows that failed because the site was down or challenged "
         "us (external) are left out of n. Every other failure is ours.", "",
         "| phase | n (ours) | pass | ours failed | external | false accepts | exact / shape / write | calls/task | "
         "$/task | median s | mean s | p90 s |", "|---|---|---|---|---|---|---|---|---|---|---|---|"]
    tim = {}
    for ph in PHASES:
        rs = [r for r in rows if r["phase"] == ph]
        if not rs:
            continue
        ext = sum(r.get("fault") == "external" for r in rs)
        n = len(rs) - ext
        lat = [r["latency_s"] for r in rs]
        paths = [sum(r["path"].startswith(p) for r in rs) for p in ("exact", "shape", "write")]
        L.append(f"| {ph} {PHASES[ph]} | {n} | {sum(r['correct'] is True for r in rs)}/{n} | "
                 f"{sum(r.get('fault') == 'ours' for r in rs)} | {ext} | {sum(r['false_accept'] for r in rs)} | "
                 f"{' / '.join(map(str, paths))} | {statistics.mean(r['llm_calls'] for r in rs):.2f} | "
                 f"{statistics.mean(r['usd'] for r in rs):.4f} | {statistics.median(lat):.1f} | "
                 f"{statistics.mean(lat):.1f} | {_pct(lat, 0.9):.1f} |")
        for r in rs:
            for k, v in (r.get("timing_s") or {}).items():
                tim.setdefault((ph, r["path"]), {}).setdefault(k, []).append(v)
    if book:
        L += ["", f"Batch bookkeeping rows (spend whose triggering task left no task row; not counted as task "
                  f"outcomes): {len(book)} row(s), {sum(r.get('llm_calls', 0) for r in book):.2f} calls, "
                  f"${sum(r.get('usd', 0.0) for r in book):.4f}."]
    L += ["", "Mean seconds per process step, by phase and reuse path (exec = script process wall time, of which "
          "browser_run is time inside the browser):", ""]
    keys = ["reuse_lookup", "match_llm", "map_context", "write_llm", "exec", "browser_run", "verify_llm", "store",
            "other", "total"]
    L += ["| phase | path | n | " + " | ".join(keys) + " |", "|---|---|---|" + "---|" * len(keys)]
    for (ph, path), d in sorted(tim.items()):
        n = len(d.get("total", []))
        cells = [f"{statistics.mean(d[k]):.2f}" if d.get(k) else "-" for k in keys]
        L.append(f"| {ph} | {path} | {n} | " + " | ".join(cells) + " |")
    return "\n".join(L)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--model", default="gpt-6.1-sol")
    ap.add_argument("--phases", default="A,B,C,D")
    ap.add_argument("--tasks", default="")
    ap.add_argument("--max-usd", type=float, default=4.0, help="stop when this run has spent this much")
    ap.add_argument("--fresh", action="store_true", help="new store copy and a new results file")
    ap.add_argument("--tag", default="")
    ap.add_argument("--batch", type=int, default=0, help="N > 0: each phase runs through atlas.batch.solve_batch "
                    "with concurrency N (set ATLAS_WORKERS to N too); 0 = one task after another")
    ap.add_argument("--db", default="", help="store copy for this run (default data/atlas_shape_eval.db)")
    ap.add_argument("--bundles", nargs="?", const=str(ROOT / "eval" / "bundles"), default=None, metavar="DIR",
                    help="write a failure bundle per non-passing row under DIR/<run-id>/ (default off)")
    ap.add_argument("--run-id", default=None, help="bundle run id (default UTC timestamp)")
    a = ap.parse_args()
    global EVAL_DB, BUNDLES
    if a.bundles:
        from eval import bundles
        BUNDLES = {"dir": a.bundles, "run_id": a.run_id or bundles.default_run_id()}
    if a.db:
        EVAL_DB = Path(a.db).resolve()
    out = RESULTS / f"dev3_shape_{a.model}{a.tag}.jsonl"
    if a.fresh or not EVAL_DB.exists():
        fresh_store()
        out.unlink(missing_ok=True)
        batch_journal_path(out).unlink(missing_ok=True)
    store.DB = EVAL_DB
    rows = reconcile_provisional_rows(out)
    done = done_keys(rows)
    skip = done | in_flight_keys(rows)
    ids = set(a.tasks.split(",")) if a.tasks else None
    spent = llm.claude_spent if a.model.startswith("claude-") else llm.spent
    if a.model.startswith("claude-"):
        llm.require_claude_subscription()
    start_spent = spent()
    t_run = time.perf_counter()
    cap = llm.CLAUDE_CAP_USD if a.model.startswith("claude-") else llm.CAP_USD
    print(f"spent before ${start_spent:.4f} (cap ${cap}); run cap ${a.max_usd}", flush=True)
    walls = {}
    lock = threading.Lock()

    def record(row, log=True):
        with lock:
            key = row_key(row)
            if any(row_key(old) == key for old in rows):
                replaced = False
                updated = []
                for old in rows:
                    if row_key(old) == key:
                        if not replaced:
                            updated.append(row)
                            replaced = True
                    else:
                        updated.append(old)
                rows[:] = updated
                upsert_row(out, row)
            else:
                rows.append(row)
                append_row(out, row)
            if log:
                store.log_run_opt_in(row)
            mark = {True: "OK ", False: "BAD", None: " --"}[row["correct"]] + ("  FALSE-ACCEPT" if row["false_accept"] else "")
            print(f"  {row['phase']} {mark} {row['task_id']:<40} {row['path']:<6} {row['llm_calls']} calls "
                  f"${row['usd']:.4f} {row['latency_s']}s {str(row['answer'])[:40]!r}", flush=True)
        return row

    def settled(new):
        with lock:
            resettle(rows, new, out)
        for r in new:
            store.log_run_opt_in(r)

    for ph in (a.phases.split(",") if a.batch else []):
        todo = [t for t in tasks_for(ph, ids) if (ph, t["id"]) not in skip]
        if spent() - start_spent >= a.max_usd:
            print(f"STOP: run spent ${spent() - start_spent:.4f} >= ${a.max_usd}", flush=True)
            break
        t_ph = time.perf_counter()
        batch_phase(todo, ph, a.model, a.batch, record, settled, journal_out=out)
        walls[ph] = round(time.perf_counter() - t_ph, 1)
        print(f"phase {ph} done in {walls[ph]:.0f}s", flush=True)
    for ph in ([] if a.batch else a.phases.split(",")):
        t_ph = time.perf_counter()
        for t in tasks_for(ph, ids):
            if (ph, t["id"]) in skip:
                continue
            if spent() - start_spent >= a.max_usd:
                print(f"STOP: run spent ${spent() - start_spent:.4f} >= ${a.max_usd}", flush=True)
                break
            record(run_one(t, ph, a.model))  # ATLAS_RUN_TAG=<tag>: also a row in the store's runs table
        else:
            walls[ph] = round(time.perf_counter() - t_ph, 1)
            print(f"phase {ph} done in {walls[ph]:.0f}s", flush=True)
            continue
        break
    print(f"run wall {time.perf_counter() - t_run:.0f}s, spent ${spent() - start_spent:.4f}", flush=True)
    md = RESULTS / f"dev3_shape_{a.model}{a.tag}.md"
    wl = ", ".join(f"{k} {v:.0f} s" for k, v in walls.items())
    mode = f"batch {a.batch}" if a.batch else "sequential"
    md.write_text(f"# dev3 reuse by task shape, {a.model}\n\n{mode}; phase wall time (this invocation): {wl}\n\n"
                  f"{summarize(rows)}\n", encoding="utf-8")
    print(summarize(rows))


if __name__ == "__main__":
    main()
