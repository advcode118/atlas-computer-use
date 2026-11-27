"""Offline regressions for prompt-cache-stable writer context and verifier-first form-only shape reuse."""
import json
from pathlib import Path

import pytest

from atlas import lookup, scriptgen as sg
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
    static = sg.static_map_context(m)

    assert one.startswith(static + "\n\nTask-specific context:")
    assert two.startswith(static + "\n\nTask-specific context:")
    assert static.startswith("Site cachetest.example (base https://cachetest.example/)")
    assert "START_URL" not in static
    assert "alpha" not in static and "beta" not in static
    assert static.count("- kind_") == 13
    for needle in ("form F0", "site_search", "first_link: kind_01 -> kind_02"):
        assert needle in static
    for needle in ("field afield: '.a-0'", "field zfield: '.z-0'", "list items: items '.item-0'"):
        assert needle not in static  # selector-level detail is task-ranked, not cache-prefix data
    assert "field afield: '.a-1'" in one and "field zfield: '.z-1'" in one
    assert "list items: items '.item-1'" in one and "kv facts: 'table.facts-1'" in one
    assert "links first_link -> kind_02: 'a.first'" in one
    assert "uncertain 1" in one
    assert "field afield: '.a-2'" in two and "uncertain 2" in two
    assert one.index("Full template details ranked") > one.index("Task-specific context")


class FormWorld:
    """Seeded shape plus scripted model/browser. The rewritten script fails; only the shape run is usable."""

    def __init__(self, monkeypatch, tmp_path, verdict="pass", span="unknown", final_path="/catalogue/x/index.html",
                 script_answer="unknown", final_text=None, saved_sig=None):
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
            saved_sig or sg.answer_sig("1024"), EXAMPLE,
        )
        self.verdict, self.span, self.final_path = verdict, span, final_path
        self.script_answer = script_answer
        self.final_text = final_text or "Tipping the Velvet availability: unknown"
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
            return {"answer": self.script_answer, "final_url": f"https://{SITE}{self.final_path}",
                    "final_text": self.final_text, "error": None, "run_s": 0.01, "password_input": False}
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


def test_form_verified_shape_preserves_raw_trim_for_zero_call_exact_repeat(tmp_path, monkeypatch):
    """reuse_check may trim the answer before the verifier runs; the saved fix must still be derived from the raw script return."""
    saved_fix = sg.answer_fix("Status: $5", "$5")
    assert saved_fix["trim"] == ["Status: ", ""]
    saved_sig = {**sg.answer_sig("$5"), "fix": saved_fix}
    world = FormWorld(
        monkeypatch, tmp_path,
        script_answer="Status: unknown",
        final_text="Tipping the Velvet availability: Status: unknown",
        span="unknown",
        saved_sig=saved_sig,
    )
    first = world.solve()
    assert first["reuse"] == "shape_form_verified" and first["answer"] == "unknown"
    assert world.calls == ["verify"]

    world.calls.clear()
    again = sg.solve_script({"id": "shape-form-repeat", "site": SITE, "start_url": f"https://{SITE}/", "task": NEW_TASK},
                            "fake", max_writes=1, reuse=True)
    assert again["reuse"] == "exact" and again["answer"] == "unknown"
    assert world.calls == []  # the trim survived indexing, so this exact repeat needed no verifier call


def test_verified_quote_installation_returns_the_exact_case_sensitive_span():
    """The quote validated and the quote installed are the same string: no title fallback, no case-only match."""
    res = {"answer": "Status: In Stock", "final_url": "https://books.toscrape.com/x",
           "final_text": "Availability Status: In Stock now", "final_title": "Title Only", "error": None}
    assert sg.install_verified_quote(res, {"verdict": "pass", "answer_span": "In Stock"})
    assert res["answer"] == "In Stock"

    for bad in ("in stock", "Title Only", ""):
        fresh = {"answer": "Status: In Stock", "final_url": "https://books.toscrape.com/x",
                 "final_text": "Availability Status: In Stock now", "final_title": "Title Only", "error": None}
        assert not sg.install_verified_quote(fresh, {"verdict": "pass", "answer_span": bad})
        assert fresh["answer"] == "Status: In Stock"


