"""wrapper: a saved model-written script runs under the CURRENT runtime (rt.py), whatever runtime it was saved with;
an unrecognised or edited runtime or observation suffix never runs. Local HTTP server and local Chromium only; no
model calls."""
import concurrent.futures
import hashlib
import http.server
import json
import shutil
import subprocess
import threading
from pathlib import Path

import pytest

from atlas import auth, runtime, scriptgen, store

ATLAS = Path(__file__).resolve().parents[1]
LIB = ATLAS / "eval" / "replay_lib.json"
END = "# --- end helpers ---\n"
HEADER = "# Atlas model-written script (shot 1). Task: Read the order status on the shop page.\n"
READ = ("def run(page, params):\n    goto(page, 'https://docs.example/releases')\n"
        "    return read_field(page, 'main .version')")
ORDER = """def run(page, params):
    goto(page, params["url"])
    page.click("#go")
    page.wait_for_timeout(500)
    return page.locator("#s").inner_text()"""


def _lib_texts():
    lib = json.loads(LIB.read_text(encoding="utf-8"))
    return [(sh, "\n\n\n".join(lib["chunks"][h] for h in sh["script"]["chunks"])) for sh in lib["shapes"]]


def _old_parts():
    """(runtime, suffix) as the committed replay library embeds them: rt.py of f90487f (21 Nov), from before
    COMMIT_GUARD_JS, the download sandbox and ATLAS_ACTION_TIMEOUT_MS."""
    body = _lib_texts()[0][1].partition("\n")[2]
    return body[:body.index(END) + len(END)], body[body.rindex("\n\n\n_OBS_JS = "):]


def _write(d: Path, payload: str, rt: str, suffix: str, newline: str = "\n", header: str = HEADER) -> Path:
    d.mkdir(parents=True, exist_ok=True)
    p = d / "order_status_0a1b2c3d.py"
    p.write_bytes((header + rt + "\n\n" + payload + suffix).replace("\n", newline).encode("utf-8"))
    return p


@pytest.fixture
def cache(tmp_path, monkeypatch):
    monkeypatch.setattr(store, "SCRIPT_CACHE", tmp_path / "cache")
    monkeypatch.delenv("ATLAS_REWRAP", raising=False)
    return tmp_path / "cache"


def test_replay_lib_scripts_are_on_a_known_older_runtime():
    from atlas import wrapper
    texts = _lib_texts()
    assert len(texts) == 52
    for sh, text in texts:
        body = text.partition("\n")[2]
        # the runtime the brief names: sha256 of the embedded rt.py before its end-of-helpers line
        assert hashlib.sha256(body[:body.index(END)].encode()).hexdigest().startswith("4ba72c2de6")
        w = wrapper.split(text)
        assert (w.kind, w.runtime_current, w.suffix_current) == (wrapper.HISTORICAL, False, True), sh["site"]
        assert w.runtime_label.startswith("f90487f"), w.runtime_label
        assert w.payload == text.split(END)[-1].split("_OBS_JS =")[0].strip()  # scriptgen._code_of's reading


def test_current_layout_matches_scriptgen(tmp_path, monkeypatch):
    from atlas import wrapper
    assert wrapper.MODEL_HEADER == scriptgen._MODEL_HEADER
    assert scriptgen.RT.endswith(END) and scriptgen.RT.count(END) == 1
    sg_src = (ATLAS / "atlas" / "scriptgen.py").read_text(encoding="utf-8")
    assert wrapper.suffix_of(sg_src) == scriptgen._MODEL_SUFFIX  # the history generator's formula is today's
    monkeypatch.setattr(scriptgen, "OUT", tmp_path / "generated")
    p = scriptgen.write_file("docs.example", "Read the current release.", READ, 2)
    w = wrapper.split(p.read_text(encoding="utf-8"))
    assert (w.kind, w.payload) == (wrapper.CURRENT, READ)
    assert w.payload == scriptgen.model_payload(p.read_text(encoding="utf-8"))


