"""Offline checks for drift-tolerant saved-script replay (atlas/drift.py + scriptgen reuse paths).

Fake model, fake browser, fake HTTP: no spend, no network. Fixture HTML lives in tests/fixtures/.

1. A replay that passes the answer checks but lands on a different page template stays a pass:
   the drift is logged and the new fingerprint is saved.
2. A reworded task (same slot values, other words) or a moved host finds the saved script by
   intent with no match call; a cheap preflight (load the entry page, compare fingerprints)
   gates the replay, and the verifier still checks the answer.
3. A refused replay gets ONE patch call that may replace, insert or prepend steps.
"""
import hashlib
import threading
import time
from pathlib import Path

import pytest

from atlas import compiled, drift, store
from atlas import scriptgen as sg

FIX = Path(__file__).parent / "fixtures"
SITE = "books.toscrape.com"
EX = "What does the book 'Sharp Objects' cost?"
SHAPE = "price of the book {title}"
CODE = ("def run(page, params):\n"
        "    goto(page, 'https://books.toscrape.com/catalogue/sharp-objects_331/index.html')\n"
        "    return read_field(page, 'p.price_color')")


def r(j, usd=0.001):
    return {"json": j, "text": "", "usd": usd, "latency_s": 0.01}


def _map(site=SITE, base=None):
    return {"site": site, "base_url": base or f"https://{site}/", "version": 1,
            "templates": [{"id": "book", "patterns": ["/catalogue/{p}/index.html"],
                           "regexes": [r"^/catalogue/[^/]+/index\.html$"], "fields": [], "lists": [], "kv": []}],
            "connectors": [], "site_actions": [], "pages": [], "links": []}


class World:
    """Fake model (by prompt kind), fake script runner and fake HTTP fetch. Records everything."""

    def __init__(self, monkeypatch, tmp_path, site=SITE):
        monkeypatch.setattr(store, "DB", tmp_path / "t.db")
        monkeypatch.setattr(sg, "OUT", tmp_path / "gen")
        self.site = site
        self.maps = {site: _map(site)}
        monkeypatch.setattr(store, "get", lambda s, v=None: self.maps.get(s))
        monkeypatch.setattr(store, "active_version", lambda s: 1 if s in self.maps else None)
        monkeypatch.setattr(sg, "map_context", lambda *a: "MAP")
        c = store.conn()
        c.execute(f"INSERT INTO active VALUES ('{site}', 1, 'now', 'test')")
        c.commit()
        self.pages = {"Sharp Objects": "£47.82", "Tipping the Velvet": "£53.74"}
        self.calls, self.runs, self.fetches = [], [], []
        self.lock = threading.Lock()
        self.tmp = tmp_path
        self.template = "book"            # what the run's final URL classifies as
        self.match = {"key": ""}          # model matcher's reply
        self.verdict = lambda ans: "pass"
        self.patch = {"edits": []}        # PATCHER reply
        self.fail_runs = 0                # first N runs of a script error out (cookie banner)
        self.fetched = {}                 # url -> html (drift.preflight / fingerprint)
        self.automapped = []
        monkeypatch.setattr(sg.llm, "call", self.call)
        monkeypatch.setattr(sg, "execute", self.execute)
        monkeypatch.setattr(sg, "final_template", lambda m, url: self.template)
        monkeypatch.setattr(compiled, "fetch", self.fetch)
        from atlas import automap
        monkeypatch.setattr(automap, "ensure_map", self.ensure_map)

    def ensure_map(self, site, start, **kw):
        self.automapped.append(site)
        return None, {"mapped": False, "external": None, "error": "no map in test"}

    def fetch(self, url, timeout=15.0):
        with self.lock:
            self.fetches.append(url)
        html = self.fetched.get(url)
        if html is None:
            return "", url, 404
        return html, url, 200

    def call(self, model, system, user, **kw):
        if system is sg.MATCHER:
            kind, j = "match", dict(self.match)
        elif system is sg.VERIFIER:
            ans = user.split("Answer returned: ")[1].split("\n")[0].strip("'")
            kind, j = "verify", {"verdict": self.verdict(ans), "answer_span": "", "reason": "fake", "next": ""}
        elif system is sg.PATCHER:
            kind, j = "patch", dict(self.patch)
        else:
            kind, j = "write", {"shape": SHAPE, "params": {"title": "Sharp Objects"}, "code": CODE}
        with self.lock:
            self.calls.append(kind)
        return r(j, usd={"match": 0.001, "verify": 0.005, "patch": 0.004}.get(kind, 0.0128))

    def execute(self, path, key=None, params=None, timeout=90):
        title = (params or {}).get("title") or "Sharp Objects"
        with self.lock:
            self.runs.append((str(path), key, title))
            n = len(self.runs)
        time.sleep(0.01)
        if n <= self.fail_runs:
            return {"answer": None, "final_url": f"https://{key or self.site}/",
                    "final_text": "We use cookies", "error": "TimeoutError: locator.click: overlay intercepts"}
        ans = self.pages.get(title, "")
        host = key or self.site
        return {"answer": ans or None, "final_url": f"https://{host}/catalogue/x/index.html",
                "final_text": f"{title} costs {ans}. In stock.", "error": None if ans else "not found",
                "run_s": 0.01}

    def seed(self, shape=SHAPE, slots=None, site=SITE, task=EX, fingerprint=None, code=None):
        self._seed_n = getattr(self, "_seed_n", 0) + 1
        path = self.tmp / f"{self._seed_n}_{site.replace('.', '_')}.py"
        path.write_text("# --- end helpers ---\n" + (code or CODE) + "\n_OBS_JS = 'x'", encoding="utf-8")
        key = store.save_shape(site, shape, "book", slots or {"title": "Sharp Objects"}, str(path),
                               sg.answer_sig("£47.82"), task, fingerprint=fingerprint)
        store.index_task(site, task, key, slots or {"title": "Sharp Objects"}, sg.answer_sig("£47.82"))
        return key

    def task(self, text, site=None):
        site = site or self.site
        return {"id": "t", "site": site, "start_url": f"https://{site}/", "task": text}


