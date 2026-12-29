"""Tests for the unambiguous explicit-navigation fast path."""
from __future__ import annotations

import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urljoin

import pytest

from compass.act_runner import _explicit_nav_target, _match_explicit_nav_link
from tests.test_compass_actions import Actor, _eng

pytestmark = pytest.mark.filterwarnings("ignore")


def _serve(pages: dict[str, str]):
    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_GET(self):
            body = pages.get(self.path, pages.get("/", "")).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
    srv.daemon_threads = True
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, f"http://127.0.0.1:{srv.server_port}"


def _stub_info(obs: dict, base: str):
    by_i = {e["i"]: e for e in obs["els"]}

    def fn(idxs: list[int]) -> dict[int, dict]:
        out = {}
        for i in idxs:
            e = by_i.get(i)
            if not e:
                continue
            attr = str(e.get("href") or "")
            out[i] = {
                "href": urljoin(base, attr) if attr else "",
                "attr": attr,
                "download": bool(e.get("download")),
                "method": str(e.get("method") or ""),
            }
        return out

    return fn


def test_explicit_nav_target_parsing_and_rejections():
    assert _explicit_nav_target("Open Pricing and tell me the Pro price") == "Pricing"
    assert _explicit_nav_target('Click "Configuration" and report the default port') == "Configuration"
    assert _explicit_nav_target("Go to the Documentation page and find the CLI flag") == "Documentation"
    assert _explicit_nav_target("Navigate to Features to check SSO support") == "Features"
    # Quoted labels must be preserved verbatim (P2 #5).
    assert _explicit_nav_target('Open "Landing Page" and report the heading') == "Landing Page"
    assert _explicit_nav_target('Click "Help Section" and tell me the contact email') == "Help Section"
    # Prerequisites, conditions, and arbitrary comma continuations must be rejected (P1 #2).
    assert _explicit_nav_target("Open Pricing, but only after selecting EUR") == ""
    assert _explicit_nav_target("On mobile, open Pricing and report the price") == ""
    assert _explicit_nav_target("Open Pricing, then switch currency to EUR and report the price") == ""
    assert _explicit_nav_target("Open Pricing and report the price only if logged in") == ""
    # Vague topic queries, prerequisite actions, and conjunctions are rejected.
    assert _explicit_nav_target("What is the Pro price on this site?") == ""
    assert _explicit_nav_target("Search for widgets and open the first result") == ""
    assert _explicit_nav_target("Open it and tell me the price") == ""
    assert _explicit_nav_target("Open Pricing or Billing and tell me the cost") == ""


def test_match_explicit_nav_link_strict_safety_fragments_and_authoritative_href():
    base = "https://example.com/"
    long_pdf = "/files/" + ("a" * 110) + ".pdf"
    obs = {
        "url": base,
        "els": [
            {"i": 1, "role": "link", "name": "Pricing", "href": "/pricing"},
            {"i": 2, "role": "link", "name": "Pricing", "href": "/pricing"},  # duplicate pointing to SAME destination
            {"i": 3, "role": "link", "name": "Docs", "href": "/docs/v1"},
            {"i": 4, "role": "link", "name": "Docs", "href": "/docs/v2"},  # ambiguous different destinations
            {"i": 5, "role": "link", "name": "External", "href": "https://other.org/page"},
            {"i": 6, "role": "link", "name": "Delete Account", "href": "/account/delete"},
            {"i": 7, "role": "link", "name": "Report", "href": long_pdf},
            {"i": 8, "role": "link", "name": "Settings", "href": "/settings"},
            {"i": 9, "role": "button", "name": "Settings"},  # same-name non-link control -> ambiguous
            {"i": 10, "role": "link", "name": "Self", "href": "/"},
            {"i": 11, "role": "link", "name": "SPA", "href": "/app#/v1"},
            {"i": 12, "role": "link", "name": "SPA", "href": "/app#/v2"},  # distinct SPA fragments -> ambiguous (P2 #3)
            {"i": 13, "role": "link", "name": "Export", "href": "/export", "download": True},
            {"i": 14, "role": "link", "name": "Mutate", "href": "/items", "method": "post"},
        ],
    }
    info_fn = _stub_info(obs, base)
    # Without authoritative link_info_fn, matcher must conservatively return None (P1 #1).
    assert _match_explicit_nav_link("Open Pricing and tell me the Pro plan price", obs, base) is None
    hit = _match_explicit_nav_link("Open Pricing and tell me the Pro plan price", obs, base, link_info_fn=info_fn)
    assert hit is not None and hit["i"] == 1
    assert _match_explicit_nav_link("Open Docs and tell me the version", obs, base, link_info_fn=info_fn) is None
    assert _match_explicit_nav_link("Open External and tell me the title", obs, base, link_info_fn=info_fn) is None
    assert _match_explicit_nav_link("Open Delete Account and tell me the status", obs, base, link_info_fn=info_fn) is None
    assert _match_explicit_nav_link("Open Report and tell me the total", obs, base, link_info_fn=info_fn) is None
    assert _match_explicit_nav_link("Open Settings and tell me the theme", obs, base, link_info_fn=info_fn) is None
    assert _match_explicit_nav_link("Open Self and tell me the heading", obs, base, link_info_fn=info_fn) is None
    assert _match_explicit_nav_link("Open SPA and tell me the title", obs, base, link_info_fn=info_fn) is None
    assert _match_explicit_nav_link("Open Export and tell me the status", obs, base, link_info_fn=info_fn) is None
    assert _match_explicit_nav_link("Open Mutate and tell me the status", obs, base, link_info_fn=info_fn) is None
    obs_dialog = {**obs, "els": [*obs["els"], {"i": 15, "role": "button", "name": "Accept", "in_dialog": True}]}
    assert _match_explicit_nav_link("Open Pricing and tell me the Pro price", obs_dialog, base, link_info_fn=info_fn) is None


