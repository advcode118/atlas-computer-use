"""Offline checks for the worker pool (fake worker processes) and the reuse-aware batch runner (fake solve)."""
import threading
import time

from atlas import batch, runtime

FAKE_WORKER = r'''
import json, os, sys, time
print(json.dumps({"ready": True}), flush=True)
for line in sys.stdin:
    req = json.loads(line)
    if req["path"] == "crash":
        sys.exit(1)
    if req["path"] == "hang":
        time.sleep(60)
    time.sleep(float(req["env"].get("SLEEP") or 0))
    print(json.dumps({"ok": True, "result": {"answer": req["path"], "pid": os.getpid()}}), flush=True)
'''


def _fake_pool(tmp_path, monkeypatch, n):
    script = tmp_path / "fake_worker.py"
    script.write_text(FAKE_WORKER, encoding="utf-8")
    monkeypatch.setenv("ATLAS_WORKERS", str(n))
    return runtime._Pool(factory=lambda: runtime._Worker(str(script)))


def test_pool_hands_out_distinct_workers(tmp_path, monkeypatch):
    pool = _fake_pool(tmp_path, monkeypatch, 3)
    out = []
    try:
        ths = [threading.Thread(target=lambda i=i: out.append(pool.run(f"t{i}", {"SLEEP": "0.5"}, 20)))
               for i in range(3)]
        t0 = time.perf_counter()
        [t.start() for t in ths]
        [t.join() for t in ths]
        assert time.perf_counter() - t0 < 1.4  # ran side by side, not one after another
        assert len({r["pid"] for r in out}) == 3 and len(pool.workers) == 3
        # a 4th run reuses a free worker (pool full), it does not start a 4th process
        assert pool.run("t9", {}, 20)["pid"] in {r["pid"] for r in out} and len(pool.workers) == 3
    finally:
        pool.kill()


def test_pool_default_is_one_worker(tmp_path, monkeypatch):
    pool = _fake_pool(tmp_path, monkeypatch, 1)
    monkeypatch.delenv("ATLAS_WORKERS")
    try:
        pids = {pool.run(f"t{i}", {}, 20)["pid"] for i in range(3)}
        assert len(pids) == 1 and len(pool.workers) == 1
    finally:
        pool.kill()


def test_dead_worker_is_respawned(tmp_path, monkeypatch):
    pool = _fake_pool(tmp_path, monkeypatch, 1)
    try:
        pid = pool.run("a", {}, 20)["pid"]
        assert pool.run("crash", {}, 20)["error"] == "worker crashed"
        pid2 = pool.run("b", {}, 20)["pid"]
        assert pid2 != pid
        r = pool.run("hang", {}, 1)
        assert r["error"].startswith("TIMEOUT")
        assert pool.run("c", {}, 20)["pid"] not in (pid, pid2)
        assert len(pool.workers) == 1
    finally:
        pool.kill()


def _task(site, text, i):
    return {"id": f"t{i}", "site": site, "start_url": f"https://{site}/", "task": text}


def test_skeleton_groups_same_question_other_item():
    a = batch.skeleton("What does the book 'Sharp Objects' cost?")
    assert a == batch.skeleton("What does the book 'Tipping the Velvet' cost?")
    assert a != batch.skeleton("How many books are in the Poetry category?")


def test_batch_leaders_then_followers_and_site_cap():
    q = "Report the price of the book '{}'."
    tasks = [_task("a.com", q.format(n), i) for i, n in enumerate(["X", "Y", "Z", "W", "V"])]
    tasks += [_task("b.com", "Open the Poetry category page.", 5), _task("b.com", "Report the price of 'Q'.", 6)]
    tasks += [_task("c.com", "Report the price of 'Q'.", 7)]
    lock = threading.Lock()
    live, peak, log = {}, {}, []

    def solve(t):
        with lock:
            live[t["site"]] = live.get(t["site"], 0) + 1
            peak[t["site"]] = max(peak.get(t["site"], 0), live[t["site"]])
            log.append(("start", t["id"]))
        time.sleep(0.15)
        with lock:
            live[t["site"]] -= 1
            log.append(("end", t["id"]))
        return {"answer": t["id"], "verified": True}

    reuse = {"t7"}  # c.com's task already has a script
    rs = batch.solve_batch(tasks, "fake", concurrency=4, per_site=2, solve=solve,
                           reusable=lambda t: t["id"] in reuse)
    assert [r["answer"] for r in rs] == [t["id"] for t in tasks]  # input order kept
    roles = {t["id"]: r["batch"]["role"] for t, r in zip(tasks, rs)}
    assert roles == {"t0": "leader", "t1": "follower", "t2": "follower", "t3": "follower", "t4": "follower",
                     "t5": "leader", "t6": "leader", "t7": "reuse"}
    assert max(peak.values()) <= 2 and peak["a.com"] == 2  # followers do run 2 at a time once released
    leader_end = log.index(("end", "t0"))
    assert all(log.index(("start", f"t{i}")) > leader_end for i in (1, 2, 3, 4))
    # b.com's two different questions are both leaders and run side by side
    assert rs[5]["batch"]["start_s"] < rs[6]["batch"]["end_s"] and rs[6]["batch"]["start_s"] < rs[5]["batch"]["end_s"]