@pytest.fixture
def world(monkeypatch, tmp_path):
    return World(monkeypatch, tmp_path)


# --- Fix 1: a passed replay with a new fingerprint stays a pass ----------------------------------------------------

def test_drifted_template_stays_a_pass_and_saves_the_fingerprint(world):
    """A/B variant: the answer page now classifies as a different template. The replay used to be
    refused as 'ended on page kind X instead of Y'; now it passes, the drift is logged and the
    stored fingerprint is updated."""
    key = world.seed()
    world.template = "book_v2"  # the site changed cosmetically: new page kind
    got = sg.solve_script(world.task(EX), "fake", reuse=True)
    assert got["verified"] and got["reuse"] == "exact" and got["answer"] == "£47.82"
    assert got["drift"] == {"template_want": "book", "template_got": "book_v2"}
    assert got["llm_calls"] == 0
    sh = next(s for s in store.shapes_for(SITE) if s["key"] == key)
    assert sh["template"] == "book_v2"  # the new fingerprint is saved, not re-flagged next time


def test_drift_then_second_replay_is_clean(world):
    world.seed()
    world.template = "book_v2"
    sg.solve_script(world.task(EX), "fake", reuse=True)
    got = sg.solve_script(world.task(EX), "fake", reuse=True)
    assert got["verified"] and "drift" not in got  # the new fingerprint was saved, not re-flagged


def test_wrong_page_without_answer_still_refuses(world):
    """Drift tolerance is not a free pass: a run whose answer is not verbatim on the page still fails."""
    world.seed()
    world.pages["Sharp Objects"] = ""
    world.template = "book_v2"
    got = sg.solve_script(world.task(EX), "fake", reuse=True)
    assert "exact replay refused" in "; ".join(got["errors"])


# --- Fix 3: a patch may insert or prepend steps (one call) ---------------------------------------------------------

def test_apply_patch_replace_and_insert():
    code = ("def run(page, params):\n"
            "    goto(page, 'https://x.test/a')\n"
            "    price = read_field(page, 'p.price')\n"
            "    return price")
    got = drift.apply_patch(code, [{"op": "insert_before", "step": 2,
                                    "code": "page.get_by_role('button', name='Accept').click()"},
                                   {"op": "replace", "step": 2, "code": "price = read_field(page, 'p.price-now')"}])
    lines = [ln.strip() for ln in got.splitlines() if ln.strip() and not ln.strip().startswith("def")]
    assert lines[0] == "goto(page, 'https://x.test/a')"
    assert lines[1] == "page.get_by_role('button', name='Accept').click()"
    assert lines[2] == "price = read_field(page, 'p.price-now')"
    compile(got, "x", "exec")