def _seed_verify_always_exact(tmp_path, monkeypatch, span):
    """An indexed verify_always exact repeat whose script returns a raw, unquoted form."""
    for var in ("ATLAS_HTTP", "ATLAS_PATCH", "ATLAS_INTENT", "ATLAS_SPEC", "ATLAS_MATCH_BATCH"):
        monkeypatch.setenv(var, "0")
    monkeypatch.setattr(store, "DB", tmp_path / "t.db")
    monkeypatch.setattr(sg, "OUT", tmp_path / "gen")
    m = {"site": SITE, "base_url": f"https://{SITE}/", "version": 1,
         "templates": [{"id": "book", "name": "Book", "purpose": "one book", "patterns": ["/catalogue/{slug}/index.html"],
                        "regexes": [r"^/catalogue/[^/]+/index\.html$"], "fields": [], "lists": [], "kv": [],
                        "url_params": []}],
         "connectors": [], "site_actions": [], "pages": [], "links": []}
    monkeypatch.setattr(store, "get", lambda site: m)
    c = store.conn()
    c.execute("INSERT INTO active VALUES (?, 1, 'now', 'test')", (SITE,))
    c.commit()
    path = tmp_path / "exact.py"
    path.write_text("# fake exact script", encoding="utf-8")
    sig = {**sg.answer_sig("£47.82"), "fix": {"wrap": None, "verify_always": True}}
    key = store.save_shape(SITE, "price of the book {title}", "book", {"title": "Sharp Objects"}, str(path),
                           sig, EXAMPLE)
    store.index_task(SITE, EXAMPLE, key, {"title": "Sharp Objects"}, sig)
    calls = []

    def execute(path_, key=None, params=None, timeout=90):
        return {"answer": "47.82 GBP", "final_url": f"https://{SITE}/catalogue/x/index.html",
                "final_text": "Sharp Objects Price: £47.82 (47.82 GBP) In stock", "error": None, "run_s": 0.01}

    def call(model, system, user, **kw):
        if system is sg.VERIFIER:
            calls.append("verify")
            j = {"verdict": "pass", "answer_span": span, "reason": "fake", "next": ""}
        elif system is sg.MATCHER:
            calls.append("match")
            j = {"key": ""}
        else:
            calls.append("write")
            j = {"shape": "price of the book {title}", "params": {"title": "Sharp Objects"},
                 "code": "def run(page, params):\n    return params['title']"}
        return {"json": j, "text": "", "usd": 0.001, "latency_s": 0.01}

    monkeypatch.setattr(sg, "execute", execute)
    monkeypatch.setattr(sg.llm, "call", call)
    return calls


@pytest.mark.parametrize("span", ["", "not on the page"])
def test_verify_always_exact_replay_rejects_empty_or_ungrounded_quote(tmp_path, monkeypatch, span):
    """A verify_always pass without a valid verbatim evidence span is a refusal, never the raw script answer."""
    calls = _seed_verify_always_exact(tmp_path, monkeypatch, span)
    got = sg.solve_script({"id": "exact-verify", "site": SITE, "start_url": f"https://{SITE}/", "task": EXAMPLE},
                          "fake", max_writes=0, reuse=True)
    assert not got["verified"]
    assert any("exact replay refused: verifier: missing, ungrounded, or mismatched quote span" in e
               for e in got["errors"])
    assert calls.count("verify") >= 1