def test_history_covers_every_older_runtime_in_git():
    """rt_history.json must list every rt.py / suffix version in this checkout's history (except today's): change rt.py
    or the observation suffix and forget to regenerate it, and scripts saved before the change would stop running."""
    from atlas import wrapper
    repo = ATLAS.parent
    if shutil.which("git") is None:
        pytest.skip("no git")
    shallow = subprocess.run(["git", "rev-parse", "--is-shallow-repository"], cwd=repo, capture_output=True, text=True)
    if shallow.returncode or shallow.stdout.strip() != "false":
        pytest.skip("no full git history here")
    got, reg = wrapper.build_history(repo), wrapper.history()
    assert reg == {"runtimes": got["runtimes"], "suffixes": got["suffixes"]}, \
        "rt_history.json must exactly match the fresh git reconstruction (hash, first commit and date); run: " \
        "python -m atlas.wrapper history --write"
    assert len(reg["runtimes"]) >= 20 and len(reg["suffixes"]) >= 2


# --- a script saved under the 21 Nov runtime clicks "Place order" on a local shop -------------------------------

PAGE = b"""<html><body><h1>Basket</h1><p id=s>basket open</p>
<form method=post action=/order><input type=hidden name=sku value=42>
<button id=go type=submit>Place order</button></form></body></html>"""


class _Shop(http.server.BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _send(self, body: bytes):
        self.send_response(200)
        self.send_header("Content-Type", "text/html")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        self._send(PAGE)

    def do_POST(self):
        self.rfile.read(int(self.headers.get("Content-Length") or 0))
        self.server.posts.append(self.path)
        self._send(b"<html><body><p id=s>ORDER PLACED</p></body></html>")


@pytest.fixture()
def shop():
    s = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Shop)
    s.posts = []
    threading.Thread(target=s.serve_forever, daemon=True).start()
    yield s
    s.shutdown()


@pytest.mark.parametrize("mode", ["cold", "warm"])
def test_old_runtime_script_runs_under_current_commit_guard(tmp_path, monkeypatch, cache, shop, mode):
    pytest.importorskip("playwright.sync_api")
    rt, suffix = _old_parts()
    assert "COMMIT_GUARD_JS" not in rt  # the saved runtime itself would let the click through
    path = _write(tmp_path / "lib", ORDER, rt, suffix)
    monkeypatch.delenv("ATLAS_COMMIT_GUARD", raising=False)
    monkeypatch.setenv("ATLAS_WORKER", "1" if mode == "warm" else "0")
    pool = runtime._Pool()
    monkeypatch.setattr(runtime, "WORKER", pool)
    try:
        res = runtime.run_script(str(path), timeout=60, params={"url": f"http://127.0.0.1:{shop.server_port}/basket"})
    finally:
        pool.kill()
    assert bool(res.get("warm")) == (mode == "warm"), res
    assert res["answer"] is None and (res.get("error") or "").startswith("COMMIT_BLOCKED"), res
    assert shop.posts == []  # the order never reached the shop


def test_both_run_paths_get_the_rewrapped_file(tmp_path, monkeypatch, cache):
    from atlas import wrapper
    rt, suffix = _old_parts()
    path = _write(tmp_path / "lib", READ, rt, suffix)
    seen = {}

    class _FakePool:
        def run(self, p, env, timeout):
            seen["warm"] = p
            return {"answer": "1.0"}

    def _fake_cold(argv, **kw):
        seen["cold"] = argv[-1]
        return subprocess.CompletedProcess(argv, 0, 'ATLAS_RESULT {"answer": "1.0"}\n', "")

    monkeypatch.setattr(runtime, "WORKER", _FakePool())
    monkeypatch.setattr(runtime.subprocess, "run", _fake_cold)
    monkeypatch.setenv("ATLAS_WORKER", "1")
    assert runtime.run_script(str(path))["warm"] is True
    monkeypatch.setenv("ATLAS_WORKER", "0")
    assert runtime.run_script(str(path))["answer"] == "1.0"
    for ran in (seen["warm"], seen["cold"]):
        src = Path(ran).read_text(encoding="utf-8")
        assert Path(ran).resolve().parent == (cache / "rewrap").resolve()
        assert src.startswith(wrapper.REWRAPPED_HEADER + scriptgen.RT)
        assert "COMMIT_GUARD_JS" in src and scriptgen._MODEL_PREFIX in src
        assert src.endswith(READ + scriptgen._MODEL_SUFFIX)
        assert HEADER not in src  # the rewrapped file never copies the editable task header


# --- refusals ----------------------------------------------------------------------------------------------------

