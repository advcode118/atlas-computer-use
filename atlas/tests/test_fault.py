"""Site state vs our failures: siteprobe verdicts, auto-map on first contact, stop repairing on a down site,
<title> accepted as page text, and a task-given password allowed by prompt and guard (offline, no spend)."""
import json

import pytest

from atlas import automap, siteprobe, store
from atlas import scriptgen as sg


@pytest.mark.parametrize("status,title,want", [
    (200, "Table of Contents", "ok"),
    (521, "fileformat.info | 521: Web server is down", "site_down"),
    (503, "", "site_down"),
    (403, "Just a moment...", "bot_challenge"),
    (202, "Robot Challenge Screen", "bot_challenge"),
    (403, "Forbidden", "refused"),
    (None, "", "ok"),
])
def test_verdict(status, title, want):
    assert siteprobe.verdict(status, title) == want


def test_refused_is_not_external_but_down_is():
    assert siteprobe.external_reason({"verdict": "refused", "status": 403, "title": "", "error": ""}) is None
    assert siteprobe.external_reason({"verdict": "site_down", "status": 521, "title": "x", "error": ""}).startswith("site_down")


def test_real_probe_parses_title_and_caches(monkeypatch):
    import importlib
    real = importlib.reload(siteprobe)  # undo the conftest stub for this one test
    calls = []
    f = lambda u: calls.append(u) or (521, "<html><title>x | 521: Web server is down</title>")
    a = real.probe("https://down.example/", fetch=f)
    b = real.probe("https://down.example/", fetch=f)
    assert a["verdict"] == "site_down" and a["title"].endswith("Web server is down") and b is a and len(calls) == 1


def _db(tmp_path, monkeypatch):
    monkeypatch.setattr(store, "DB", tmp_path / "a.db")
    monkeypatch.setattr(store, "DB_URL", None, raising=False)
    monkeypatch.setattr(store, "EXPORT", tmp_path / "maps")
    monkeypatch.setattr(store, "EXPORT_PRIVATE", tmp_path / "private")


def test_ensure_map_maps_an_unmapped_site(tmp_path, monkeypatch):
    _db(tmp_path, monkeypatch)
    monkeypatch.setattr("atlas.sites.register", lambda site, cfg: None)
    m = {"site": "new.example", "base_url": "https://new.example/", "templates": [], "pages": [], "links": []}

    def fake_mapper(site):
        v = store.save(site, m, None, [], 0.0)
        store.activate(site, v)
        return {"cost": 0.0}
    monkeypatch.setattr(store, "reindex", lambda *a: None)
    got, info = automap.ensure_map("new.example", "https://new.example/", mapper=fake_mapper)
    assert got and got["site"] == "new.example" and info["mapped"] and not info["external"]


def test_ensure_map_reports_a_down_site_as_external_and_does_not_crawl(tmp_path, monkeypatch):
    _db(tmp_path, monkeypatch)
    monkeypatch.setattr(siteprobe, "probe", lambda url, **k: {"url": url, "status": 521, "title": "521: Web server is down",
                                                           "verdict": "site_down", "error": ""})
    called = []
    got, info = automap.ensure_map("down.example", "https://down.example/", mapper=lambda s: called.append(s))
    assert got is None and info["external"].startswith("site_down") and not called


def test_crawl_that_only_saw_a_challenge_is_external(tmp_path, monkeypatch):
    from atlas import mapper
    monkeypatch.setattr(mapper, "DATA", tmp_path)
    (tmp_path / "crawl_cf.example.json").write_text(json.dumps({"pages": [{"status": 403, "title": "Just a moment..."}]}))
    assert automap._crawl_block("cf.example").startswith("bot_challenge")
    (tmp_path / "crawl_ok.example.json").write_text(json.dumps({"pages": [{"status": 403, "title": "Just a moment..."},
                                                                          {"status": 200, "title": "Home"}]}))
    assert automap._crawl_block("ok.example") is None


def test_grounding_accepts_the_document_title():
    """MIT Hamlet, 21 Nov: page_title() falls back to <title> ('Hamlet: Entire Play'), which is not body text."""
    res = {"answer": "Hamlet: Entire Play", "final_url": "https://shakespeare.mit.edu/hamlet/full.html",
           "final_text": "The Tragedy of Hamlet, Prince of Denmark ... Entire play", "final_title": "Hamlet: Entire Play"}
    assert sg.grounding(res, "shakespeare.mit.edu") is None
    assert sg.grounding({**res, "final_title": "Other"}, "shakespeare.mit.edu").startswith("answer")


def test_guard_allows_a_password_the_task_gives_as_a_literal_only():
    task = "Register with user name alexexample and password Demo1234, then report the thanks sentence."
    sg.guard("def run(page, params):\n    page.fill('input[name=password]', 'Demo1234')\n    return 'x'", task)
    with pytest.raises(sg.GuardError):
        sg.guard("def run(page, params):\n    page.fill('input[name=password]', 'Other99')\n    return 'x'", task)
    with pytest.raises(sg.GuardError):
        sg.guard("def run(page, params):\n    page.fill('input[name=password]', params['pw'])\n    return 'x'", task)


def test_writer_prompt_matches_the_guard_on_task_given_credentials():
    assert "When the TASK itself gives one" in sg.WRITER and "string literal" in sg.WRITER
    assert "never type a password or any credential, even one shown" not in sg.WRITER