def _form_only_case(monkeypatch, sig_answer, answer, site="babeljs.io", final_url=None, final_text=None, **extra):
    """One scalar/structured answer-form mismatch with all hard checks otherwise passing."""
    entry = {"template": "book", "answer_sig": sg.answer_sig(sig_answer)}
    if final_text is None:
        vals = answer.values() if isinstance(answer, dict) else [answer]
        final_text = " ".join(str(v) for v in vals)
    res = {"answer": answer, "final_url": final_url or "https://babeljs.io/docs/book",
           "final_text": final_text, "error": None, "password_input": False, **extra}
    monkeypatch.setattr(sg, "final_template", lambda m, url: "book")
    why = sg.sig_mismatch(entry["answer_sig"], res["answer"], exact=False)
    assert why
    return sg.form_only_reuse_mismatch(res, site, None, entry, exact=False, why=why)


def test_form_only_reuse_requires_exact_final_host_not_subdomain(monkeypatch):
    """babeljs.io -> v7.babeljs.io is grounded enough for normal reuse, but never for the form-only shortcut."""
    assert _form_only_case(monkeypatch, "$5", "unknown")  # same host control
    assert not _form_only_case(monkeypatch, "$5", "unknown", final_url="https://v7.babeljs.io/docs/book")


@pytest.mark.parametrize("extra", [
    {"final_url": "https://babeljs.io/login"},
    {"password_input": True},
    {"final_text": "Please sign in to continue. unknown"},
    {"final_text": "Password unknown", "final_controls": ["Sign in"]},
    {"final_controls": ["Log in"]},
])
def test_form_only_reuse_excludes_sign_in_walls(monkeypatch, extra):
    assert _form_only_case(monkeypatch, "$5", "unknown")  # same page, no wall: control
    assert not _form_only_case(monkeypatch, "$5", "unknown", **extra)


def test_form_only_reuse_excludes_structured_schema_changes(monkeypatch):
    sig = {"title": "Book", "status": "$5"}
    same_keys = {"title": "Book", "status": "unknown"}
    assert _form_only_case(monkeypatch, sig, same_keys)  # same key set, scalar value-form difference: allowed

    missing = {"title": "Book"}
    extra_keys = {"title": "Book", "status": "unknown", "owner": "Alice"}
    for bad in (missing, extra_keys, "unknown"):
        assert not _form_only_case(monkeypatch, sig, bad)

    # The reverse scalar<->object transition is not a form-only difference either.
    assert not _form_only_case(monkeypatch, "$5", {"status": "unknown"})


def test_static_map_context_is_bounded_on_52_template_map():
    m = _cache_map()
    templates = []
    for i in range(52):
        tid = f"kind_{i:02d}"
        base = dict(m["templates"][0])
        base.update({
            "id": tid,
            "name": f"Kind {i}",
            "purpose": ("page kind with a long descriptive purpose " * 4) + str(i),
            "patterns": [f"/{tid}/{{slug}}"],
            "regexes": [rf"^/{tid}/[^/]+$"],
            "fields": [{"name": f"field_{j}", "selector": f".field-{i}-{j}", "attr": "text", "stability": 1.0}
                       for j in range(6)],
            "forms": [{
                "id": f"F{i}", "selector": f"form#f{i}", "method": "get", "action": f"/{tid}/search",
                "fields": {f"query_{j}": {"selector": f"input#q{i}-{j}", "type": "search", "name": f"q{j}"}
                           for j in range(4)},
                "submit": f"button#go{i}", "submit_text": "Search",
            }],
        })
        templates.append(base)
    m["templates"] = templates

    static = sg.static_map_context(m)
    assert len(static) <= sg.STATIC_MAP_BUDGET <= 16_000
    assert sg.static_map_context(m) == static
    assert "- kind_00" in static and "- kind_51" in static
    assert "site_search" in static