def test_apply_patch_prepend_and_append():
    code = "def run(page, params):\n    x = 1\n    return x"
    got = drift.apply_patch(code, [{"op": "prepend", "code": "goto(page, 'https://x.test/')"}])
    assert "goto(page, 'https://x.test/')\n    x = 1" in got
    got = drift.apply_patch(code, [{"op": "append", "code": "x = 2"}])
    assert "x = 2\n    return x" in got  # appended before the return, not after it


def test_apply_patch_rejects_bad_edits():
    code = "def run(page, params):\n    return 'x'"
    with pytest.raises(drift.PatchError):
        drift.apply_patch(code, [{"op": "replace", "step": 9, "code": "x"}])
    with pytest.raises(drift.PatchError):
        drift.apply_patch(code, [{"op": "wat", "step": 1, "code": "x"}])
    with pytest.raises(drift.PatchError):
        drift.apply_patch(code, [{"op": "replace", "step": 1, "code": "def broken(:"}])


def test_inserted_cookie_banner_heals_with_prepended_steps(world):
    """The saved script dies on a new consent overlay. One PATCH call prepends the dismissal;
    the patched script is run, checked and verified, then replaces the saved one."""
    world.seed()
    world.fail_runs = 1
    world.patch = {"edits": [{"op": "prepend", "code": "page.get_by_role('button', name='Accept all').click()"}],
                   "reason": "consent overlay intercepts the click"}
    got = sg.solve_script(world.task(EX), "fake", reuse=True)
    assert got["verified"] and got["answer"] == "£47.82"
    assert world.calls == ["patch", "verify"]
    assert got["patched"] is True
    sh = store.shapes_for(SITE)[0]
    src = Path(sh["path"]).read_text()
    assert "Accept all" in src


def test_patch_is_limited_to_one_call(world):
    """A second refused replay must not get another patch turn: one repair, then the write path."""
    world.seed()
    world.fail_runs = 3                       # the replay and the patched run both fail
    world.patch = {"edits": [{"op": "prepend", "code": "x = 1"}]}
    sg.solve_script(world.task(EX), "fake", reuse=True)
    kinds = [k for k in world.calls if k == "patch"]
    assert kinds == ["patch"]                 # exactly one patch call
    assert "write" in world.calls             # then it fell through to a fresh write


def test_patch_repair_heals_directly(world):
    """The shared repair used by both solve_script and `globe --heal`: one PATCH call, patch applied,
    verified, saved script replaced."""
    world.seed()
    entry = store.indexed_task(SITE, EX)
    world.patch = {"edits": [{"op": "prepend", "code": "page.get_by_role('button', name='Accept all').click()"}]}
    spent = {"llm_calls": 0, "usd": 0.0}

    def spend(r, ph):
        spent["llm_calls"] += 1
        spent["usd"] += r["usd"]

    res = {"answer": None, "final_url": f"https://{SITE}/", "final_text": "We use cookies",
           "error": "TimeoutError: overlay intercepts"}
    got = sg.patch_repair(world.task(EX), SITE, world.maps[SITE], entry, entry["params"], res,
                          "script error: TimeoutError", "fake", "fake", spend,
                          run_fn=lambda p, pa: world.execute(p, key=SITE, params=pa))
    assert got and got[1]["answer"] == "£47.82" and spent["llm_calls"] == 2  # patch + verify
    assert "Accept all" in Path(store.shapes_for(SITE)[0]["path"]).read_text()


def test_patch_cannot_sneak_a_credential_fill(world):
    """The safety gate is unchanged on repair: patched code goes through guard() like a write."""
    world.seed()
    world.fail_runs = 1
    world.patch = {"edits": [{"op": "prepend", "code": "page.fill('input[name=password]', 'hunter2')"}]}
    got = sg.solve_script(world.task(EX), "fake", reuse=True)
    assert "patch rejected" in "; ".join(got["errors"]) and got.get("patched") is not True
    assert not any("hunter2" in Path(p).read_text() for p, _, _ in world.runs)