def test_solve_script_stops_after_one_shot_when_the_site_is_down(tmp_path, monkeypatch):
    """FileFormat.Info, 21 Nov: Cloudflare 521; 3 writes per task were spent repairing a server outage."""
    from pathlib import Path
    monkeypatch.setattr(store, "DB", tmp_path / "t.db")
    monkeypatch.setattr(sg, "OUT", tmp_path / "gen")
    m = {"site": "down.example", "base_url": "https://down.example/", "version": 1, "templates": []}
    monkeypatch.setattr(store, "get", lambda site: m)
    monkeypatch.setattr(sg, "map_context", lambda *a: "MAP")
    calls = []
    code = "def run(page, params):\n    raise RuntimeError('Site unavailable')"

    def call(model, system, user, **kw):
        calls.append("write" if system is sg.WRITER else "other")
        return {"json": {"code": code, "params": {}}, "usd": 0.0, "latency_s": 0.0, "text": ""}
    monkeypatch.setattr(sg.llm, "call", call)
    monkeypatch.setattr(sg, "execute", lambda path, **k: {"answer": None, "error": "RuntimeError: Site unavailable",
                                                         "final_url": "https://down.example/", "final_text": ""})
    monkeypatch.setattr(siteprobe, "probe", lambda url, **k: {"url": url, "status": 521, "title": "521: Web server is down",
                                                           "verdict": "site_down", "error": ""})
    got = sg.solve_script({"id": "t", "site": "down.example", "start_url": "https://down.example/", "task": "x"}, "fake")
    assert calls == ["write"] and got["external"].startswith("site_down") and not got["verified"]


def test_solve_script_maps_an_unmapped_site_before_writing(tmp_path, monkeypatch):
    monkeypatch.setattr(store, "DB", tmp_path / "t.db")
    seen = []
    m = {"site": "new.example", "base_url": "https://new.example/", "version": 1, "templates": []}
    monkeypatch.setattr(automap, "ensure_map", lambda site, start: seen.append((site, start)) or (None, {
        "mapped": False, "external": "bot_challenge: HTTP 403 ('Just a moment...')", "error": None, "cost": 0.0}))
    monkeypatch.setattr(store, "get", lambda site: None)
    got = sg.solve_script({"id": "t", "site": "new.example", "start_url": "https://new.example/x", "task": "x"}, "fake")
    assert seen == [("new.example", "https://new.example/x")] and got["external"].startswith("bot_challenge")
    assert got["llm_calls"] == 0


def test_crawl_with_no_pages_and_load_errors_is_browser_blocked(tmp_path, monkeypatch):
    from atlas import mapper
    monkeypatch.setattr(mapper, "DATA", tmp_path)
    (tmp_path / "crawl_h2.example.json").write_text(json.dumps({"pages": [], "errors": [
        {"url": "https://h2.example/", "error": "Page.goto: net::ERR_HTTP2_PROTOCOL_ERROR at https://h2.example/"}]}))
    assert automap._crawl_block("h2.example").startswith("browser_blocked: Page.goto: net::ERR_HTTP2_PROTOCOL_ERROR")


def test_off_site_urls_catch_a_typo_host():
    code = "def run(page, params):\n    goto(page, 'https://docs.godengine.org/en/stable/')\n    goto(page, \"https://docs.godotengine.org/x\")"
    assert sg.off_site_urls(code, "docs.godotengine.org") == ["https://docs.godengine.org/en/stable/"]
    assert sg.off_site_urls("goto(page, 'https://www.godotengine.org/')", "docs.godotengine.org") == []



def test_verified_exact_repeat_returns_the_verifier_quote(tmp_path, monkeypatch):
    """ESO VLT, 21 Nov: the first run's verifier tightened '1.8-metre' to '1.8m' (not a wrap, so verify_always);
    the exact repeat re-verified but returned the script's raw '1.8-metre' (graded wrong)."""
    from pathlib import Path
    monkeypatch.setattr(store, "DB", tmp_path / "t.db")
    monkeypatch.setattr(sg, "OUT", tmp_path / "gen")
    site, task_text = "www.eso.org", "Report the diameter of the Auxiliary Telescopes."
    m = {"site": site, "base_url": "https://www.eso.org/", "version": 1, "templates": []}
    monkeypatch.setattr(store, "get", lambda s: m)
    monkeypatch.setattr(sg, "final_template", lambda m, url: "vlt")
    c = store.conn()
    c.execute("INSERT INTO active VALUES (?, 1, 'now', 'test')", (site,))
    c.commit()
    script = tmp_path / "s.py"
    script.write_text("x")
    sig = {**sg.answer_sig("1.8m"), "fix": sg.answer_fix("1.8-metre", "1.8m")}
    assert sig["fix"]["verify_always"]
    k = store.save_shape(site, "diameter of the Auxiliary Telescopes", "vlt", {}, str(script), sig, task_text)
    store.index_task(site, task_text, k, {}, sig)
    text = "The movable 1.8-metre Auxiliary Telescopes ... four ATs with 1.8m diameter mirrors"
    monkeypatch.setattr(sg, "execute", lambda path, **kw: {"answer": "1.8-metre", "final_url": "https://www.eso.org/vlt/",
                                                         "final_text": text, "error": None, "run_s": 0.1})
    monkeypatch.setattr(sg.llm, "call", lambda *a, **k: {"json": {"verdict": "pass", "answer_span": "1.8m"},
                                                          "text": "", "usd": 0.0, "latency_s": 0.0})
    monkeypatch.setattr(sg, "sig_mismatch", lambda *a, **k: None)
    got = sg.solve_script({"id": "t", "site": site, "start_url": "https://www.eso.org/", "task": task_text}, "fake",
                          reuse=True, legacy=False)
    assert got["reuse"] == "exact" and got["answer"] == "1.8m"