def test_forms_index_keeps_same_id_forms_with_distinct_selectors_separate():
    def form(selector):
        return {"id": "ax", "selector": "form#ax", "method": "get", "action": "/search",
                "fields": {"q": {"selector": selector, "type": "search", "name": "q"}},
                "submit": "button#go", "submit_text": "Search"}

    a, b = form("input#ax-2"), form("input#ax-0")
    m = {"site": "forms.example", "base_url": "https://forms.example/", "version": 1,
         "templates": [
             {"id": "t1", "name": "T1", "purpose": "", "patterns": ["/a"], "regexes": [r"^/a$"], "forms": [a]},
             {"id": "t2", "name": "T2", "purpose": "", "patterns": ["/c"], "regexes": [r"^/c$"], "forms": [dict(a)]},
         ],
         "pages": [{"url": "https://forms.example/b", "forms": [b]}],
         "connectors": [], "site_actions": [], "links": []}
    entries = sg._forms_index(m)
    assert len(entries) == 2
    by_selector = {e["form"]["fields"]["q"]["selector"]: e for e in entries}
    assert set(by_selector) == {"input#ax-2", "input#ax-0"}
    assert by_selector["input#ax-2"]["templates"] == ["t1", "t2"]
    assert by_selector["input#ax-0"]["pages"] == ["https://forms.example/b"]


def test_lookup_tie_break_is_deterministic_before_the_cutoff(tmp_path, monkeypatch):
    monkeypatch.setattr(store, "DB", tmp_path / "t.db")
    c = store.conn()
    c.execute("INSERT INTO action_fts(site, version, action, doc) VALUES ('tie.example', 1, 'zz', 'shared thing')")
    c.execute("INSERT INTO action_fts(site, version, action, doc) VALUES ('tie.example', 1, 'aa', 'shared thing')")
    c.execute("INSERT INTO page_fts(site, url, visited, label, doc) VALUES "
              "('tie.example', 'https://z.example/', 1, 'Z', 'shared thing')")
    c.execute("INSERT INTO page_fts(site, url, visited, label, doc) VALUES "
              "('tie.example', 'https://a.example/', 1, 'A', 'shared thing')")
    c.commit()

    actions, _ = lookup.search("tie.example", "shared", k=1)
    pages, _ = lookup.search_pages("tie.example", "shared", k=1)
    assert [x["action"] for x in actions] == ["aa"]
    assert [x["url"] for x in pages] == ["https://a.example/"]


@pytest.mark.parametrize("span", ["", "not on the page"])
def test_verify_always_shape_reuse_rejects_empty_or_ungrounded_quote(tmp_path, monkeypatch, span):
    """The shape branch has the exact branch's verify_always rule: no valid quote, no acceptance."""
    saved_sig = {**sg.answer_sig("£47.82"), "fix": {"wrap": None, "verify_always": True}}
    world = FormWorld(monkeypatch, tmp_path, span=span, script_answer="47.82 GBP",
                      final_text="Tipping the Velvet Price: £47.82 (47.82 GBP) In stock", saved_sig=saved_sig)
    got = world.solve()
    assert world.calls == ["verify", "write"]
    assert not got["verified"] and got["reuse"] != "shape"
    assert any("missing, ungrounded, or mismatched quote span" in e for e in got["errors"])
    assert "shape_form_verified" not in got


def test_verify_always_shape_reuse_accepts_a_valid_verbatim_quote(tmp_path, monkeypatch):
    saved_sig = {**sg.answer_sig("£47.82"), "fix": {"wrap": None, "verify_always": True}}
    world = FormWorld(monkeypatch, tmp_path, span="£47.82", script_answer="47.82 GBP",
                      final_text="Tipping the Velvet Price: £47.82 (47.82 GBP) In stock", saved_sig=saved_sig)
    got = world.solve()
    assert world.calls == ["verify"]
    assert got["verified"] and got["reuse"] == "shape" and got["answer"] == "£47.82"


def test_shape_reuse_refuses_a_valid_verifier_quote_that_disagrees(tmp_path, monkeypatch):
    """Ordinary reuse cannot keep the raw answer when the verifier's own verbatim evidence contradicts it."""
    world = FormWorld(monkeypatch, tmp_path, span="Sold out", script_answer="In stock",
                      final_text="Availability: In stock. Nearby text: Sold out", saved_sig=sg.answer_sig("In stock"))
    got = world.solve()
    assert world.calls == ["verify", "write"]
    assert not got["verified"] and got["answer"] is None
    assert any("verifier quote disagrees with the script's returned answer" in e for e in got["errors"])
    assert store.indexed_task(SITE, NEW_TASK) is None