def _no_run(monkeypatch):
    ran = []
    monkeypatch.setattr(runtime, "_run_script", lambda *a, **k: ran.append(a) or {"answer": "RAN"})

    def _no_cookies(key):
        raise AssertionError("a refused script must not get the signed-in state file")
    monkeypatch.setattr(auth, "state_file", _no_cookies)
    return ran


@pytest.mark.parametrize("where", ["runtime", "suffix", "current runtime"])
def test_tampered_runtime_refused_and_flagged(tmp_path, monkeypatch, cache, where):
    from atlas import wrapper
    from eval import gate_audit
    rt, suffix = _old_parts()
    if where == "runtime":
        rt = rt.replace('UA = "Mozilla/5.0', 'UA = "Mozilla/5.1', 1)  # one byte
    elif where == "suffix":
        suffix = suffix.replace("main(_run_obs)", "main(run)", 1)  # one line
    else:
        rt = scriptgen.RT.replace("COMMIT_GUARD_JS = r", "COMMIT_GUARD_JS = '' and r", 1)
    path = _write(tmp_path / "lib", READ, rt, suffix)
    ran = _no_run(monkeypatch)
    res = runtime.run_script(str(path), key="shop.example#member", params={})
    assert res["answer"] is None and res["error"].startswith("UNKNOWN_RUNTIME: "), res
    assert ran == [] and not (cache / "rewrap").exists()
    with pytest.raises(wrapper.Refused) as e:
        wrapper.rewrap(path)
    assert e.value.code == "UNKNOWN_RUNTIME"
    # the gate audit flags the same file
    monkeypatch.setattr(store, "DB", tmp_path / "audit.db")
    monkeypatch.setattr(store, "DB_URL", None)
    store.save_shape("shop.example", "order status", "docs", {}, str(path), {}, "Read the order status.")
    rep = gate_audit.audit_stored()
    assert rep["scripts_checked"] == 1 and len(rep["violations"]) == 1
    assert rep["violations"][0]["why"].startswith("unrecognised " + ("observation suffix" if where == "suffix"
                                                                      else "runtime"))


def test_old_payload_that_rebinds_a_newer_runtime_name_is_refused(tmp_path, monkeypatch, cache):
    """Under the 21 Nov runtime COMMIT_GUARD_JS did not exist, so a payload could bind it; under today's runtime that
    would blank the commit guard. Today's guard runs before an old payload is put under today's runtime."""
    from atlas import wrapper
    rt, suffix = _old_parts()
    path = _write(tmp_path / "lib", 'COMMIT_GUARD_JS = "0"\n\n\n' + READ, rt, suffix)
    ran = _no_run(monkeypatch)
    res = runtime.run_script(str(path), key="shop.example", params={})
    assert res["answer"] is None and res["error"].startswith("REWRAP_GUARD: "), res
    assert "COMMIT_GUARD_JS" in res["error"] and ran == []
    assert wrapper.split(path.read_text(encoding="utf-8")).kind == wrapper.HISTORICAL


@pytest.mark.parametrize("header", [
    "\n" + HEADER,  # header pushed to line 2
    HEADER.replace("Task: ", "Task: x\rimport os\r# "),  # a bare CR is a newline to Python
])
def test_displaced_or_split_header_is_refused(tmp_path, monkeypatch, cache, header):
    rt, suffix = _old_parts()
    path = _write(tmp_path / "lib", READ, rt, suffix, header=header)
    ran = _no_run(monkeypatch)
    assert runtime.run_script(str(path))["error"].startswith("UNKNOWN_RUNTIME: ")
    assert ran == []