# --- Fix 2: intent lookup across hosts and rewordings, with a fingerprint preflight ---------------------------------

def test_reworded_task_finds_the_script_with_no_match_call(world):
    """Same slot value, different words: intent match replaces the paid matcher; the verifier stays."""
    html = (FIX / "book_v1.html").read_text()
    world.seed(fingerprint=drift.skeleton_tokens(html))
    world.fetched["https://books.toscrape.com/catalogue/sharp-objects_331/index.html"] = html
    got = sg.solve_script(world.task("How much does 'Sharp Objects' cost?"), "fake", reuse=True)
    assert got["verified"] and got["answer"] == "£47.82" and got["reuse"] == "intent"
    assert "match" not in world.calls and world.calls == ["verify"]


def test_intent_picks_the_asked_item_when_two_are_named(world):
    """"What does 'A' cost, now that 'B' sold out?" — the slot value is the item in the slot's position,
    not the example's value merely mentioned in passing. (The verbatim-fill version of this test returned
    the passing book's price.)"""
    html = (FIX / "book_v1.html").read_text()
    world.seed(fingerprint=drift.skeleton_tokens(html))
    world.fetched["https://books.toscrape.com/catalogue/sharp-objects_331/index.html"] = html
    got = sg.solve_script(world.task("What does the book 'Tipping the Velvet' cost, "
                                     "now that 'Sharp Objects' is sold out?"), "fake", reuse=True)
    assert got["verified"] and got["answer"] == "£53.74" and got["params"]["title"] == "Tipping the Velvet"


def test_preflight_blocks_a_changed_entry_page(world):
    """The entry page no longer resembles the stored fingerprint: the intent replay is skipped
    before the saved script runs, and the paid matcher takes over."""
    html = (FIX / "book_v1.html").read_text()
    world.seed(fingerprint=drift.skeleton_tokens(html))
    world.fetched["https://books.toscrape.com/catalogue/sharp-objects_331/index.html"] = \
        "<html><body class='other'><h1>Completely different page</h1></body></html>"
    sg.solve_script(world.task("How much does 'Sharp Objects' cost?"), "fake", reuse=True)
    assert "match" in world.calls                 # fell back to the paid matcher
    assert len(world.runs) == 1                   # only the fresh write's run; the saved script never ran


def test_moved_domain_finds_and_retargets_the_script(world, tmp_path):
    """books moved to books-new.test: the same task finds the old host's script by intent, the
    preflight sees the same entry page on the new host, and the run is retargeted."""
    html = (FIX / "book_v1.html").read_text()
    world.seed(fingerprint=drift.skeleton_tokens(html))
    new_site = "books-new.test"
    world.fetched["https://books-new.test/catalogue/sharp-objects_331/index.html"] = html  # same page, new host
    got = sg.solve_script(world.task(EX, site=new_site), "fake", reuse=True)
    assert got["verified"] and got["answer"] == "£47.82" and got["reuse"] == "intent_host"
    assert world.automapped == []                # no fresh mapping was needed
    assert "match" not in world.calls and world.calls == ["verify"]
    run_hosts = {k for _, k, _ in world.runs}
    assert run_hosts == {new_site}
    sh = store.shapes_for(new_site)              # the retargeted script is saved under the new host
    assert sh and new_site in Path(sh[0]["path"]).read_text()


def test_moved_domain_does_not_borrow_a_stale_task_index(world, monkeypatch):
    old_key = world.seed()
    with store.tx() as c:
        c.execute("UPDATE active SET version=2 WHERE site=?", (SITE,))
    monkeypatch.setattr(store, "active_version", lambda site: 2 if site == SITE else None)
    assert world.seed(slots={"title": "Another Book"}, task="What does the book 'Another Book' cost?") == old_key

    new_site = "books-new.test"
    assert drift.intent_candidate(world.task(EX, site=new_site), new_site, []) == (None, {}, "", "")


