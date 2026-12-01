"""Offline crash-recovery checks for warm browser workers (fake worker processes only)."""
import pytest

from atlas import runtime


FAKE_CRASH_WORKER = r'''
import json, os, sys

print(json.dumps({"ready": True}), flush=True)
for line in sys.stdin:
    req = json.loads(line)
    env = req.get("env") or {}
    try:
        params = json.loads(env.get("ATLAS_PARAMS") or "{}")
    except Exception:
        params = {}
    state = params.get("state")
    prior = []
    if state and os.path.exists(state):
        with open(state, encoding="utf-8") as fh:
            prior = fh.read().splitlines()
    attempt = len(prior) + 1
    pid = os.getpid()
    if state:
        with open(state, "a", encoding="utf-8") as fh:
            fh.write(f"{attempt},{pid},{params.get('marker', '')}\n")
    scenario = params.get("scenario") or "ok"

    if scenario == "exit_once" and attempt == 1:
        os._exit(9)
    if scenario in ("crash_once", "ok_then_crash", "crash_always"):
        crash_now = (scenario == "crash_always" or
                     (scenario == "crash_once" and attempt == 1) or
                     (scenario == "ok_then_crash" and attempt == 2))
        if crash_now:
            print(json.dumps({"ok": True, "result": {"answer": None, "pid": pid, "requests": [],
                                                     "error": "Error: BrowserContext.new_page: Target crashed"}}), flush=True)
            continue
    if scenario == "post_crash_once" and attempt == 1:
        print(json.dumps({"ok": True, "result": {"answer": None, "pid": pid,
                                                 "requests": [["POST", "https://example.test/write", True]],
                                                 "error": "Error: Page.evaluate: Target crashed"}}), flush=True)
        continue
    if scenario == "disconnect_once" and attempt == 1:
        print(json.dumps({"ok": True, "result": {"answer": None, "error": None, "pid": pid,
                                                 "browser_connected": False, "requests": []}}), flush=True)
        continue
    if scenario == "script_error":
        print(json.dumps({"ok": True, "result": {"answer": None, "error": "RuntimeError: ordinary failure",
                                                 "pid": pid}}), flush=True)
        continue
    print(json.dumps({"ok": True, "result": {"answer": {"attempt": attempt, "scenario": scenario},
                                             "error": None, "pid": pid}}), flush=True)
'''


@pytest.fixture
def fake_worker_pool(tmp_path, monkeypatch):
    worker_path = tmp_path / "fake_crash_worker.py"
    worker_path.write_text(FAKE_CRASH_WORKER, encoding="utf-8")
    monkeypatch.setenv("ATLAS_WORKER", "1")
    monkeypatch.setenv("ATLAS_WORKERS", "1")
    pool = runtime._Pool(factory=lambda: runtime._Worker(str(worker_path)))
    monkeypatch.setattr(runtime, "WORKER", pool)
    yield pool
    pool.kill()


@pytest.fixture
def crash_script(tmp_path):
    path = tmp_path / "crash_fixture_script.py"
    path.write_text("def run(page):\n    return 'unused'\n", encoding="utf-8")
    return str(path)


def attempts(state_path):
    if not state_path.exists():
        return []
    return [line.split(",") for line in state_path.read_text(encoding="utf-8").splitlines() if line]


def params_for(tmp_path, scenario, marker="same-run"):
    return {"scenario": scenario, "state": str(tmp_path / "attempts.log"), "marker": marker}


@pytest.mark.parametrize("effect_class", [None, "read_only"])
def test_read_only_crash_retries_once_on_a_fresh_worker(fake_worker_pool, crash_script, tmp_path, effect_class):
    params = params_for(tmp_path, "crash_once")
    result = runtime.run_script(crash_script, params=params, effect_class=effect_class)

    assert result["error"] is None
    assert result["answer"] == {"attempt": 2, "scenario": "crash_once"}
    assert result["infra_restarts"] == 1
    assert not result.get("infra_error")
    seen = attempts(tmp_path / "attempts.log")
    assert len(seen) == 2
    assert seen[0][1] != seen[1][1]
    assert {row[2] for row in seen} == {"same-run"}


@pytest.mark.parametrize(("effect_class", "approved"), [("session_write", False), ("external_commit", True)])
def test_mutating_step_is_never_restarted_after_a_crash(fake_worker_pool, crash_script, tmp_path,
                                                        effect_class, approved):
    params = params_for(tmp_path, "crash_once")
    result = runtime.run_script(crash_script, params=params, effect_class=effect_class, commit_approved=approved)

    assert result["answer"] is None
    assert result["infra_error"] is True
    assert result["error"].startswith("INFRA_BROWSER_CRASH")
    assert "Target crashed" in result["error"]
    assert result["infra_restarts"] == 0
    assert len(attempts(tmp_path / "attempts.log")) == 1


def test_crashed_persistent_session_is_lost_and_later_steps_do_not_run(fake_worker_pool, crash_script, tmp_path):
    params = params_for(tmp_path, "ok_then_crash")
    with runtime.open_session("crashed-worker-session") as session_id:
        first = runtime.run_script(crash_script, params=params, session_id=session_id, effect_class="read_only")
        assert first["error"] is None and first["answer"]["attempt"] == 1

        crashed = runtime.run_script(crash_script, params=params, session_id=session_id, effect_class="read_only")
        assert crashed["infra_error"] is True
        assert crashed["error"].startswith("INFRA_BROWSER_CRASH")

        later = runtime.run_script(crash_script, params=params, session_id=session_id, effect_class="read_only")
        assert later["answer"] is None
        assert later["error"] == f"SESSION_LOST: worker holding session {session_id!r} exited"
        assert later["session_alive"] is False

    assert len(attempts(tmp_path / "attempts.log")) == 2