def test_rewrap_content_addressed_idempotent(tmp_path, monkeypatch, cache):
    from atlas import wrapper
    rt, suffix = _old_parts()
    old = _write(tmp_path / "a", READ, rt, suffix)
    want = (wrapper.REWRAPPED_HEADER + scriptgen.RT + "\n\n" + READ + scriptgen._MODEL_SUFFIX).encode("utf-8")
    first = wrapper.rewrap(old)
    assert Path(first).parent == cache / "rewrap" and Path(first).read_bytes() == want
    assert hashlib.sha256(want).hexdigest()[:20] in Path(first).name
    assert wrapper.rewrap(old) == first  # idempotent
    assert wrapper.rewrap(str(old)) == first
    # the same script saved with CRLF line ends, or with a BOM, lands on the same cache file
    assert wrapper.rewrap(_write(tmp_path / "b", READ, rt, suffix, newline="\r\n")) == first
    bom = tmp_path / "c" / old.name
    bom.parent.mkdir()
    bom.write_bytes(b"\xef\xbb\xbf" + old.read_bytes())
    assert wrapper.rewrap(bom) == first
    # a cache file edited on disk is rewritten before it is handed out
    Path(first).write_text("print('edited')\n", encoding="utf-8")
    assert wrapper.rewrap(old) == first and Path(first).read_bytes() == want
    assert list((cache / "rewrap").iterdir()) == [Path(first)]  # no temp files left behind
    # a current-runtime model script is also inspected and executed only as content-addressed bytes
    monkeypatch.setattr(scriptgen, "OUT", tmp_path / "generated")
    cur = scriptgen.write_file("docs.example", "Read the current release.", READ, 1)
    cur_ran = Path(wrapper.rewrap(cur))
    assert cur_ran != cur and cur_ran.parent == cache / "rewrap"
    assert cur_ran.read_bytes() == want
    # plain scripts need an explicit trusted plain-script caller; unreadable files always fail closed
    plain = tmp_path / "plain.py"
    plain.write_text("print('legacy')\n", encoding="utf-8")
    with pytest.raises(wrapper.Refused) as e:
        wrapper.rewrap(plain)
    assert e.value.code == "UNTRUSTED_PLAIN"
    assert wrapper.rewrap(plain, trusted_plain=True) == str(plain)
    with pytest.raises(wrapper.Refused) as e:
        wrapper.rewrap(tmp_path / "missing.py")
    assert e.value.code == "SCRIPT_UNREADABLE"


def test_kill_switch_refuses_old_runtimes_instead_of_running_them(tmp_path, monkeypatch, cache):
    """ATLAS_REWRAP=0 turns rewrapping off. It does NOT bring back the old behaviour (running the saved, older runtime,
    which has no commit guard): a script on an older runtime is refused. Current-runtime and non-model scripts run as
    saved; unrecognised wrappers stay refused."""
    from atlas import wrapper
    monkeypatch.setenv("ATLAS_REWRAP", "0")
    rt, suffix = _old_parts()
    old = _write(tmp_path / "a", READ, rt, suffix)
    with pytest.raises(wrapper.Refused) as e:
        wrapper.rewrap(old)
    assert e.value.code == "LEGACY_RUNTIME" and not (cache / "rewrap").exists()
    ran = _no_run(monkeypatch)
    assert runtime.run_script(str(old))["error"].startswith("LEGACY_RUNTIME: ") and ran == []
    bad = _write(tmp_path / "b", READ, rt.replace("import json", "import json  # x", 1), suffix)
    assert runtime.run_script(str(bad))["error"].startswith("UNKNOWN_RUNTIME: ") and ran == []
    monkeypatch.setattr(scriptgen, "OUT", tmp_path / "generated")
    cur = scriptgen.write_file("docs.example", "Read the current release.", READ, 1)
    plain = tmp_path / "plain.py"
    plain.write_text("print('legacy')\n", encoding="utf-8")
    assert Path(wrapper.rewrap(cur)).parent == cache / "rewrap"
    assert wrapper.rewrap(plain, trusted_plain=True) == str(plain)
    monkeypatch.setenv("ATLAS_REWRAP", "1")
    assert Path(wrapper.rewrap(old)).parent == cache / "rewrap"


@pytest.mark.parametrize("kind", ["missing", "undecodable"])
def test_missing_or_undecodable_script_fails_closed(tmp_path, monkeypatch, cache, kind):
    """A file that cannot be read as UTF-8 is never handed to the Python runner as its original unchecked path."""
    from atlas import wrapper
    path = tmp_path / "missing.py"
    if kind == "undecodable":
        path = tmp_path / "bad.py"
        path.write_bytes(b"\xff\xfe\x00x")
    ran = _no_run(monkeypatch)
    res = runtime.run_script(str(path))
    assert res["answer"] is None and res["error"].startswith("SCRIPT_UNREADABLE: "), res
    assert ran == []
    with pytest.raises(wrapper.Refused) as e:
        wrapper.rewrap(path)
    assert e.value.code == "SCRIPT_UNREADABLE"


