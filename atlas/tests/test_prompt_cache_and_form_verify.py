"""Offline regressions for prompt-cache-stable writer context and verifier-first form-only shape reuse."""
import os
from pathlib import Path

import pytest

from atlas import scriptgen as sg
from atlas import store

SITE = "books.toscrape.com"
EXAMPLE = "Is the book 'Sharp Objects' available?"
NEW_TASK = "Is the book 'Tipping the Velvet' available?"


def _cache_map() -> dict:
    templates = []
    for i in range(13):
        tid = f"kind_{i:02d}"
        templates.append({
            "id": tid,
            "name": f"Kind {i}",
            "purpose": f"page kind {i}",
            "patterns": [f"/{tid}/{{slug}}"],
            "regexes": [rf"^/{tid}/[^/]+$"],
            "examples": [],
            "fields": [
                {"name": "zfield", "selector": f".z-{i}", "attr": "text", "stability": 1.0},
                {"name": "afield", "selector": f".a-{i}", "attr": "text", "stability": 1.0},
            ],
            "lists": [{
                "name": "items",
                "item_selector": f".item-{i}",
                "fields": [{"name": "title", "rel": "a", "attr": "text"}],
            }],
            "kv": [{"name": "facts", "selector": f"table.facts-{i}", "example_keys": ["Released"]}],
            "url_params": [],
            "uncertain": [f"uncertain {i}"],
            "forms": [{
                "id": f"F{i}",
                "selector": f"form#f{i}",
                "method": "get",
                "action": f"/{tid}/search",
                "fields": {"query": {"selector": f"input#q{i}", "type": "search", "name": "q", "options": None}},
                "submit": f"button#go{i}",
                "submit_text": "Search",
            }],
        })
    return {
        "site": "cachetest.example",
        "base_url": "https://cachetest.example/",
        "version": 7,
        "templates": templates,
        "connectors": [
            {"id": "C2", "name": "later_link", "from": "kind_02", "to": "kind_03", "link_sel": "a.later",
             "labelled": True, "sample_texts": ["Later"]},
            {"id": "C1", "name": "first_link", "from": "kind_01", "to": "kind_02", "link_sel": "a.first",
             "labelled": True, "sample_texts": ["First"]},
        ],
        "site_actions": [{
            "name": "site_search",
            "kind": "form",
            "description": "Search the whole site.",
            "form_selector": "form#site-search",
            "input_selector": "input#site-q",
            "lands_on": "/search?q={query}",
        }],
        "pages": [],
        "links": [],
    }


def test_writer_prompt_shares_exact_site_prefix_across_tasks(monkeypatch):
    """Two tasks on one map share the complete static site-map byte prefix; task lookup/start data is last."""
    m = _cache_map()

    def search(site, text, k=8):
        action = "read_kind_01" if "alpha" in text else "read_kind_02"
        return [{"action": action, "score": 1.0}], 0.0

    def search_pages(site, text, k=12):
        label = "alpha" if "alpha" in text else "beta"
        return [{"url": f"https://cachetest.example/{label}", "visited": True, "label": label, "score": 1.0}], 0.0

    monkeypatch.setattr(sg.lookup, "search", search)
    monkeypatch.setattr(sg.lookup, "search_pages", search_pages)
    one = sg.map_context(m, "alpha task", "https://cachetest.example/kind_01/alpha")
    two = sg.map_context(m, "beta task", "https://cachetest.example/kind_02/beta")
    shared = os.path.commonprefix([one, two])

    assert shared.startswith("Site cachetest.example (base https://cachetest.example/)")
    assert "START_URL" not in one.splitlines()[0]
    assert "https://cachetest.example/kind_01/alpha" not in shared
    assert "https://cachetest.example/kind_02/beta" not in shared
    assert "alpha" not in shared and "beta" not in shared
    assert shared.count("- kind_") == 13
    for needle in (
        "field afield: '.a-0'",
        "field zfield: '.z-0'",
        "list items: items '.item-0'",
        "kv facts: 'table.facts-0'",
        "links first_link -> kind_02: 'a.first'",
        "uncertain 12",
        "form F0",
        "site_search",
    ):
        assert needle in shared
    assert shared.index("field afield: '.a-0'") < shared.index("field zfield: '.z-0'")
    assert "Task-specific context" in one
    assert one.index("Task-specific context") > one.index("uncertain 12")