def test_quote_identifies_preserves_decimal_points_and_signs():
    assert sg._quote_identifies("£47.82", "47.82 GBP")
    assert sg._quote_identifies("1,234", "$1,234")
    assert sg._quote_identifies("1.8m", "1.8-metre")
    assert not sg._quote_identifies("1.8m", "1.8km")
    assert not sg._quote_identifies("$1.23", "$123")
    assert not sg._quote_identifies("1.23", "123")
    assert not sg._quote_identifies("-123", "123")
    assert not sg._quote_identifies("-$123", "$123")
    assert not sg._quote_identifies(".5", "-.5")
    assert not sg._quote_identifies("$1", "$1,234")
    assert not sg._quote_identifies("1,234", "1234")
    assert not sg._quote_identifies("27 Nov 2026", "2026-11-27")


def test_form_only_reuse_requires_explicitly_absent_password_input(monkeypatch):
    assert _form_only_case(monkeypatch, "$5", "unknown", password_input=False)
    assert not _form_only_case(monkeypatch, "$5", "unknown", password_input=None)
    assert not _form_only_case(monkeypatch, "$5", "unknown", password_input=True)


def test_missing_password_input_observation_stays_unknown(tmp_path):
    from atlas.runtime import run_script

    script = tmp_path / "obs.py"
    script.write_text(
        "import json\n"
        "print('ATLAS_RESULT ' + json.dumps({'answer': 'x', 'error': None}))\n"
        "print('ATLAS_OBS ' + json.dumps({'links': [], 'controls': []}))\n",
        encoding="utf-8",
    )
    res = run_script(str(script), timeout=10)
    assert res["answer"] == "x"
    assert res["password_input"] is None


def test_observation_parsers_require_the_run_sentinel_and_take_the_last_tagged_record():
    from atlas import runtime, worker

    spoof = json.dumps({"links": [], "controls": [], "password_input": False})
    trusted = json.dumps({"links": [["real", "https://example.test/"]], "controls": [], "password_input": True})
    spoofed_stdout = "\n".join([
        "ATLAS_OBS " + spoof,
        "ATLAS_OBS wrong " + spoof,
        "ATLAS_OBS token " + trusted,
    ])
    for parse in (runtime._observation_from_stdout, worker._observation_from_stdout):
        got = parse(spoofed_stdout, "token")
        assert got["password_input"] is True and got["links"][0][0] == "real"
        assert parse("\n".join(["ATLAS_OBS " + spoof, "ATLAS_OBS wrong " + spoof]), "token") is None
        last = "\n".join(["ATLAS_OBS token " + trusted, "ATLAS_OBS token " + spoof])
        assert parse(last, "token")["password_input"] is False


def test_script_printed_observation_cannot_spoof_password_input(tmp_path, monkeypatch):
    from atlas.runtime import run_script

    monkeypatch.setenv("ATLAS_WORKER", "0")
    script = tmp_path / "obs_spoof.py"
    script.write_text(
        "import json, os\n"
        "spoof = {'links': [], 'controls': [], 'password_input': False}\n"
        "trusted = {'links': [], 'controls': [], 'password_input': True}\n"
        "print('ATLAS_OBS ' + json.dumps(spoof))\n"
        "print('ATLAS_OBS wrong ' + json.dumps(spoof))\n"
        "print('ATLAS_OBS ' + os.environ['ATLAS_OBS_SENTINEL'] + ' ' + json.dumps(trusted))\n"
        "print('ATLAS_RESULT ' + json.dumps({'answer': 'x', 'error': None}))\n",
        encoding="utf-8",
    )
    res = run_script(str(script), timeout=10)
    assert res["answer"] == "x"
    assert res["password_input"] is True

    spoof_only = tmp_path / "obs_spoof_only.py"
    spoof_only.write_text(
        "import json\n"
        "spoof = {'links': [], 'controls': [], 'password_input': False}\n"
        "print('ATLAS_OBS ' + json.dumps(spoof))\n"
        "print('ATLAS_OBS wrong ' + json.dumps(spoof))\n"
        "print('ATLAS_RESULT ' + json.dumps({'answer': 'x', 'error': None}))\n",
        encoding="utf-8",
    )
    res = run_script(str(spoof_only), timeout=10)
    assert res["answer"] == "x"
    assert res["password_input"] is None


