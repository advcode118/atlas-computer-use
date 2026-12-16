"""Start-URL-aware exact indexing and patched multi-page replay regressions."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from atlas import store  # noqa: E402
from atlas import scriptgen as sg  # noqa: E402
from atlas.compass import actions_api  # noqa: E402

SITE = "python.org"
TASK = "List the files in this Python release directory."
U38 = "https://python.org/ftp/python/3.8.0/"
U39 = "https://python.org/ftp/python/3.9.0/"
DONOR_CODE = ("def run(page, params):\n"
              "    goto(page, 'https://python.org/ftp/python/3.8.0/')\n"
              "    return read_field(page, 'a')")


def _map():
    return {"site": SITE, "base_url": f"https://{SITE}/", "version": 1,
            "templates": [{"id": "dir", "patterns": ["/ftp/python/{version}/"],
                           "regexes": [r"^/ftp/python/[^/]+/$"], "fields": [], "lists": [], "kv": []}],
            "connectors": [], "site_actions": [], "pages": [], "links": []}


def test_patched_multipage_step_is_indexed_by_start_url_and_replays_exact(monkeypatch, tmp_path):
    monkeypatch.setattr(store, "DB", tmp_path / "store.db")
    monkeypatch.setattr(store, "DB_URL", None)
    monkeypatch.setattr(store, "SCRIPT_CACHE", tmp_path / "script-cache")
    monkeypatch.setattr(sg, "OUT", tmp_path / "gen")
    monkeypatch.setenv("ATLAS_HTTP", "0")
    monkeypatch.setattr(store, "get", lambda site, version=None: _map())
    monkeypatch.setattr(sg, "map_context", lambda *a, **k: "MAP")
    monkeypatch.setattr(sg, "final_template", lambda m, url: "dir")
    c = store.conn()
    c.execute("INSERT INTO active VALUES (?, 1, 'now', 'test')", (SITE,))
    c.commit()

    donor_path = tmp_path / "donor.py"
    donor_path.write_text(DONOR_CODE, encoding="utf-8")
    donor_sig = {**sg.answer_sig("Python-3.8.0.tgz"), "_start_url": U38, "_final_url": U38}
    step_contract = {"task_kind": "extract_value", "effect_class": "read_only", "auth_state": "anon",
                     "start_url": U38}
    donor_key = store.save_shape(SITE, "files in release directory", "dir", {}, str(donor_path), donor_sig, TASK,
                                 step_contract=step_contract)
    assert store.index_task(SITE, TASK, donor_key, {}, donor_sig, start_url=U38) is True

    calls = []

    def fake_llm(model, system, user, **kw):
        if system is sg.MATCHER:
            calls.append("match")
            return {"json": {"key": donor_key, "params": {}, "reason": "same shape"}, "text": "", "usd": 0.001,
                    "latency_s": 0.01}
        if system is sg.PATCHER:
            calls.append("patch")
            return {"json": {"edits": [{"op": "replace", "step": 1,
                                        "code": "goto(page, 'https://python.org/ftp/python/3.9.0/')"}]},
                    "text": "", "usd": 0.004, "latency_s": 0.01}
        if system is sg.VERIFIER:
            calls.append("verify")
            return {"json": {"verdict": "pass", "answer_span": "", "reason": "grounded", "next": ""},
                    "text": "", "usd": 0.005, "latency_s": 0.01}
        calls.append("write")
        return {"json": {}, "text": "", "usd": 0.01, "latency_s": 0.01}

    def fake_execute(path, key=None, params=None, **kw):
        src = Path(path).read_text(encoding="utf-8")
        if "3.9.0" in src:
            return {"answer": "Python-3.9.0.tgz", "error": None, "final_url": U39,
                    "final_text": "Python-3.9.0.tgz release file", "full_text": "Python-3.9.0.tgz release file",
                    "final_links": [], "requests": [], "evidence": [], "downloads": [], "run_s": 0.01}
        return {"answer": None, "error": "TimeoutError: release file not found", "final_url": U38,
                "final_text": "Python-3.8.0.tgz release file", "full_text": "Python-3.8.0.tgz release file",
                "final_links": [], "requests": [], "evidence": [], "downloads": [], "run_s": 0.01}

    monkeypatch.setattr(sg.llm, "call", fake_llm)
    monkeypatch.setattr(sg, "execute", fake_execute)

    task = {"id": "m1-step2", "site": SITE, "start_url": U39, "task": TASK, "task_kind": "extract_value"}
    first = sg.solve_script(task, "model", reuse=True, legacy=False)
    assert first["verified"] is True and first["reuse"] == "patched" and first["answer"] == "Python-3.9.0.tgz"
    assert calls == ["match", "patch", "verify"]
    assert store.indexed_task(SITE, TASK, start_url=U38)["params"] == {}
    assert store.indexed_task(SITE, TASK, start_url=U39)["answer_sig"]["_start_url"] == U39
    variant_key = store.indexed_task(SITE, TASK, start_url=U39)["key"]
    assert variant_key != donor_key
    variant_shape = next(s for s in store.shapes_for(SITE) if s["key"] == variant_key)
    assert variant_shape["step_contract"]["start_url"] == U39
    signature = actions_api.signature_from_shape(SITE, variant_shape, bindings=store.shape_bindings(SITE))
    assert signature is not None and signature["start_url_template"] == U39

    calls.clear()
    second = sg.solve_script(task, "model", reuse=True, legacy=False)
    assert second["verified"] is True and second["reuse"] == "exact" and second["answer"] == "Python-3.9.0.tgz"
    assert second["llm_calls"] == 0 and calls == []