class FormWorld:
    """Seeded shape plus scripted model/browser. The rewritten script fails; only the shape run is usable."""

    def __init__(self, monkeypatch, tmp_path, verdict="pass", span="unknown", final_path="/catalogue/x/index.html"):
        monkeypatch.setattr(store, "DB", tmp_path / "t.db")
        monkeypatch.setattr(sg, "OUT", tmp_path / "gen")
        for var in ("ATLAS_HTTP", "ATLAS_PATCH", "ATLAS_INTENT", "ATLAS_SPEC", "ATLAS_MATCH_BATCH"):
            monkeypatch.setenv(var, "0")
        m = {
            "site": SITE,
            "base_url": "https://books.toscrape.com/",
            "version": 1,
            "templates": [
                {"id": "book", "name": "Book", "purpose": "one book", "patterns": ["/catalogue/{slug}/index.html"],
                 "regexes": [r"^/catalogue/[^/]+/index\.html$"], "fields": [], "lists": [], "kv": [],
                 "url_params": []},
                {"id": "other", "name": "Other", "purpose": "another page", "patterns": ["/other"],
                 "regexes": [r"^/other$"], "fields": [], "lists": [], "kv": [], "url_params": []},
            ],
            "connectors": [],
            "site_actions": [],
            "pages": [],
            "links": [],
        }
        monkeypatch.setattr(store, "get", lambda site: m)
        c = store.conn()
        c.execute("INSERT INTO active VALUES (?, 1, 'now', 'test')", (SITE,))
        c.commit()
        self.shape_path = tmp_path / "shape.py"
        self.shape_path.write_text("# fake shape script", encoding="utf-8")
        self.key = store.save_shape(
            SITE, "availability of the book {title}", "book", {"title": "Sharp Objects"}, str(self.shape_path),
            sg.answer_sig("1024"), EXAMPLE,
        )
        self.verdict, self.span, self.final_path = verdict, span, final_path
        self.calls = []
        monkeypatch.setattr(sg.llm, "call", self.call)
        monkeypatch.setattr(sg, "execute", self.execute)

    def call(self, model, system, user, **kw):
        if system is sg.VERIFIER:
            self.calls.append("verify")
            j = {"verdict": self.verdict, "answer_span": self.span, "reason": "fake", "next": ""}
        elif system is sg.MATCHER:
            self.calls.append("match")
            j = {"key": ""}
        else:
            self.calls.append("write")
            j = {"shape": "availability of the book {title}", "params": {"title": "Tipping the Velvet"},
                 "code": "def run(page, params):\n    return params['title']"}
        return {"json": j, "text": "", "usd": 0.001, "latency_s": 0.01}

    def execute(self, path, key=None, params=None, timeout=90):
        if Path(path) == self.shape_path:
            return {"answer": "unknown", "final_url": f"https://{SITE}{self.final_path}",
                    "final_text": "Tipping the Velvet availability: unknown", "error": None, "run_s": 0.01}
        return {"answer": None, "final_url": f"https://{SITE}/catalogue/x/index.html", "final_text": "",
                "error": "rewritten script failed", "run_s": 0.01}

    def solve(self):
        return sg.solve_script({"id": "shape-form", "site": SITE, "start_url": f"https://{SITE}/", "task": NEW_TASK},
                               "fake", max_writes=1, reuse=True)


def test_shape_reuse_form_only_mismatch_verifies_without_rewrite(tmp_path, monkeypatch):
    """A same-template grounded answer that only misses the old answer form is verifier-checked, not rewritten."""
    world = FormWorld(monkeypatch, tmp_path)
    got = world.solve()
    assert world.calls == ["verify"]
    assert got["verified"] and got["answer"] == "unknown"
    assert got["reuse"] == "shape_form_verified"
    assert got["llm_calls"] == 1 and got["usd"] == pytest.approx(0.001)


@pytest.mark.parametrize("verdict,span", [("fail", ""), ("pass", "not on the page")])
def test_shape_reuse_form_mismatch_verifier_rejection_still_withholds_or_rewrites(tmp_path, monkeypatch, verdict, span):
    """A failed verdict or an ungrounded quote is never accepted; the normal rewrite path still runs."""
    world = FormWorld(monkeypatch, tmp_path, verdict=verdict, span=span)
    got = world.solve()
    assert world.calls == ["verify", "write"]
    assert got["reuse"] != "shape_form_verified"
    assert not got["verified"]
    assert got["answer"] is None


def test_shape_reuse_template_mismatch_still_refuses_shortcut(tmp_path, monkeypatch):
    """A different final template is drift/template trouble, not a form-only mismatch: no verifier shortcut."""
    world = FormWorld(monkeypatch, tmp_path, final_path="/other")
    got = world.solve()
    assert world.calls == ["write"]
    assert got["reuse"] != "shape_form_verified"
    assert not got["verified"]