def _first_write_case(tmp_path, monkeypatch, script_answer, final_text, span):
    """One first write with a passing verifier whose answer_span is `span`."""
    for var in ("ATLAS_HTTP", "ATLAS_PATCH", "ATLAS_INTENT", "ATLAS_SPEC", "ATLAS_MATCH_BATCH"):
        monkeypatch.setenv(var, "0")
    monkeypatch.delenv("ATLAS_LOOK", raising=False)
    monkeypatch.setattr(store, "DB", tmp_path / "write.db")
    monkeypatch.setattr(store, "DB_URL", None)
    monkeypatch.setattr(sg, "OUT", tmp_path / "gen")
    m = {"site": SITE, "base_url": f"https://{SITE}/", "version": 1, "templates": [],
         "connectors": [], "site_actions": [], "pages": [], "links": []}
    monkeypatch.setattr(store, "get", lambda site: m)
    c = store.conn()
    c.execute("INSERT INTO active VALUES (?, 1, 'now', 'test')", (SITE,))
    c.commit()
    calls = []

    def call(model, system, user, **kw):
        if system is sg.VERIFIER:
            calls.append("verify")
            j = {"verdict": "pass", "answer_span": span, "reason": "fake", "next": ""}
        else:
            calls.append("write")
            j = {"shape": "page update date", "params": {},
                 "code": "def run(page, params):\n    return page_title(page)"}
        return {"json": j, "text": "", "usd": 0.001, "latency_s": 0.01}

    def execute(path, key=None, params=None, timeout=90):
        return {"answer": script_answer, "final_url": f"https://{SITE}/catalogue/x/index.html",
                "final_text": final_text, "error": None, "run_s": 0.01, "password_input": False}

    monkeypatch.setattr(sg.llm, "call", call)
    monkeypatch.setattr(sg, "execute", execute)
    monkeypatch.setattr(sg.drift, "entry_fingerprint", lambda code, fallback_url=None: None)
    task = {"id": "write-quote", "site": SITE, "start_url": f"https://{SITE}/",
            "task": "When was the page updated?"}
    return sg.solve_script(task, "fake", max_writes=1, reuse=False), calls


def test_first_write_installs_verbatim_verifier_quote_instead_of_unreconciled_raw(tmp_path, monkeypatch):
    """Different date forms of one value: the verified page span answers, but exact replay stays unindexed."""
    got, calls = _first_write_case(
        tmp_path, monkeypatch, "27 Nov 2026", "Updated 27 Nov 2026. ISO date: 2026-11-27.", "2026-11-27")
    assert calls == ["write", "verify"]
    assert got["verified"] and got["answer"] == "2026-11-27"
    shapes = store.shapes_for(SITE)
    assert len(shapes) == 1
    assert shapes[0]["answer_sig"]["fix"]["verify_always"] is True
    assert store.indexed_task(SITE, "When was the page updated?") is None


def test_first_write_with_reconciled_verifier_quote_is_exact_indexed(tmp_path, monkeypatch):
    got, calls = _first_write_case(
        tmp_path, monkeypatch, "27 Nov 2026", "Updated 27 Nov 2026. ISO date: 2026-11-27.", "27 Nov 2026")
    assert calls == ["write", "verify"]
    assert got["verified"] and got["answer"] == "27 Nov 2026"
    assert store.indexed_task(SITE, "When was the page updated?") is not None