def test_moved_domain_wrong_match_falls_through(world):
    """A similar task on an unrelated site must not borrow the script: preflight sees a different
    page and the task falls through to automap + write, never returning the wrong answer."""
    html = (FIX / "book_v1.html").read_text()
    world.seed(fingerprint=drift.skeleton_tokens(html))
    new_site = "recipes.example.org"
    world.fetched["https://recipes.example.org/catalogue/sharp-objects_331/index.html"] = \
        "<html><body><h1>Best soup recipes</h1></body></html>"
    got = sg.solve_script(world.task(EX, site=new_site), "fake", reuse=True)
    assert got.get("reuse") != "intent_host"
    assert not got.get("verified")


def test_intent_lookup_unit(monkeypatch):
    monkeypatch.setattr(store, "all_indexed", lambda: [])
    shapes = [{"key": "k1", "shape": "price of the book {title}", "slots": {"title": "Sharp Objects"},
               "example_task": "What does the book 'Sharp Objects' cost?"},
              {"key": "k2", "shape": "UPC of the book {title}", "slots": {"title": "Sharp Objects"},
               "example_task": "Give the UPC of 'Sharp Objects'."}]
    hit, params, mode, src = drift.intent_candidate({"task": "How much does 'Sharp Objects' cost?",
                                                    "site": SITE}, SITE, shapes)
    assert hit["key"] == "k1" and params == {"title": "Sharp Objects"} and mode == "reword"
    hit, _, _, _ = drift.intent_candidate({"task": "Who wrote 'Sharp Objects'?", "site": SITE}, SITE, shapes)
    assert hit is None  # different question kind: not an intent match


# --- globe: the zero-call drift sweep --------------------------------------------------------------------------------

def test_globe_sweep_counts(world, monkeypatch):
    """Three saved scripts: one clean replay (pass), one that still answers on a moved page kind
    (drift -> healed), one that fails its checks (broken). The drifted shape gets the new
    fingerprint saved."""
    world.seed()
    k2 = world.seed(shape="UPC of the book {title}", slots={"title": "Sharp Objects"},
                    task="Give the UPC of 'Sharp Objects'.",
                    code="def run(page, params):\n    goto(page, 'https://books.toscrape.com/x')\n    return read_field(page, 'td.upc')")
    world.seed(shape="category of the book {title}", slots={"title": "Sharp Objects"},
               task="Which category is 'Sharp Objects' in?",
               code="def run(page, params):\n    goto(page, 'https://books.toscrape.com/x')\n    return read_field(page, 'a.crumb')")
    monkeypatch.setattr(sg, "final_template", lambda m, url: "book_v2" if "v2" in url else "book")

    def run(path, params, site):
        src = Path(path).read_text()
        if "a.crumb" in src:
            return {"answer": None, "final_url": f"https://{site}/x", "final_text": "oops", "error": "TimeoutError"}
        if "td.upc" in src:
            return {"answer": "£53.74", "final_url": f"https://{site}/v2/p", "final_text": "now £53.74", "error": None}
        return {"answer": "£47.82", "final_url": f"https://{site}/p", "final_text": "it costs £47.82", "error": None}

    def check(res, entry, site):
        return sg.reuse_check(res, site, world.maps.get(site), entry, exact=True)

    rep = drift.sweep(run, check)
    assert rep["counts"] == {"pass": 1, "drift": 1, "broken": 1, "healed": 1}
    sh2 = next(s for s in store.shapes_for(SITE) if s["key"] == k2)
    assert sh2["template"] == "book_v2"      # healed: the new fingerprint is saved
    rep = drift.sweep(run, check)
    assert rep["counts"]["pass"] == 2 and rep["counts"]["drift"] == 0  # next sweep is clean


# --- fingerprint helpers (offline, fixture HTML) -------------------------------------------------------------------

def test_skeleton_tokens_ignore_cosmetic_change():
    a = drift.skeleton_tokens((FIX / "book_v1.html").read_text())
    b = drift.skeleton_tokens((FIX / "book_v2_ab.html").read_text())
    assert drift.overlap(b, a) >= 0.6       # A/B variant: same bones
    c = drift.skeleton_tokens("<html><body><p>nothing alike</p></body></html>")
    assert drift.overlap(c, a) < 0.2


def test_skeleton_tokens_tolerate_an_inserted_banner():
    a = drift.skeleton_tokens((FIX / "book_v1.html").read_text())
    b = drift.skeleton_tokens((FIX / "book_banner.html").read_text())
    assert drift.overlap(b, a) >= 0.7       # one inserted div does not break the fingerprint