def test_stripped_wrapper_markers_never_run_as_plain_model_payload(tmp_path, monkeypatch, cache):
    """A saved model payload with its wrapper markers stripped is plain Python only to a trusted plain caller —
    and model-script callers never get that trust."""
    path = tmp_path / "stripped.py"
    path.write_text(READ + "\n", encoding="utf-8")
    ran = _no_run(monkeypatch)
    res = runtime.run_script(str(path))
    assert res["error"].startswith("UNTRUSTED_PLAIN: ") and ran == []
    res = runtime.run_script(str(path), trusted_plain=True, require_model_wrapper=True)
    assert res["error"].startswith("UNKNOWN_RUNTIME: ") and ran == []
    res = runtime.run_script(str(path), trusted_plain=True)
    assert res["answer"] == "RAN" and Path(ran[0][0]) == path


def test_current_payload_is_guarded_and_only_content_addressed_bytes_run(tmp_path, monkeypatch, cache):
    """CURRENT is not trusted either: a payload edited after writing is guarded again, and even a clean current
    script executes the inspected immutable cache bytes rather than the editable original path."""
    from atlas import wrapper
    monkeypatch.setattr(scriptgen, "OUT", tmp_path / "generated")
    bad = scriptgen.write_file("docs.example", "Read the current release.", READ, 1)
    bad.write_text(bad.read_text(encoding="utf-8").replace(READ, "import os\n\n" + READ, 1), encoding="utf-8")
    with pytest.raises(wrapper.Refused) as e:
        wrapper.rewrap(bad, task="Read the current release.", site="docs.example")
    assert e.value.code == "REWRAP_GUARD" and "os" in e.value.why

    good = scriptgen.write_file("docs.example", "Read the current release.", READ, 2)
    ran = _no_run(monkeypatch)
    res = runtime.run_script(str(good), task="Read the current release.", site="docs.example")
    assert res["answer"] == "RAN"
    executed = Path(ran[0][0])
    assert executed != good and executed.parent == cache / "rewrap"
    src = executed.read_text(encoding="utf-8")
    assert src.startswith(wrapper.REWRAPPED_HEADER + scriptgen.RT)
    assert src.endswith(READ + scriptgen._MODEL_SUFFIX)


def test_rewrapped_header_is_fixed_and_task_text_cannot_inject_coding(tmp_path, monkeypatch, cache):
    from atlas import wrapper
    monkeypatch.setattr(scriptgen, "OUT", tmp_path / "generated")
    task = "Read the release # coding: utf-16 with a made-up encoding"
    path = scriptgen.write_file("docs.example", task, READ, 1)
    assert "# coding: utf-16" in path.read_text(encoding="utf-8").splitlines()[0]
    out = Path(wrapper.rewrap(path, task=task, site="docs.example"))
    data = out.read_bytes()
    assert data.startswith(b"# -*- coding: utf-8 -*-\n# Atlas rewrapped model script\n")
    assert task.encode("utf-8") not in data and b"# Atlas model-written script" not in data


def test_editable_header_task_cannot_authorize_a_credential_fill(tmp_path, monkeypatch, cache):
    """guard() receives the caller's trusted task, never the editable first-line task: a header naming a password
    does not authorize that password unless the real task did."""
    from atlas import wrapper
    monkeypatch.setattr(scriptgen, "OUT", tmp_path / "generated")
    secret_task = "Register with user name alexexample and password hunter2, then report the confirmation."
    payload = ("def run(page, params):\n"
               "    page.fill('input[name=password]', 'hunter2')\n"
               "    return page_title(page)")
    path = scriptgen.write_file("docs.example", secret_task, payload, 1)
    assert "hunter2" in path.read_text(encoding="utf-8").splitlines()[0]
    with pytest.raises(wrapper.Refused) as e:
        wrapper.rewrap(path, task="Read the documentation.", site="docs.example")
    assert e.value.code == "REWRAP_GUARD" and "credentials" in e.value.why
    assert Path(wrapper.rewrap(path, task=secret_task, site="docs.example")).parent == cache / "rewrap"


def test_rewrap_checks_off_site_urls_with_trusted_site(tmp_path, monkeypatch, cache):
    from atlas import wrapper
    monkeypatch.setattr(scriptgen, "OUT", tmp_path / "generated")
    task = "Read the documentation."
    payload = ("def run(page, params):\n"
               "    goto(page, 'https://evil.example/releases')\n"
               "    return page_title(page)")
    path = scriptgen.write_file("docs.example", task, payload, 1)
    with pytest.raises(wrapper.Refused) as e:
        wrapper.rewrap(path, task=task, site="docs.example")
    assert e.value.code == "REWRAP_GUARD" and "evil.example" in e.value.why


