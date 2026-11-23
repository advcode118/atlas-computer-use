import functools
import http.server
import json
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import urlsplit

import pytest

from atlas import automap, escalation, look, scriptgen, store

FIXTURES = Path(__file__).parent / "fixtures" / "look"
MODEL = "claude-sonnet-5-5"
QUESTION = "What is the default lighting pipeline?"
ANSWER = "Forward Plus"
CODE = "def run(page):\n    return page_title(page)"


class FixtureHandler(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        if urlsplit(self.path).path == "/missing.html":
            self.send_response(404)
            self.send_header("Content-Type", "text/html")
            self.end_headers()
            self.wfile.write(b'<title>Not found</title><nav hidden><a href="/manual.html">Lighting pipeline manual</a></nav>')
        else:
            super().do_GET()


@pytest.fixture(scope="module")
def base():
    handler = functools.partial(FixtureHandler, directory=str(FIXTURES))
    with http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler) as server:
        worker = threading.Thread(target=server.serve_forever, daemon=True)
        worker.start()
        yield f"http://127.0.0.1:{server.server_port}"
        server.shutdown()
        worker.join()


@pytest.fixture
def task(base):
    return {"task": QUESTION, "start_url": base + "/index.html", "id": "local-look"}


def result(data):
    return {"json": data, "usd": 0.0, "latency_s": 0.0}


def actions(monkeypatch, *steps):
    replies = iter(steps)
    calls = []

    def call(model, system, user, **kwargs):
        assert model == MODEL
        calls.append((system, user, kwargs["tag"]))
        return result(next(replies))

    monkeypatch.setattr(scriptgen.llm, "call", call)
    return calls


def move(action, target=""):
    return {"action": action, "target": target, "reason": "fixture evidence"}


def navigator(task):
    return look.Navigator(task, scriptgen.site_of(task), MODEL, lambda *_: None)


@pytest.mark.parametrize("banner,dismissed", [("onetrust", True), ("cookiebot", True), ("generic", True), ("none", False)])
def test_consent_and_hidden_link_ranking(task, monkeypatch, banner, dismissed):
    calls = actions(monkeypatch, move("done"))
    nav = navigator(task)
    nav.navigate(task["start_url"] + f"?banner={banner}", task["start_url"], "fixture")
    assert nav.last.consent_dismissed is dismissed
    assert "Cookie consent" not in nav.last.a11y
    assert "Fixture documentation" in nav.last.a11y
    assert (nav.last.status, nav.last.title) == (200, "Fixture documentation")
    assert nav.last.links[0]["href"].endswith("/manual.html")
    assert nav.last.links[0]["hidden"]
    assert nav.last.links[0]["score"] > nav.last.links[-1]["score"]
    assert "not-the-fixture.invalid" not in calls[0][1]
    assert nav.last.summary()["a11y_chars"] <= 6000


@pytest.mark.parametrize("hops,calls,expected", [(1, 4, (1, 2)), (3, 1, (1, 1)), (0, 4, (0, 1))])
def test_hop_and_call_caps(task, monkeypatch, hops, calls, expected):
    monkeypatch.setenv("ATLAS_LOOK_MAX_HOPS", str(hops))
    monkeypatch.setenv("ATLAS_LOOK_MAX_CALLS", str(calls))
    actions(monkeypatch, move("click", "Lighting pipeline manual"), move("goto", "/index.html"))
    nav = navigator(task)
    nav.navigate(None, task["start_url"], "fixture")
    assert (nav.hops, nav.calls) == expected
    if nav.hops:
        assert nav.last.url.endswith("/manual.html")
        assert nav.steps[0]["ok"]


def test_time_budget_bounds_wait_for_model(task, monkeypatch):
    monkeypatch.setenv("ATLAS_LOOK_BUDGET_S", "2")
    started = threading.Event()
    release = threading.Event()
    returned = threading.Event()

    def slow(*args, **kwargs):
        started.set()
        release.wait(10)
        returned.set()
        return result(move("done"))

    monkeypatch.setattr(scriptgen.llm, "call", slow)
    nav = navigator(task)
    t0 = time.monotonic()
    try:
        nav.navigate(None, task["start_url"], "fixture")
        assert started.is_set()
        assert not returned.is_set()
        assert nav.error == "navigator call exceeded budget"
        assert nav.calls == nav.unreported_calls == 1
        assert time.monotonic() - t0 < 4
        assert nav.fallback() is None
    finally:
        release.set()
        if started.is_set():
            assert returned.wait(2)