@pytest.mark.parametrize("span", ["", "not on the page"])
def test_first_write_without_a_valid_verifier_quote_is_refused_and_not_indexed(tmp_path, monkeypatch, span):
    got, calls = _first_write_case(
        tmp_path, monkeypatch, "27 Nov 2026", "Updated 27 Nov 2026. ISO date: 2026-11-27.", span)
    assert calls == ["write", "verify"]
    assert not got["verified"] and got["answer"] is None
    assert store.shapes_for(SITE) == []
    assert any("missing or ungrounded quote span" in e for e in got["errors"])


def test_dynamic_suffix_filters_blocked_site_actions(monkeypatch):
    m = _cache_map()
    m["site_actions"].append({
        "name": "blocked_endpoint", "kind": "api", "description": "A blocked endpoint.",
        "url_template": "/blocked?q={query}", "blocked": True,
    })
    hits = [{"action": "blocked_endpoint", "score": 2.0}, {"action": "site_search", "score": 1.0}]
    monkeypatch.setattr(sg.lookup, "search", lambda site, text, k=8: (hits, 0.0))
    monkeypatch.setattr(sg.lookup, "search_pages", lambda site, text, k=20: ([], 0.0))
    ctx = sg.dynamic_map_context(m, "search for a book", "https://cachetest.example/kind_01/alpha")
    assert "site_search" in ctx
    assert "blocked_endpoint" not in ctx and "/blocked?q=" not in ctx


def test_gate_audit_recognizes_exact_pre_pr_observation_footer(tmp_path, monkeypatch):
    from eval import gate_audit

    monkeypatch.setattr(store, "DB", tmp_path / "audit.db")
    monkeypatch.setattr(store, "DB_URL", None)
    monkeypatch.setattr(sg, "OUT", tmp_path / "generated")
    code = "def run(page, params):\n    return page_title(page)\n"
    path = sg.write_file(SITE, EXAMPLE, code, 1)
    current_line = f"_OBS_JS = {sg.OBS_JS!r}\n"
    legacy_line = f"_OBS_JS = {sg.OBS_JS_PRE_PASSWORD!r}\n"
    src = path.read_text(encoding="utf-8")
    assert current_line in src
    path.write_text(src.replace(current_line, legacy_line, 1), encoding="utf-8")
    store.save_shape(SITE, "availability of the book {title}", "book", {"title": "Sharp Objects"}, str(path),
                     sg.answer_sig("yes"), EXAMPLE)

    report = gate_audit.audit_stored()
    assert report["scripts_checked"] == 1
    assert report["violations"] == []

    mutated = path.read_text(encoding="utf-8").replace('document.querySelector("main, [role=main], #content, article")',
                                                       'document.querySelector("main, [role=main], #changed")', 1)
    path.write_text(mutated, encoding="utf-8")
    report = gate_audit.audit_stored()
    assert report["violations"]
    assert all(v["why"].startswith("guard:") for v in report["violations"])


def test_public_page_header_sign_in_link_is_not_a_sign_in_wall(monkeypatch):
    res = {"answer": "unknown", "final_url": "https://babeljs.io/docs/book", "final_text": "unknown public docs",
           "error": None, "password_input": False, "final_controls": [],
           "final_links": [("Sign in", "https://babeljs.io/login")]}
    assert not sg.sign_in_wall(res)
    assert _form_only_case(monkeypatch, "$5", "unknown", final_links=[("Sign in", "https://babeljs.io/login")])


@pytest.mark.parametrize("nav_text", ["Sign in\nView cart", "Sign in\nOverview"])
def test_header_nav_text_after_a_sign_in_link_is_not_a_sign_in_wall(nav_text):
    res = {"answer": "unknown", "final_url": "https://babeljs.io/docs/book", "final_text": nav_text + "\nunknown",
           "error": None, "password_input": False, "final_controls": [], "final_links": []}
    assert not sg.sign_in_wall(res)
    walled = {**res, "final_text": "Sign in to view your documents"}
    assert sg.sign_in_wall(walled)