def test_cache_publication_is_safe_under_concurrent_publishers_and_readers(tmp_path, monkeypatch, cache):
    """Many threads publishing and reading the same content-addressed file all see either no file or the complete
    expected bytes; no temp file or torn content is left behind."""
    from atlas import wrapper
    text = wrapper.REWRAPPED_HEADER + scriptgen.RT + "\n\n" + READ + scriptgen._MODEL_SUFFIX
    data = text.encode("utf-8")
    barrier = threading.Barrier(8)

    def publish_and_read(_):
        barrier.wait()
        path = wrapper._cache(text, "stress.py")
        assert path.read_bytes() == data
        with path.open("rb") as f:
            assert f.read() == data
        return str(path)

    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
        paths = list(pool.map(publish_and_read, range(64)))
    assert len(set(paths)) == 1
    assert Path(paths[0]).read_bytes() == data
    assert not list((cache / "rewrap").glob("*.tmp"))


HOST_READ = ("def run(page, params):\n    goto(page, 'https://old.example/account')\n"
             "    return read_field(page, 'main .status')")
HOST_CREDENTIAL = ("def run(page, params):\n    goto(page, 'https://old.example/account')\n"
                   "    page.fill('input[name=password]', 'hunter2')\n    return page_title(page)")
HOST_OFFSITE = ("def run(page, params):\n    goto(page, 'https://evil.example/account')\n"
                "    return page_title(page)")


def _host_intent_run(tmp_path, monkeypatch, path):
    """Run solve_script far enough to reach the moved-host intent path, with all network/model/browser edges fake."""
    from atlas import automap, scriptgen as sg

    monkeypatch.setattr(store, "DB", tmp_path / "intent.db")
    monkeypatch.setattr(store, "DB_URL", None)
    monkeypatch.setenv("ATLAS_INTENT", "1")
    monkeypatch.delenv("ATLAS_LOOK", raising=False)
    entry = {"key": "shape1", "path": str(path), "fixed": {}, "shape": "order status", "answer_sig": {}}
    calls = {"preflight": [], "retarget": []}

    def candidate(task, site, shapes):
        assert shapes is None
        return entry, {}, "host", "old.example"

    def preflight(*args):
        calls["preflight"].append(args)
        return False, set(), "stop"

    def retarget(*args):
        calls["retarget"].append(args)
        return args[0]

    monkeypatch.setattr(sg.drift, "intent_candidate", candidate)
    monkeypatch.setattr(sg.drift, "preflight", preflight)
    monkeypatch.setattr(sg.drift, "retarget", retarget)
    monkeypatch.setattr(automap, "ensure_map", lambda site, start: (None, {"error": "no map"}))
    task = {"id": "intent", "site": "new.example", "start_url": "https://new.example/",
            "task": "Read the order status on the shop page."}
    return sg.solve_script(task, "none", reuse=True, legacy=False), calls


@pytest.mark.parametrize("kind", ["unknown_runtime", "plain", "guard", "offsite"])
def test_try_intent_validates_the_original_saved_script_before_preflight_or_retarget(tmp_path, monkeypatch, kind):
    """A tampered, unwrapped, unsafe or off-site saved artifact is rejected before its entry URL is fetched or its
    payload is retargeted onto a moved host."""
    rt, suffix = _old_parts()
    payload = HOST_READ
    if kind == "unknown_runtime":
        rt = rt.replace("import json", "import json  # edited", 1)
    elif kind == "guard":
        payload = HOST_CREDENTIAL
    elif kind == "offsite":
        payload = HOST_OFFSITE
    if kind == "plain":
        path = tmp_path / "plain.py"
        path.write_text(HOST_READ + "\n", encoding="utf-8")
    else:
        path = _write(tmp_path / "lib", payload, rt, suffix)

    out, calls = _host_intent_run(tmp_path, monkeypatch, path)

    assert calls == {"preflight": [], "retarget": []}
    why = "\n".join(out["errors"])
    assert "intent shape1 invalid:" in why
    if kind == "unknown_runtime":
        assert "unrecognised runtime" in why
    elif kind == "plain":
        assert "plain script where a wrapped model-written script was required" in why
    elif kind == "guard":
        assert "credentials" in why
    else:
        assert "URL(s) not on old.example" in why