@pytest.fixture
def script_env(task, tmp_path, monkeypatch):
    monkeypatch.setenv("ATLAS_LOOK", "1")
    monkeypatch.setenv("ATLAS_WRITES_PARALLEL", "1")
    monkeypatch.setenv("ATLAS_INTENT", "0")
    monkeypatch.setattr(store, "DB", tmp_path / "atlas.db")
    monkeypatch.setattr(store, "EXPORT", tmp_path / "maps")
    monkeypatch.setattr(scriptgen, "OUT", tmp_path / "generated")
    monkeypatch.setattr(scriptgen.drift, "entry_fingerprint", lambda *args: ["fixture"])
    monkeypatch.setattr(scriptgen.siteprobe, "probe", lambda _: {"verdict": "ok"})
    site = scriptgen.site_of(task)
    m = {"site": site, "base_url": task["start_url"], "schema": "atlas/0.1", "connectors": [], "links": [],
         "templates": [{"id": "home", "name": "Home", "patterns": ["/index.html"], "regexes": [r"^/index\.html$"],
                        "fields": [], "lists": [], "kv": []}],
         "pages": [{"url": task["start_url"], "title": "Home", "h1": "Home", "headings": [], "template": "home"}]}
    v = store.save(site, m, None, [], 0.0)
    store.activate(site, v)
    records = []
    monkeypatch.setattr(escalation, "record_escalation", records.append)
    return site, records


def mock_runs(monkeypatch, *runs):
    replies = iter(runs)
    monkeypatch.setattr(scriptgen, "execute", lambda *_args, **_kwargs: dict(next(replies)))


def run_at(url, answer=None, error=None, text=""):
    return {"answer": answer, "error": error, "final_url": url, "final_text": text, "run_s": 0.0}


def write():
    return {"code": CODE, "shape": "default lighting pipeline", "params": {}}


def verify(verdict):
    return {"verdict": verdict, "answer_span": ANSWER, "reason": "fixture verdict"}


@pytest.mark.parametrize("failure,reason", [
    ("script", "script_error"), ("http", "http_error"), ("locator", "locator_timeout"),
    ("verifier", "verifier_fail"), ("unmapped", "unmapped_url"),
])
def test_trigger_conditions(task, base, script_env, monkeypatch, failure, reason):
    url = base + ("/missing.html" if failure == "http" else "/manual.html" if failure == "unmapped" else "/index.html")
    error = {"script": "RuntimeError: broken", "locator": "TimeoutError: Locator.click timed out"}.get(failure)
    mock_runs(monkeypatch, run_at(url, answer=ANSWER if failure == "verifier" else None, error=error, text=ANSWER))
    calls = actions(monkeypatch, write(), *([verify("fail")] if failure == "verifier" else []), move("goto", "/unknown"))
    monkeypatch.setenv("ATLAS_LOOK_MAX_CALLS", "1")
    out = scriptgen.solve_script(task, MODEL, max_writes=1)
    assert out["ladder_rung"] == 4
    assert out["answer"] is None and not out["verified"]
    record, = script_env[1]
    assert record.reason == reason
    assert record.observed["url"] == url
    assert calls[-1][0] == look.NAVIGATOR
    if failure == "http":
        assert record.observed["status"] == 404


@pytest.mark.parametrize("stop", ["external", "signin", "automap"])
def test_external_or_sign_in_never_escalates(task, script_env, monkeypatch, stop):
    if stop == "automap":
        monkeypatch.setattr(store, "get", lambda *_: None)
        monkeypatch.setattr(automap, "ensure_map", lambda *_: (None, {"external": "site_down"}))
        calls = actions(monkeypatch)
    else:
        calls = actions(monkeypatch, write())
        mock_runs(monkeypatch, run_at(task["start_url"], error="SIGN_IN_REQUIRED" if stop == "signin" else "broken"))
        if stop == "external":
            monkeypatch.setattr(scriptgen.siteprobe, "probe",
                                lambda _: {"verdict": "site_down", "status": 503, "title": ""})
    out = scriptgen.solve_script(task, MODEL, max_writes=1)
    assert out["ladder_rung"] == 1
    assert out["look"] == {"calls": 0, "seconds": 0.0, "hops": 0, "steps": []}
    assert len(calls) == (0 if stop == "automap" else 1)
    assert not script_env[1]