def test_restart_cap_bounds_crash_retries(fake_worker_pool, crash_script, tmp_path, monkeypatch):
    monkeypatch.setenv("ATLAS_INFRA_RESTARTS", "3")
    params = params_for(tmp_path, "crash_always")
    result = runtime.run_script(crash_script, params=params, effect_class="read_only")

    assert result["answer"] is None
    assert result["infra_error"] is True
    assert result["infra_restarts"] == 3
    seen = attempts(tmp_path / "attempts.log")
    assert len(seen) == 4
    assert len({row[1] for row in seen}) == 4


def test_worker_process_exit_is_not_retried_because_its_request_log_is_lost(fake_worker_pool, crash_script, tmp_path):
    params = params_for(tmp_path, "exit_once")
    result = runtime.run_script(crash_script, params=params, effect_class="read_only")

    assert result["answer"] is None
    assert result["infra_error"] is True
    assert result["requests_lost"] is True and result["requests_truncated"] is True
    assert result["infra_restarts"] == 0
    assert len(result.get("attempts") or []) == 1
    assert result["attempts"][0]["requests"] is None
    assert len(attempts(tmp_path / "attempts.log")) == 1


def test_disconnected_browser_retries_read_only_run(fake_worker_pool, crash_script, tmp_path):
    params = params_for(tmp_path, "disconnect_once")
    result = runtime.run_script(crash_script, params=params, effect_class="read_only")

    assert result["error"] is None
    assert result["answer"]["attempt"] == 2
    assert result["infra_restarts"] == 1
    assert len(attempts(tmp_path / "attempts.log")) == 2


def test_worker_exit_before_a_run_is_restarted_and_counted(fake_worker_pool, crash_script, tmp_path):
    params = params_for(tmp_path, "ok")
    first = runtime.run_script(crash_script, params=params, effect_class="read_only")
    assert first["error"] is None
    fake_worker_pool.workers[0].kill()

    recovered = runtime.run_script(crash_script, params=params, effect_class="read_only")

    assert recovered["error"] is None
    assert recovered["answer"]["attempt"] == 2
    assert recovered["infra_restarts"] == 1
    seen = attempts(tmp_path / "attempts.log")
    assert len(seen) == 2 and seen[0][1] != seen[1][1]


def test_ordinary_run_is_unaffected(fake_worker_pool, crash_script, tmp_path):
    params = params_for(tmp_path, "ok")
    result = runtime.run_script(crash_script, params=params, effect_class="read_only")

    assert result["error"] is None
    assert result["answer"] == {"attempt": 1, "scenario": "ok"}
    assert result["infra_restarts"] == 0
    assert not result.get("infra_error")
    assert len(attempts(tmp_path / "attempts.log")) == 1


def test_ordinary_script_failure_is_not_restarted(fake_worker_pool, crash_script, tmp_path):
    params = params_for(tmp_path, "script_error")
    result = runtime.run_script(crash_script, params=params, effect_class="read_only")

    assert result["answer"] is None
    assert result["error"] == "RuntimeError: ordinary failure"
    assert result["infra_restarts"] == 0
    assert not result.get("infra_error")
    assert len(attempts(tmp_path / "attempts.log")) == 1


@pytest.mark.parametrize(("error", "kind"), [
    ("Error: Page.evaluate: Target crashed", "target_crashed"),
    ("Error: Browser.new_context: Browser has been closed", "browser_closed"),
    ("Error: Page.click: Target page, context or browser has been closed", "target_closed"),
    ("Error: Browser disconnected", "browser_disconnected"),
])
def test_browser_crash_signatures_are_infrastructure(error, kind):
    assert runtime._infra_crash_kind({"error": error}) == kind
    assert runtime._infra_crash_kind({"error": "AssertionError: ordinary script failure"}) is None

def test_crash_after_a_post_is_never_retried_and_keeps_the_write_in_its_attempt_audit(fake_worker_pool, crash_script, tmp_path):
    params = params_for(tmp_path, "post_crash_once")
    result = runtime.run_script(crash_script, params=params, effect_class="read_only")

    assert result["answer"] is None and result["infra_error"] is True
    assert result["requests_truncated"] is True and result["request_audit_incomplete"] is True
    assert len(attempts(tmp_path / "attempts.log")) == 1
    assert result["attempts"][0]["requests"] == [["POST", "https://example.test/write", True]]
    assert result["attempts"][0]["request_audit_incomplete"] is True


def test_get_only_crash_retry_preserves_both_attempt_logs(fake_worker_pool, crash_script, tmp_path):
    params = params_for(tmp_path, "crash_once")
    result = runtime.run_script(crash_script, params=params, effect_class="read_only")

    assert result["error"] is None and len(result.get("attempts") or []) == 2
    assert result["attempts"][0]["infra_kind"] == "target_crashed"
    assert result["attempts"][0]["requests"] == [] and result["attempts"][1]["requests"] is None