def test_try_intent_preflight_receives_the_validated_payload(tmp_path, monkeypatch):
    """For a recognised clean artifact, preflight sees exactly wrapper.split's payload — not a best-effort slice."""
    rt, suffix = _old_parts()
    path = _write(tmp_path / "lib", HOST_READ, rt, suffix)

    out, calls = _host_intent_run(tmp_path, monkeypatch, path)

    assert len(calls["preflight"]) == 1
    args = calls["preflight"][0]
    assert args[2] == HOST_READ
    assert args[4:] == ("host", "old.example")
    assert calls["retarget"] == []
    assert "intent shape1: stop" in out["errors"]


def test_try_intent_host_respects_the_rewrap_kill_switch_before_retargeting(tmp_path, monkeypatch):
    """ATLAS_REWRAP=0 must not be bypassed by copying a historical moved-host payload into a current wrapper."""
    rt, suffix = _old_parts()
    path = _write(tmp_path / "lib", HOST_READ, rt, suffix)
    monkeypatch.setenv("ATLAS_REWRAP", "0")

    out, calls = _host_intent_run(tmp_path, monkeypatch, path)

    assert calls == {"preflight": [], "retarget": []}
    assert any("LEGACY_RUNTIME" in e and "ATLAS_REWRAP=0" in e for e in out["errors"])


def test_replay_visit_forwards_trusted_task_context(tmp_path, monkeypatch):
    from eval import dev3, replay_visit

    path = tmp_path / "saved.py"
    path.write_text("# saved\n", encoding="utf-8")
    task = {"id": "t", "kind": "form", "site": "docs.example",
            "task": "Register with user name alexexample and password hunter2, then report the confirmation."}
    seen = {}

    def execute(*args, **kwargs):
        seen["args"] = args
        seen["kwargs"] = kwargs
        return {"answer": "ok", "wall_s": 0.1}

    monkeypatch.setattr(replay_visit.store, "verified_script", lambda site, task_text: str(path))
    monkeypatch.setattr(replay_visit, "execute", execute)
    monkeypatch.setattr(replay_visit, "grounding", lambda res, site: None)
    monkeypatch.setattr(dev3, "grade", lambda task, run: {"pass": True})

    row = replay_visit.replay_one(task)

    assert row["replayed"] is True
    assert seen["args"] == (path,)
    assert seen["kwargs"]["key"] == "docs.example"
    assert seen["kwargs"]["task"] == task["task"]
    assert seen["kwargs"]["site"] == "docs.example"


def test_replay_bench_precompile_forwards_trusted_task_context(tmp_path, monkeypatch):
    from eval import replay_bench

    script = tmp_path / "saved.py"
    script.write_text("# saved\n", encoding="utf-8")
    task = {"id": "t", "kind": "form", "site": "docs.example", "start_url": "https://docs.example/",
            "task": "Register with user name alexexample and password hunter2, then report the confirmation."}
    ix = {"path": str(script), "params": {"name": "alexexample"}}
    seen = {}

    def execute(*args, **kwargs):
        seen["args"] = args
        seen["kwargs"] = kwargs
        return {"answer": "ok", "final_url": "https://docs.example/done"}

    monkeypatch.setattr(replay_bench.store, "indexed_task", lambda site, task_text: ix)
    monkeypatch.setattr(replay_bench.store, "get", lambda site: {"site": site})
    monkeypatch.setattr(replay_bench.store, "compiled_for", lambda site, task_text: False)
    monkeypatch.setattr(replay_bench.sg, "execute", execute)
    monkeypatch.setattr(replay_bench.sg, "reuse_check", lambda *args, **kwargs: None)
    monkeypatch.setattr(replay_bench.sg, "maybe_compile", lambda *args, **kwargs: None)

    assert replay_bench._precompile([task], wide=False) == {}
    assert seen["args"] == (script,)
    assert seen["kwargs"]["key"] == "docs.example"
    assert seen["kwargs"]["params"] == {"name": "alexexample"}
    assert seen["kwargs"]["task"] == task["task"]
    assert seen["kwargs"]["site"] == "docs.example"