def test_scriptgen_indexes_with_the_verified_shape_identity(world, monkeypatch):
    """A shape reuse passes the script hash/map version it actually ran into index_task."""
    world.seed()
    real_index_task = store.index_task
    calls = []

    def spy(*args, **kwargs):
        calls.append(kwargs)
        return real_index_task(*args, **kwargs)

    monkeypatch.setattr(store, "index_task", spy)
    got = sg.solve_script(world.task("What does the book 'Tipping the Velvet' cost?"), "fake", reuse=True)
    assert got["verified"] and got["reuse"] == "shape"
    row = store.conn().execute("SELECT code, map_version FROM shapes WHERE site=? AND shape_key=?",
                               (SITE, got["shape_key"])).fetchone()
    assert calls
    assert calls[-1]["expected_code_sha"] == hashlib.sha256(row[0].encode("utf-8")).hexdigest()
    assert calls[-1]["expected_map_version"] == row[1] == 1


def test_exact_repeat_end_to_end_is_zero_call_and_case_sensitive(world, monkeypatch):
    """Solve once (fake writer + verifier), then the identical text again: an exact hit with no model call.
    A case-changed wording is never an exact hit (it may only go through shape reuse and its verifier).
    Zero-call exact replay of an identity slot ('title') needs record-bound identity, so the fake run carries the
    harness-owned record snapshot every real browser run has (built from its page text)."""
    from atlas import recordbind

    def execute(*a, **k):
        res = world.execute(*a, **k)
        if res.get("answer"):
            html = f"<html><body><main><p>{res['final_text']}</p></main></body></html>"
            res["record_snapshots"] = [recordbind.snapshot_from_html(html, res["final_url"])]
        return res
    monkeypatch.setattr(sg, "execute", execute)
    first = sg.solve_script(world.task(EX), "fake", reuse=True)
    assert first["verified"] and first["reuse"] is None and first["llm_calls"] >= 2
    assert store.indexed_task(SITE, EX) is not None

    calls_before = len(world.calls)
    again = sg.solve_script(world.task(EX), "fake", reuse=True)
    assert again["verified"] and again["reuse"] == "exact" and again["answer"] == "£47.82"
    assert again["llm_calls"] == 0 and len(world.calls) == calls_before

    assert store.indexed_task(SITE, EX.upper()) is None
    variant = sg.solve_script(world.task(EX.upper()), "fake", reuse=True)
    assert variant["reuse"] != "exact"


# --- Leaf deadline: no new model call or script run starts after the caller's deadline ---------------------------

def test_expired_deadline_starts_nothing_and_abstains(world):
    receipt = sg.solve_step(world.task(EX), "fake", deadline=time.monotonic() - 1)
    assert receipt.status == "abstained" and not receipt.verified and receipt.output is None
    assert world.calls == [] and world.runs == []
    assert any("deadline passed" in e for e in receipt.errors)


def test_deadline_passing_during_the_write_stops_the_run_and_verify(world, monkeypatch):
    seen = []
    real_call = world.call

    def slow_write(model, system, user, **kw):
        seen.append(kw.get("deadline"))
        got = real_call(model, system, user, **kw)
        time.sleep(0.15)  # the write returns after the leaf deadline
        return got
    monkeypatch.setattr(sg.llm, "call", slow_write)
    deadline = time.monotonic() + 0.1
    out = sg.solve_script(world.task(EX), "fake", reuse=True, deadline=deadline)
    assert world.calls == ["write"] and world.runs == []  # no script run, no verifier, no repair write
    assert seen == [deadline]  # the in-flight call got the same deadline for its own retries
    assert out["deadline_expired"] and not out["verified"] and out["answer"] is None
    assert "leaf deadline passed before a script run; abstaining" in out["errors"]


def test_no_deadline_keeps_llm_call_kwargs_unchanged(world, monkeypatch):
    seen = []
    real_call = world.call
    monkeypatch.setattr(sg.llm, "call", lambda m, s, u, **kw: seen.append("deadline" in kw) or real_call(m, s, u, **kw))
    out = sg.solve_script(world.task(EX), "fake", reuse=True)
    assert out["verified"] and seen and not any(seen)