def test_explicit_nav_fast_path_eliminates_turn1_llm_and_still_learns_full_route(tmp_path):
    pages = {
        "/": "<!doctype html><html><body><h1>Home</h1><nav><a href='/pricing'>Pricing</a> <a href='/about'>About</a></nav></body></html>",
        "/pricing": "<!doctype html><html><body><h1>Pricing</h1><p>Pro plan: $49/mo</p></body></html>",
    }
    srv, url = _serve(pages)
    try:
        actor = Actor([
            {"done": True, "answer": "$49/mo", "evidence": "Pro plan: $49/mo", "params": {}},
        ])
        eng = _eng(tmp_path, actor)
        r1 = eng.act("Open Pricing and tell me the Pro plan price", url + "/", fallback=False)
        assert r1.ok and r1.answer == "$49/mo" and r1.learned
        assert actor.calls == 1, f"expected 1 LLM call (navigation skipped), got {actor.calls}"
        assert any(t.get("fast_nav") for t in r1.metadata["trace"]["turns"])

        actor.turns = [{"done": False, "impossible": "should replay without LLM"}]
        r2 = eng.act("Open Pricing and tell me the Pro plan price", url + "/", fallback=False)
        assert r2.ok and r2.answer == "$49/mo" and "replay" in str(r2.source)
        assert actor.calls == 1
        eng.close()
    finally:
        srv.shutdown()


def test_explicit_nav_failed_batch_still_reobserves_fresh_page(tmp_path, monkeypatch):
    pages = {
        "/": "<!doctype html><html><body><h1>Home</h1><a href='/pricing'>Pricing</a></body></html>",
        "/other": "<!doctype html><html><body><h1>Other</h1><p>Status: Ready</p></body></html>",
    }
    srv, url = _serve(pages)
    try:
        seen_prompts: list[str] = []

        class CapturingActor(Actor):
            def __call__(self, **kwargs):
                seen_prompts.append(kwargs["messages"][0]["content"])
                return super().__call__(**kwargs)

        actor = CapturingActor([
            {"done": True, "answer": "Ready", "evidence": "Status: Ready", "params": {}},
        ])
        eng = _eng(tmp_path, actor)
        from compass.act_runner import ActionRunner

        orig_run_batch = ActionRunner._run_batch

        def failing_redirect_batch(self, tab, obs, steps, trace, recorded, history, **kw):
            # Simulate a failed batch that still changed the page (e.g., overlay dismissal navigated).
            if steps and steps[0].get("verb") == "click":
                tab.act("goto", "", url + "/other")
                history.append("- click -> FAILED: overlay navigated")
                return False, None
            return orig_run_batch(self, tab, obs, steps, trace, recorded, history, **kw)

        monkeypatch.setattr(ActionRunner, "_run_batch", failing_redirect_batch)
        r = eng.act("Open Pricing and tell me the Status", url + "/", fallback=False)
        assert r.ok and r.answer == "Ready"
        assert len(seen_prompts) == 1
        assert "/other" in seen_prompts[0] and "Status: Ready" in seen_prompts[0]
        eng.close()
    finally:
        srv.shutdown()


def test_explicit_nav_fast_path_skipped_when_commit_approved(tmp_path):
    pages = {
        "/": "<!doctype html><html><body><h1>Home</h1><a href='/pricing'>Pricing</a></body></html>",
        "/pricing": "<!doctype html><html><body><h1>Pricing</h1><p>Pro plan: $49/mo</p></body></html>",
    }
    srv, url = _serve(pages)
    try:
        actor = Actor([
            {"steps": [("click", ("link", "Pricing"), "")]},
            {"done": True, "answer": "$49/mo", "evidence": "Pro plan: $49/mo", "params": {}},
        ])
        eng = _eng(tmp_path, actor)
        r = eng.act("Open Pricing and tell me the Pro plan price", url + "/", commit_approved=True, fallback=False)
        assert r.ok and r.answer == "$49/mo"
        assert actor.calls == 2
        assert not any(t.get("fast_nav") for t in r.metadata["trace"]["turns"])
        eng.close()
    finally:
        srv.shutdown()