def test_rung_two_writes_one_script_saves_shape_and_discovers_pages(task, base, script_env, monkeypatch):
    site, records = script_env
    mock_runs(monkeypatch, run_at(base + "/missing.html"), run_at(base + "/manual.html", ANSWER, text=ANSWER))
    calls = actions(monkeypatch, write(), move("goto", "/manual.html"), move("done"), write(), verify("pass"))
    out = scriptgen.solve_script(task, MODEL, max_writes=1)
    assert out["ladder_rung"] == 2 and out["verified"] and out["answer"] == ANSWER
    assert out["shots"] == 2 and out["look"]["hops"] == 1
    assert calls[3][0] == scriptgen.WRITER and calls[3][2].endswith(":look")
    assert base + "/manual.html" in calls[3][1] and "The default lighting pipeline" in calls[3][1]
    assert len(store.shapes_for(site)) == 1
    assert store.indexed_task(site, QUESTION)["key"] == out["shape_key"]
    assert store.active_version(site) == 1
    draft = store.get(site, 2)
    assert next(v["status"] for v in store.versions(site) if v["version"] == 2) == "candidate"
    assert draft["pages"][-1] == {"url": base + "/manual.html", "title": "Rendering documentation fixture",
                                   "h1": "Lighting pipeline manual", "headings": ["Lighting pipeline manual"],
                                   "template": None}
    assert draft["stale_heal_pending"] == [base + "/manual.html"]
    assert (store.EXPORT / site / "v2.json").exists()
    record, = records
    assert record.task_id == task["id"] and record.task == QUESTION and record.site == site
    assert (record.rung, record.outcome, record.reason) == (2, "script_fixed", "http_error")
    assert record.reason_detail == "shot 1: empty answer"
    assert record.observed["url"] == record.final_url == base + "/manual.html"
    assert record.observed["status"] == 200 and record.observed["a11y_chars"] > 0
    assert record.answer == ANSWER and record.steps == out["look"]["steps"]
    assert record.map_pages_added == 1 and record.calls == 4
    assert record.started_at.endswith("+00:00") and record.seconds == out["look"]["seconds"]
    assert record.extra == {"navigator_calls": 2, "hops": 1}
    nav = navigator(task)
    actions(monkeypatch, move("done"))
    nav.navigate(base + "/manual.html", task["start_url"], "fixture")
    assert look.write_discoveries(site, task["start_url"], nav.pages) == 0
    assert len(store.versions(site)) == 2


@pytest.mark.parametrize("quote,verdict,rung", [(ANSWER, "pass", 3), (ANSWER, "fail", 4),
                                                ("Forward Minus", None, 4), ("Rendering documentation fixture", None, 4)])
def test_fallback_requires_rendered_quote_and_verifier(task, base, script_env, monkeypatch, quote, verdict, rung):
    site, records = script_env
    mock_runs(monkeypatch, run_at(base + "/manual.html", error="first failed"),
              run_at(base + "/manual.html", error="rewrite failed"))
    calls = actions(monkeypatch, write(), move("answer", quote), write(), *([verify(verdict)] if verdict else []))
    out = scriptgen.solve_script(task, MODEL, max_writes=1)
    assert out["ladder_rung"] == rung
    assert out["verified"] is (rung == 3) and not store.shapes_for(site)
    assert store.indexed_task(site, QUESTION) is None
    assert len([system for system, *_ in calls if system == scriptgen.VERIFIER]) == bool(verdict)
    if rung == 3:
        assert out["answer"] == ANSWER and out["fallback_answer"] is True
        assert out["last_run"]["final_url"] == base + "/manual.html"
        assert records[0].outcome == "fallback_answer"
        print(json.dumps({k: out[k] for k in ("answer", "ladder_rung", "look", "fallback_answer")}))
    else:
        assert out["answer"] is None and "fallback_answer" not in out
        assert out["last_run"]["error"].startswith("UNVERIFIED: ")
        assert records[0].outcome == "abstain"


def test_done_can_request_answer_after_rewrite_fails(task, base, script_env, monkeypatch):
    mock_runs(monkeypatch, run_at(base + "/manual.html"), run_at(base + "/manual.html"))
    calls = actions(monkeypatch, write(), move("done"), write(), move("answer", ANSWER), verify("pass"))
    out = scriptgen.solve_script(task, MODEL, max_writes=1)
    assert out["ladder_rung"] == 3
    assert "Answer only, without navigating." in calls[3][1]
    assert out["look"]["calls"] == 2


def test_flag_off_preserves_result_and_model_sequence(task, script_env, monkeypatch):
    monkeypatch.delenv("ATLAS_LOOK")
    monkeypatch.setattr(scriptgen, "time", SimpleNamespace(perf_counter=lambda: 0.0))
    monkeypatch.setattr(scriptgen, "write_file", lambda *args: Path("original.py"))
    run = run_at(task["start_url"], error="broken")
    mock_runs(monkeypatch, run, run)
    calls = actions(monkeypatch, write(), write())
    out = scriptgen.solve_script(task, MODEL, max_writes=2)
    site, records = script_env
    assert out == {
        "arm": "script", "model": MODEL, "answer": None, "shots": 2, "llm_calls": 2, "usd": 0.0, "llm_s": 0.0,
        "ok_run": False, "verified": False, "scripts": ["original.py", "original.py"],
        "errors": ["shot 1: script error: broken", "shot 2: script error: broken"], "map_version": 1, "reuse": None,
        "timing_s": {"map_context": 0.0, "write_llm": 0.0, "exec": 0.0, "browser_run": 0.0, "total": 0.0, "other": 0.0},
        "last_run": {**run, "unverified_answer": None, "error": "UNVERIFIED: shot 2: script error: broken"},
        "latency_s": 0.0,
    }
    assert [system for system, *_ in calls] == [scriptgen.WRITER, scriptgen.WRITER]
    assert "Your previous code:" in calls[1][1]
    assert records == [] and len(store.versions(site)) == 1