def test_batch_records_a_crash_and_goes_on():
    tasks = [_task("a.com", "Open page one.", 0), _task("b.com", "Open page two.", 1)]

    def solve(t):
        if t["id"] == "t0":
            raise RuntimeError("boom")
        return {"answer": "ok", "verified": True}

    rs = batch.solve_batch(tasks, "fake", solve=solve, reusable=lambda t: False)
    assert rs[0]["verified"] is False and "boom" in rs[0]["errors"][0] and rs[1]["answer"] == "ok"


def test_store_conn_uses_wal(tmp_path, monkeypatch):
    from atlas import store
    monkeypatch.setattr(store, "DB", tmp_path / "x.db")
    c = store.conn()
    assert c.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
    assert c.execute("PRAGMA busy_timeout").fetchone()[0] >= 10000  # store: 10 s per try plus write retries
    c.close()


def test_run_script_passes_state_in_env_not_os_environ(monkeypatch):
    seen = {}
    monkeypatch.setattr(runtime, "_run_script", lambda path, timeout, params, ss: seen.setdefault("ss", ss))
    monkeypatch.delenv("ATLAS_STORAGE_STATE", raising=False)
    runtime.run_script("x.py", key="a.com")  # anonymous key: no cookies
    assert seen["ss"] is None and "ATLAS_STORAGE_STATE" not in __import__("os").environ


def test_reusable_now_passes_start_url_to_exact_index(monkeypatch, tmp_path):
    from atlas import store
    seen = {}
    script = tmp_path / "shape.py"
    script.write_text("def run(page, params):\n    return None\n", encoding="utf-8")

    def fake_indexed(site, text, **kwargs):
        seen.update(kwargs)
        return {"path": str(script)}

    monkeypatch.setattr(store, "indexed_task", fake_indexed)
    monkeypatch.setattr(store, "shapes_for", lambda site: [])
    task = {"id": "u1", "site": "a.com", "start_url": "https://a.com/docs/",
            "task": "List the documented items."}
    assert batch.reusable_now(task) is True
    assert seen["start_url"] == "https://a.com/docs/"


def test_batch_match_runs_once_per_site_and_wave_after_wave_one(monkeypatch):
    """ATLAS_MATCH_BATCH=1: wave 2's batch match is made after wave 1 finished, so it can see the new shapes."""
    from atlas import scriptgen as sg
    log = []
    monkeypatch.setenv("ATLAS_MATCH_BATCH", "1")
    monkeypatch.setattr(sg, "prematch", lambda ts, model, *a, **k: log.append(("match", [t["id"] for t in ts])))
    monkeypatch.setattr(sg, "solve_script", lambda t, *a, **k: log.append(("solve", t["id"])) or {"verified": True})
    tasks = [_task("a.com", "What does the book 'X' cost?", 0), _task("a.com", "What does the book 'Y' cost?", 1),
             _task("a.com", "What does the book 'Z' cost?", 2)]
    batch.solve_batch(tasks, "m", concurrency=2, per_site=2, reusable=lambda t: False)
    assert log == [("match", ["t0"]), ("solve", "t0"), ("match", ["t1", "t2"]), ("solve", "t1"), ("solve", "t2")] \
        or log[:3] == [("match", ["t0"]), ("solve", "t0"), ("match", ["t1", "t2"])]
    assert sum(1 for e in log if e[0] == "match") == 2
