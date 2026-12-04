"""Store backends: the same checks on SQLite (always) and on Postgres (when ATLAS_TEST_PG_URL names a server the tests
may create throwaway databases on, e.g. postgresql://atlas@127.0.0.1:55432/postgres; skipped otherwise). Offline."""
import hashlib
import os
import sqlite3
import threading
import uuid

import pytest

from atlas import lookup, migrate, store

PG_ADMIN = os.environ.get("ATLAS_TEST_PG_URL")

MAP = {"site": "s.org", "base_url": "https://s.org/", "site_actions": [],
       "templates": [
           {"id": "home", "name": "Home", "purpose": "front page", "patterns": ["/index.html"],
            "regexes": [r"^/index\.html$"], "fields": [], "kv": [], "url_params": [],
            "lists": [{"name": "books", "item_selector": "li.book", "description": "books in the catalogue",
                       "fields": [{"name": "title", "rel": "a", "attr": "text"}]}]},
           {"id": "book", "name": "Book page", "purpose": "one book", "patterns": ["/book/{p}"],
            "regexes": [r"^/book/(?P<p>[^/]+)$"], "lists": [], "kv": [], "url_params": [],
            "fields": [{"name": "price", "selector": "p.price", "attr": "text", "description": "price in pounds"}]}],
       "connectors": [{"id": "C1", "from": "home", "to": "book", "link_sel": "li.book a", "labelled": True,
                       "name": "open_book", "role": "navigate", "match_by": "text"}],
       "pages": [{"url": "https://s.org/book/sharp-objects", "title": "Sharp Objects", "h1": "Sharp Objects",
                  "headings": ["Product Description"]}],
       "links": [{"url": "https://s.org/category/poetry_23/index.html", "texts": ["Poetry"]}]}


@pytest.fixture(params=["sqlite", "pg"])
def backend(request, tmp_path, monkeypatch):
    monkeypatch.setattr(store, "EXPORT", tmp_path / "maps")
    monkeypatch.setattr(store, "EXPORT_PRIVATE", tmp_path / "private")
    monkeypatch.setattr(store, "SCRIPT_CACHE", tmp_path / "cache")
    if request.param == "sqlite":
        monkeypatch.setattr(store, "DB", tmp_path / "t.db")
        monkeypatch.setattr(store, "DB_URL", None)
        yield "sqlite"
        return
    if not PG_ADMIN:
        pytest.skip("set ATLAS_TEST_PG_URL to run the Postgres variant")
    import psycopg
    name = f"atlas_t_{uuid.uuid4().hex[:10]}"
    with psycopg.connect(PG_ADMIN, autocommit=True) as a:
        a.execute(f"CREATE DATABASE {name}")
    url = PG_ADMIN.rsplit("/", 1)[0] + "/" + name
    monkeypatch.setattr(store, "DB", store._CODE_DB)  # nothing re-pointed: ATLAS_DB_URL is used
    monkeypatch.setattr(store, "DB_URL", url)
    yield "pg"
    for c in store._local.__dict__.get("pg", {}).values():
        c.close()
    store._local.__dict__.get("pg", {}).clear()
    with psycopg.connect(PG_ADMIN, autocommit=True) as a:
        a.execute(f"DROP DATABASE IF EXISTS {name} WITH (FORCE)")


def test_backend_is_the_one_asked_for(backend):
    assert isinstance(store.conn(), store.PG) == (backend == "pg")


def test_versions_activate_rollback_events_and_search(backend):
    v1 = store.save("s.org", MAP, None, ["note"], 0.5)
    store.activate("s.org", v1)
    v2 = store.save("s.org", {**MAP, "templates": MAP["templates"][:1]}, v1, [], 0.1)
    assert (v1, v2) == (1, 2) and store.get("s.org", v2)["parent"] == 1
    store.activate("s.org", v2)
    assert store.active_version("s.org") == 2
    assert [v["status"] for v in store.versions("s.org")] == ["retired", "active"]
    assert store.versions("s.org")[1]["diff"]["removed"] == ["book"]
    store.rollback("s.org", v1, "test")
    assert store.active_version("s.org") == 1 and store.get("s.org")["version"] == 1
    assert store.notes("s.org", 1) == ["note"]
    hits, _ = lookup.search("s.org", "what is the price of the book")
    assert hits and hits[0]["action"] == "read_book" and hits[0]["score"] > 0
    pages, _ = lookup.search_pages("s.org", "books in poetry category")
    assert {p["url"] for p in pages} >= {"https://s.org/category/poetry_23/index.html"}
    assert any(p["visited"] for p in lookup.search_pages("s.org", "sharp objects")[0])
    assert lookup.search("s.org", "the of a")[0] == []
    ev = [r[0] for r in store.conn().execute("SELECT event FROM events WHERE site=? ORDER BY ts", ("s.org",)).fetchall()]
    assert ev.count("saved") == 2 and "rollback" in ev
    store.log_event("s.org", 1, "stale_check", "{}")
    assert store.conn().execute("SELECT COUNT(*) FROM events WHERE event='stale_check'").fetchone()[0] == 1


def _activate(site="s.org", v=3):
    c = store.conn()
    c.execute("INSERT INTO active VALUES (?, ?, 'now', 'test')", (site, v))
    c.commit()


def _table_cols(table):
    c = store.conn()
    if isinstance(c, store.PG):
        rows = c.execute("SELECT column_name FROM information_schema.columns WHERE table_name=?", (table,)).fetchall()
        return {r[0] for r in rows}
    return {r[1] for r in c.execute(f"PRAGMA table_info({table})")}


def test_task_index_code_sha_migration(backend):
    """A pre-fix task_index table gains the nullable code_sha column on both backends, idempotently."""
    old = ("CREATE TABLE task_index(site TEXT, task_key TEXT, shape_key TEXT, params_json TEXT, map_version INTEGER, "
           "answer_sig_json TEXT, verified_at TEXT, PRIMARY KEY(site, task_key))")
    if backend == "sqlite":
        c = sqlite3.connect(store.DB)
        c.execute(old)
        c.commit()
        c.close()
    else:
        import psycopg
        with psycopg.connect(store.DB_URL, autocommit=True) as c:
            c.execute(old)
    assert "code_sha" in _table_cols("task_index")
    if backend == "pg":  # simulate a process restart: a fresh pooled connection must run the migration again
        for pooled in store._local.__dict__.get("pg", {}).values():
            pooled.close()
        store._local.__dict__.get("pg", {}).clear()
        store._pg_ready.discard(store.DB_URL)
    assert "code_sha" in _table_cols("task_index")  # a second connection/migration pass is a no-op


def test_shape_code_is_stored_and_runs_where_the_file_is_gone(backend, tmp_path):
    _activate()
    f = tmp_path / "gen" / "price_1234.py"
    f.parent.mkdir()
    f.write_text("def run(page, params):\n    return 'x'\n", encoding="utf-8")
    k = store.save_shape("s.org", "price of {title}", "book", {"title": "A"}, str(f), {"kind": "money"}, "Price of A?",
                         {"cur": "GBP"})
    store.index_task("s.org", "Price of A?", k, {"title": "A"}, {"kind": "money"})
    first = store.shapes_for("s.org")[0]
    assert first["path"] != str(f) and first["path"].startswith(str(tmp_path / "cache"))  # always content-addressed
    f.unlink()  # another machine: the stored path does not exist there
    sh = store.shapes_for("s.org")[0]
    assert sh["path"] == first["path"]
    assert open(sh["path"], encoding="utf-8").read() == "def run(page, params):\n    return 'x'\n"
    assert sh["fixed"] == {"cur": "GBP"}
    ix = store.indexed_task("s.org", "Price of A?")
    assert ix["path"] == sh["path"] and ix["params"] == {"title": "A"}
    store.shape_used("s.org", k, True)
    store.shape_used("s.org", k, False)
    assert (store.shapes_for("s.org")[0]["uses"], store.shapes_for("s.org")[0]["fails"]) == (1, 1)
    f.write_text("def run(page, params):\n    return 'y'\n", encoding="utf-8")
    store.save_shape("s.org", "price of {title}", "book", {"title": "B"}, str(f), {}, "Price of B?")  # re-verify
    assert store.shapes_for("s.org")[0]["uses"] == 0  # replaced, like INSERT OR REPLACE


@pytest.mark.parametrize("live_verified", [False, True])
def test_indexed_task_does_not_reuse_a_replaced_shape_after_remap(backend, tmp_path, live_verified):
    site, task = "s.org", "Price of A?"
    v1 = store.save(site, MAP, None, [], 0)
    store.activate(site, v1)
    old = tmp_path / "old.py"
    old.write_text("# original script", encoding="utf-8")
    k = store.save_shape(site, "price of {title}", "book", {"title": "A"}, str(old), {}, task)
    store.index_task(site, task, k, {"title": "A"}, {"kind": "money"})
    assert open(store.indexed_task(site, task)["path"], encoding="utf-8").read() == "# original script"

    v2 = store.save(site, {**MAP, "revision": 2}, v1, [], 0)
    store.activate(site, v2)
    new = tmp_path / "new.py"
    new.write_text("# replacement script", encoding="utf-8")
    assert store.save_shape(site, "price of {title}", "book", {"title": "B"}, str(new), {}, "Price of B?",
                            live_verified=live_verified) == k
    store.index_task(site, "Price of B?", k, {"title": "B"}, {})
    assert store.indexed_task(site, task) is None
    assert store.indexed_task(site, "Unknown task") is None
    assert open(store.indexed_task(site, "Price of B?")["path"], encoding="utf-8").read() == "# replacement script"


def test_indexed_task_only_materializes_the_matching_shape(backend, tmp_path, monkeypatch):
    _activate()
    selected = tmp_path / "selected.py"
    selected.write_text("# script for this task", encoding="utf-8")
    other = tmp_path / "other.py"
    other.write_text("# unrelated script", encoding="utf-8")
    k = store.save_shape("s.org", "price", "book", {}, str(selected), {}, "Price?")
    store.save_shape("s.org", "title", "book", {}, str(other), {}, "Title?")
    store.index_task("s.org", "Price?", k, {}, {})
    selected.unlink()
    other.unlink()
    materialized = []
    local_script = store.local_script

    def record(path, code):
        materialized.append(path)
        return local_script(path, code)

    monkeypatch.setattr(store, "local_script", record)
    assert open(store.indexed_task("s.org", "Price?")["path"], encoding="utf-8").read() == "# script for this task"
    assert materialized == [str(selected)]


def test_indexed_task_verified_without_a_map_only_reuses_a_live_shape(backend, tmp_path):
    site, task = "s.org", "Price?"
    live = tmp_path / "live.py"
    live.write_text("# live\n", encoding="utf-8")
    mapped = tmp_path / "mapped.py"
    mapped.write_text("# mapped\n", encoding="utf-8")
    k = store.save_shape(site, "price", "book", {}, str(live), {}, task, live_verified=True)
    store.index_task(site, task, k, {}, {})
    assert open(store.indexed_task(site, task)["path"], encoding="utf-8").read() == "# live\n"
    _activate()
    assert open(store.indexed_task(site, task)["path"], encoding="utf-8").read() == "# live\n"
    assert store.save_shape(site, "price", "book", {}, str(mapped), {}, task) == k
    assert store.indexed_task(site, task) is None


def test_mapped_shape_code_change_invalidates_indexed_task_without_remap(backend, tmp_path):
    site, task = "s.org", "Mapped price of A?"
    v1 = store.save(site, MAP, None, [], 0)
    store.activate(site, v1)
    script = tmp_path / "mapped.py"
    script.write_text("# mapped script v1\n", encoding="utf-8")
    k = store.save_shape(site, "mapped price of {title}", "book", {"title": "A"}, str(script), {}, task)
    store.index_task(site, task, k, {"title": "A"}, {})
    assert store.indexed_task(site, task) is not None

    script.write_text("# mapped script v2\n", encoding="utf-8")
    assert store.save_shape(site, "mapped price of {title}", "book", {"title": "A"}, str(script), {}, task) == k
    assert store.indexed_task(site, task) is None
    store.index_task(site, task, k, {"title": "A"}, {})
    assert store.indexed_task(site, task) is not None


def test_live_shape_task_indexed_while_mapped_survives_remap(backend, tmp_path):
    """A live-verified shape stays map-independent even when its task was indexed while a map was active."""
    site, task = "s.org", "Live price of A?"
    v1 = store.save(site, MAP, None, [], 0)
    store.activate(site, v1)
    live = tmp_path / "live.py"
    live.write_text("# live script v1\n", encoding="utf-8")
    k = store.save_shape(site, "live price of {title}", "book", {"title": "A"}, str(live), {}, task,
                         live_verified=True)
    store.index_task(site, task, k, {"title": "A"}, {})
    assert open(store.indexed_task(site, task)["path"], encoding="utf-8").read() == "# live script v1\n"

    v2 = store.save(site, {**MAP, "revision": 2}, v1, [], 0)
    store.activate(site, v2)
    assert open(store.indexed_task(site, task)["path"], encoding="utf-8").read() == "# live script v1\n"
    sha1 = hashlib.sha256(live.read_bytes()).hexdigest()
    row = store.conn().execute("SELECT map_version, code_sha FROM task_index WHERE site=? AND task_key=?",
                               (site, store._task_key(task))).fetchone()
    assert row == (None, sha1)

    live.write_text("# live script v2\n", encoding="utf-8")
    assert store.save_shape(site, "live price of {title}", "book", {"title": "A"}, str(live), {}, task,
                            live_verified=True) == k
    assert store.indexed_task(site, task) is None  # changed live code invalidates the old slot binding
    store.index_task(site, task, k, {"title": "A"}, {})
    assert open(store.indexed_task(site, task)["path"], encoding="utf-8").read() == "# live script v2\n"
    sha2 = hashlib.sha256(live.read_bytes()).hexdigest()
    row = store.conn().execute("SELECT map_version, code_sha FROM task_index WHERE site=? AND task_key=?",
                               (site, store._task_key(task))).fetchone()
    assert row == (None, sha2)


def test_script_without_stored_source_is_ineligible_even_when_the_path_exists(backend, tmp_path):
    _activate()
    path = tmp_path / "legacy.py"
    path.write_text("def run(page):\n    return 'mutable'\n", encoding="utf-8")
    for i, missing in enumerate((None, "")):
        task = f"Open the docs {i}"
        store.save_verified_script("s.org", task, str(path))
        c = store.conn()
        c.execute("UPDATE scripts SET code=? WHERE site=? AND task_key=?",
                  (missing, "s.org", store._task_key(task)))
        c.commit()
        c.close()
        assert store.verified_script("s.org", task) is None  # never fall back to the mutable generated path


def test_verified_script_materialises(backend, tmp_path):
    _activate()
    f = tmp_path / "s.py"
    f.write_text("print(1)\n", encoding="utf-8")
    store.save_verified_script("s.org", "Open the docs", str(f))
    f.unlink()
    p = store.verified_script("s.org", "Open the docs")
    assert p != str(f) and open(p, encoding="utf-8").read() == "print(1)\n"


def test_compiled_upsert_counters_and_canary(backend, tmp_path):
    _activate()
    f = tmp_path / "shape.py"
    f.write_text("# shape\n", encoding="utf-8")
    k = store.save_shape("s.org", "task shape", "book", {}, str(f), {}, "Task")
    store.index_task("s.org", "Task", k, {}, {})
    assert store.save_compiled("s.org", "Task", {"steps": [1]}) is True
    store.compiled_used("s.org", "Task")
    store.compiled_used("s.org", "Task", True)
    assert store.compiled_for("s.org", "Task") == {"steps": [1], "uses": 2}
    assert store.save_compiled("s.org", "Task", {"steps": [2]}) is True  # same binding preserves sticky counters
    assert store.compiled_for("s.org", "Task") == {"steps": [2], "uses": 2}
    store.compiled_used("s.org", "Task", False)
    assert store.compiled_for("s.org", "Task") is None
    assert store.save_compiled("s.org", "Task", {"steps": [2]}) is True  # quarantine stays sticky for same binding
    assert store.compiled_for("s.org", "Task") is None
    f.write_text("# shape v2\n", encoding="utf-8")
    k2 = store.save_shape("s.org", "task shape", "book", {}, str(f), {}, "Task")
    store.index_task("s.org", "Task", k2, {}, {})
    assert store.save_compiled("s.org", "Task", {"steps": [3]}) is True  # new binding resets counters & quarantine
    assert store.compiled_for("s.org", "Task") == {"steps": [3], "uses": 0}


def test_runs_rows(backend, monkeypatch):
    store.log_run("t1", {"task_id": "a", "correct": True, "latency_s": 1.5, "ts": "2026-11-21T10:00:00"})
    store.log_run("t1", {"id": "b", "answer": "£3", "nested": {"x": [1, 2]}})
    store.log_run("t2", {"task_id": "c"})
    rows = store.runs("t1")
    assert [r.get("task_id") or r.get("id") for r in rows] == ["a", "b"] and rows[1]["nested"] == {"x": [1, 2]}
    monkeypatch.delenv("ATLAS_RUN_TAG", raising=False)
    store.log_run_opt_in({"task_id": "d"})  # off: nothing written
    monkeypatch.setenv("ATLAS_RUN_TAG", "t2")
    store.log_run_opt_in({"task_id": "e"})
    assert [r["task_id"] for r in store.runs("t2")] == ["c", "e"]


def test_parallel_writers_lose_nothing(backend, tmp_path):
    _activate()
    script = tmp_path / "x.py"
    script.write_text("def run(page, params):\n    return 'x'\n", encoding="utf-8")
    k = store.save_shape("s.org", "q {x}", None, {"x": "1"}, str(script), {}, "q 1")
    errs = []

    def work():
        try:
            for _ in range(10):
                store.shape_used("s.org", k, True)
                store.log_run("par", {"task_id": "t"})
        except Exception as e:  # noqa: BLE001
            errs.append(e)
    ts = [threading.Thread(target=work) for _ in range(6)]
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    assert not errs
    assert store.shapes_for("s.org")[0]["uses"] == 60 and len(store.runs("par")) == 60


def test_migrate_sqlite_to_backend(backend, tmp_path, monkeypatch):
    """Build a source SQLite store with every table filled, migrate it into the backend under test, read it back."""
    src = tmp_path / "src.db"
    f = tmp_path / "gen" / "shape.py"
    f.parent.mkdir()
    f.write_text("def run(page, params):\n    return 2\n", encoding="utf-8")
    target = store.DB_URL if backend == "pg" else str(tmp_path / "dst.db")
    with monkeypatch.context() as m:
        m.setattr(store, "DB", src)
        m.setattr(store, "DB_URL", None)
        v = store.save("s.org", MAP, None, [], 0.2)
        store.activate("s.org", v)
        k = store.save_shape("s.org", "price of {title}", "book", {"title": "A"}, str(f), {}, "Price of A?")
        store.index_task("s.org", "Price of A?", k, {"title": "A"}, {})
        store.save_compiled("s.org", "Price of A?", {"url": "https://s.org/book/a"})
        store.save_verified_script("s.org", "old task", str(f))
        store.log_run("bench", {"task_id": "x"})
        legacy = sqlite3.connect(src)  # a row from before the code column existed
        legacy.execute("UPDATE shapes SET code=NULL")
        legacy.commit()
        legacy.close()
    rep = migrate.migrate(src, target, log=lambda *_: None)
    assert rep["versions"] == 1 and rep["shapes"] == 1 and rep["scripts_without_code"] == 0
    assert rep["runs_added"] == 1 and rep["events_added"] == 2
    again = migrate.migrate(src, target, log=lambda *_: None)  # re-run: nothing doubled
    assert again["events_added"] == 0 and again["runs_added"] == 0
    f.unlink()
    if backend == "sqlite":
        monkeypatch.setattr(store, "DB", tmp_path / "dst.db")
    assert store.active_version("s.org") == 1
    sh = store.shapes_for("s.org")
    assert len(sh) == 1 and open(sh[0]["path"], encoding="utf-8").read().endswith("return 2\n")
    assert store.indexed_task("s.org", "Price of A?")["key"] == k
    assert store.compiled_for("s.org", "Price of A?")["url"] == "https://s.org/book/a"
    assert lookup.search("s.org", "price of the book")[0][0]["action"] == "read_book"
    assert len(store.conn().execute("SELECT * FROM page_fts").fetchall()) == 2
    assert [r["task_id"] for r in store.runs("bench")] == ["x"]


def test_migrate_dry_run_writes_nothing(tmp_path, monkeypatch):
    monkeypatch.setattr(store, "DB", tmp_path / "src.db")
    monkeypatch.setattr(store, "DB_URL", None)
    store.log_run("bench", {"task_id": "x"})
    rep = migrate.migrate(tmp_path / "src.db", str(tmp_path / "never.db"), dry_run=True, log=lambda *_: None)
    assert rep["runs"] == 1 and not (tmp_path / "never.db").exists()


def test_file_named_in_code_beats_the_url(tmp_path, monkeypatch):
    """A bench re-pointing store.DB at a copy must never write the shared database."""
    monkeypatch.setattr(store, "DB_URL", "postgresql://nobody@127.0.0.1:1/none")
    monkeypatch.setattr(store, "DB", tmp_path / "copy.db")
    assert not store.use_pg() and isinstance(store.conn(), sqlite3.Connection)
    monkeypatch.setattr(store, "DB", store._CODE_DB)
    assert store.use_pg()


def test_sqlite_is_wal_with_busy_timeout(tmp_path, monkeypatch):
    monkeypatch.setattr(store, "DB", tmp_path / "t.db")
    monkeypatch.setattr(store, "DB_URL", None)
    c = store.conn()
    assert c.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
    assert c.execute("PRAGMA busy_timeout").fetchone()[0] == 10000


def test_write_retries_on_lock(monkeypatch):
    monkeypatch.setattr(store.time, "sleep", lambda s: None)
    calls = []

    @store._retry
    def w():
        calls.append(1)
        if len(calls) < 3:
            raise sqlite3.OperationalError("database is locked")
        return "ok"
    assert w() == "ok" and len(calls) == 3

    @store._retry
    def bad():
        raise sqlite3.OperationalError("no such table: x")
    with pytest.raises(sqlite3.OperationalError):
        bad()


def test_pg_placeholder_translation():
    assert store.PG.sql("SELECT * FROM t WHERE a=? AND b LIKE 'x%'") == "SELECT * FROM t WHERE a=%s AND b LIKE 'x%%'"


def test_local_script_returns_an_immutable_content_addressed_file(tmp_path, monkeypatch):
    monkeypatch.setattr(store, "SCRIPT_CACHE", tmp_path)
    code = "print(2)\n"
    original = tmp_path / "generated.py"
    original.write_text(code, encoding="utf-8")
    p = store.local_script(str(original), code)
    sha = hashlib.sha256(code.encode("utf-8")).hexdigest()
    assert p == str(tmp_path / sha) and open(p, encoding="utf-8").read() == code
    assert p != str(original)  # even a matching generated/ path is mutable and is never executed
    assert store.local_script(r"C:\nope.py", code) == p  # same bytes: same immutable object
    original.write_text("# changed after the lookup\n", encoding="utf-8")
    assert open(p, encoding="utf-8").read() == code
    assert store.local_script(None, "x") is None
    assert store.local_script("/gone.py", None) is None and store.local_script("/gone.py", "") is None


def test_compiled_binding_migration(backend):
    """A pre-fix compiled table gains the nullable binding columns on both backends, idempotently."""
    old = ("CREATE TABLE compiled(site TEXT, task_key TEXT, entry_json TEXT, map_version INTEGER, made_at TEXT, "
           "uses INTEGER DEFAULT 0, canary_ok INTEGER DEFAULT 0, canary_fail INTEGER DEFAULT 0, "
           "disabled INTEGER DEFAULT 0, PRIMARY KEY(site, task_key))")
    if backend == "sqlite":
        c = sqlite3.connect(store.DB)
        c.execute(old)
        c.commit()
        c.close()
    else:
        import psycopg
        with psycopg.connect(store.DB_URL, autocommit=True) as c:
            c.execute(old)
    assert {"code_sha", "shape_key", "params_json", "binding_sha"} <= _table_cols("compiled")
    if backend == "pg":  # simulate a process restart: a fresh pooled connection must run the migration again
        for pooled in store._local.__dict__.get("pg", {}).values():
            pooled.close()
        store._local.__dict__.get("pg", {}).clear()
        store._pg_ready.discard(store.DB_URL)
    assert {"code_sha", "shape_key", "params_json", "binding_sha"} <= _table_cols("compiled")


def test_compiled_never_serves_a_replaced_or_rebound_script(backend, tmp_path):
    _activate()
    task = "Compiled price?"
    script = tmp_path / "script.py"
    script.write_text("# script v1\n", encoding="utf-8")
    key = store.save_shape("s.org", "compiled price", "book", {}, str(script), {}, task)
    store.index_task("s.org", task, key, {}, {})
    assert store.save_compiled("s.org", task, {"url": "https://s.org/x"}) is True
    assert store.compiled_for("s.org", task)["url"] == "https://s.org/x"
    sha1 = hashlib.sha256(script.read_bytes()).hexdigest()
    row = store.conn().execute("SELECT code_sha FROM compiled WHERE site=? AND task_key=?",
                               ("s.org", store._task_key(task))).fetchone()
    assert row == (sha1,)

    c = store.conn()
    c.execute("UPDATE compiled SET code_sha='not-the-script' WHERE site=? AND task_key=?", ("s.org", store._task_key(task)))
    c.commit()
    c.close()
    assert store.compiled_for("s.org", task) is None  # a wrong hash never serves, even before invalidation

    script.write_text("# script v2\n", encoding="utf-8")
    assert store.save_shape("s.org", "compiled price", "book", {}, str(script), {}, task) == key
    assert store.compiled_for("s.org", task) is None
    assert store.conn().execute("SELECT COUNT(*) FROM compiled").fetchone()[0] == 0

    store.index_task("s.org", task, key, {}, {})
    assert store.save_compiled("s.org", task, {"url": "https://s.org/v2"}) is True
    other = tmp_path / "other.py"
    other.write_text("# other\n", encoding="utf-8")
    other_key = store.save_shape("s.org", "other compiled price", "book", {}, str(other), {}, task)
    assert store.index_task("s.org", task, other_key, {}, {}) is True
    assert store.compiled_for("s.org", task) is None  # rebinding the task invalidates the old compiled row
    assert store.conn().execute("SELECT COUNT(*) FROM compiled").fetchone()[0] == 0


def test_index_task_refuses_a_shape_replaced_since_verification(backend, tmp_path):
    _activate()
    task = "Concurrent price?"
    script = tmp_path / "script.py"
    script.write_text("# verified v1\n", encoding="utf-8")
    key = store.save_shape("s.org", "concurrent price", "book", {}, str(script), {}, task)
    sha1 = hashlib.sha256(script.read_bytes()).hexdigest()
    script.write_text("# replacement v2\n", encoding="utf-8")
    assert store.save_shape("s.org", "concurrent price", "book", {}, str(script), {}, task) == key

    assert store.index_task("s.org", task, key, {}, {}, expected_code_sha=sha1, expected_map_version=3) is False
    assert store.indexed_task("s.org", task) is None
    sha2 = hashlib.sha256(script.read_bytes()).hexdigest()
    assert store.index_task("s.org", task, key, {}, {}, expected_code_sha=sha2, expected_map_version=3) is True
    assert store.indexed_task("s.org", task) is not None


def test_live_shape_never_binds_a_map_versioned_task_row(backend, tmp_path):
    _activate()
    task = "live exact"
    script = tmp_path / "live.py"
    code = "# live exact\n"
    script.write_text(code, encoding="utf-8")
    key = store.save_shape("s.org", "live exact", "book", {}, str(script), {}, task, live_verified=True)
    c = store.conn()
    store.upsert(c, "task_index", {
        "site": "s.org", "task_key": task, "shape_key": key, "params_json": "{}", "map_version": 3,
        "answer_sig_json": "{}", "verified_at": "t", "code_sha": hashlib.sha256(script.read_bytes()).hexdigest()})
    c.commit()
    c.close()
    assert store.indexed_task("s.org", task) is None


def test_unhashed_legacy_task_index_row_fails_closed_then_reindexes(backend, tmp_path):
    _activate()
    task = "legacy exact"
    script = tmp_path / "legacy.py"
    script.write_text("# legacy exact\n", encoding="utf-8")
    key = store.save_shape("s.org", "legacy exact", "book", {}, str(script), {}, task)
    store.index_task("s.org", task, key, {}, {})
    c = store.conn()
    c.execute("UPDATE task_index SET code_sha=NULL WHERE site=? AND task_key=?", ("s.org", task))
    c.commit()
    c.close()
    assert store.indexed_task("s.org", task) is None
    assert store.index_task("s.org", task, key, {}, {}) is True
    assert store.indexed_task("s.org", task) is not None


def test_indexed_task_never_executes_a_tampered_local_file(backend, tmp_path):
    _activate()
    task = "tamper exact"
    script = tmp_path / "tamper.py"
    code = "# verified bytes\nprint('safe')\n"
    script.write_text(code, encoding="utf-8")
    raw = script.read_bytes()
    key = store.save_shape("s.org", "tamper exact", "book", {}, str(script), {}, task)
    store.index_task("s.org", task, key, {}, {})
    script.write_text("# attacker controlled\n", encoding="utf-8")

    ix = store.indexed_task("s.org", task)
    assert ix["path"] != str(script)
    assert open(ix["path"], "rb").read() == raw
    assert open(script, encoding="utf-8").read() == "# attacker controlled\n"

    open(ix["path"], "w", encoding="utf-8").write("# cache tampered\n")
    again = store.indexed_task("s.org", task)
    assert open(again["path"], "rb").read() == raw


def test_delayed_compile_after_rebind_is_refused_and_stale_binding_never_serves(backend, tmp_path):
    _activate()
    task = "Price of item?"
    script = tmp_path / "shape.py"
    script.write_text("# same script for both items\n", encoding="utf-8")
    key = store.save_shape("s.org", "price of {title}", "book", {"title": "A"}, str(script), {}, task)
    store.index_task("s.org", task, key, {"title": "A"}, {})
    sha = hashlib.sha256(script.read_bytes()).hexdigest()
    binding_a = {"shape_key": key, "params": {"title": "A"}, "code_sha": sha, "map_version": 3, "sig_json": "{}"}

    # The compile started while the task named item A, but item B was verified and indexed before it finished.
    assert store.index_task("s.org", task, key, {"title": "B"}, {}) is True
    assert store.save_compiled("s.org", task, {"url": "https://s.org/a"}, expected_binding=binding_a) is False
    assert store.compiled_for("s.org", task) is None
    assert store.conn().execute("SELECT COUNT(*) FROM compiled").fetchone()[0] == 0

    binding_b = {**binding_a, "params": {"title": "B"}}
    assert store.save_compiled("s.org", task, {"url": "https://s.org/b"}, expected_binding=binding_b) is True
    row = store.conn().execute("SELECT shape_key, params_json, code_sha, map_version, binding_sha FROM compiled "
                               "WHERE site=? AND task_key=?", ("s.org", store._task_key(task))).fetchone()
    assert row == (key, store.canonical_params_json({"title": "B"}), sha, 3,
                   store.binding_sha(key, {"title": "B"}, sha, 3, "{}"))
    assert store.compiled_for("s.org", task)["url"] == "https://s.org/b"

    # Even if a compiled row survives a direct/concurrent rebind, read-time binding validation fails closed.
    c = store.conn()
    c.execute("UPDATE task_index SET params_json=? WHERE site=? AND task_key=?",
              (store.canonical_params_json({"title": "A"}), "s.org", store._task_key(task)))
    c.commit()
    c.close()
    assert store.compiled_for("s.org", task) is None


def test_answer_signature_is_part_of_compiled_binding_and_invalidates_delayed_compiles(backend, tmp_path):
    _activate()
    task = "What colour is the swatch?"
    script = tmp_path / "colour.py"
    script.write_text("# same colour script\n", encoding="utf-8")
    old_sig = {"kind": "text", "fix": {"trim": ["Color ", ""], "verify_always": False}}
    new_sig = {"kind": "text", "fix": {"wrap": None, "verify_always": False}}
    key = store.save_shape("s.org", "colour of {name}", "swatch", {"name": "blue"}, str(script), old_sig, task)
    store.index_task("s.org", task, key, {"name": "blue"}, old_sig)
    sha = hashlib.sha256(script.read_bytes()).hexdigest()
    binding_old = {"shape_key": key, "params": {"name": "blue"}, "code_sha": sha, "map_version": 3,
                   "sig_json": store.canonical_sig_json(old_sig)}

    assert store.binding_sha(key, {"name": "blue"}, sha, 3, old_sig) != \
        store.binding_sha(key, {"name": "blue"}, sha, 3, new_sig)
    assert store.binding_sha(key, {"name": "blue"}, sha, 3, old_sig) == \
        store.binding_sha(key, {"name": "blue"}, sha, 3, store.canonical_sig_json(old_sig))

    # The verifier corrected a raw "Color Blue" answer to "Blue" while this compile was still in flight.
    assert store.index_task("s.org", task, key, {"name": "blue"}, new_sig) is True
    assert store.save_compiled("s.org", task, {"url": "https://s.org/blue"}, expected_binding=binding_old) is False
    assert store.compiled_for("s.org", task) is None

    binding_new = {**binding_old, "sig_json": store.canonical_sig_json(new_sig)}
    assert store.save_compiled("s.org", task, {"url": "https://s.org/blue"}, expected_binding=binding_new) is True
    row = store.conn().execute("SELECT binding_sha FROM compiled WHERE site=? AND task_key=?",
                               ("s.org", store._task_key(task))).fetchone()
    assert row == (store.binding_sha(key, {"name": "blue"}, sha, 3, new_sig),)


def test_compiled_lookup_and_accounting_can_be_pinned_to_one_binding(backend, tmp_path):
    _activate()
    task = "Pinned binding?"
    script = tmp_path / "shape.py"
    script.write_text("# pinned script\n", encoding="utf-8")
    sig = {"kind": "text"}
    key = store.save_shape("s.org", "pinned binding", "book", {}, str(script), sig, task)
    store.index_task("s.org", task, key, {}, sig)
    assert store.save_compiled("s.org", task, {"url": "https://s.org/x"}) is True
    sha = hashlib.sha256(script.read_bytes()).hexdigest()
    bound = store.binding_sha(key, {}, sha, 3, sig)
    other = "0" * 64

    assert store.compiled_for("s.org", task, expected_binding_sha=bound)["url"] == "https://s.org/x"
    assert store.compiled_for("s.org", task, expected_binding_sha=other) is None
    assert store.compiled_used("s.org", task, expected_binding_sha=other) is False
    row = store.conn().execute("SELECT uses, canary_fail, disabled FROM compiled").fetchone()
    assert row == (0, 0, 0)
    assert store.compiled_used("s.org", task, False, expected_binding_sha=other) is False
    assert store.conn().execute("SELECT canary_fail, disabled FROM compiled").fetchone() == (0, 0)
    assert store.compiled_used("s.org", task, False, expected_binding_sha=bound) is True
    assert store.conn().execute("SELECT canary_fail, disabled FROM compiled").fetchone() == (1, 1)


@pytest.mark.parametrize("missing", [None, ""], ids=["missing", "empty"])
def test_shape_with_missing_or_empty_stored_source_is_ineligible(backend, tmp_path, missing):
    _activate()
    task = "missing source exact"
    script = tmp_path / "shape.py"
    script.write_text("# verified source\n", encoding="utf-8")
    key = store.save_shape("s.org", "missing source", "book", {}, str(script), {}, task)
    store.index_task("s.org", task, key, {}, {})
    empty_sha = hashlib.sha256(b"").hexdigest()
    c = store.conn()
    c.execute("UPDATE shapes SET code=? WHERE site=? AND shape_key=?", (missing, "s.org", key))
    c.execute("UPDATE task_index SET code_sha=? WHERE site=? AND task_key=?",
              (empty_sha, "s.org", store._task_key(task)))
    c.commit()
    c.close()

    assert store.local_script(str(script), missing) is None
    assert store.shapes_for("s.org") == []
    assert store.indexed_task("s.org", task) is None


def test_live_shape_expected_map_version_is_checked_against_the_active_map(backend, tmp_path):
    site = "s.org"
    v1 = store.save(site, MAP, None, [], 0)
    store.activate(site, v1)
    live = tmp_path / "live.py"
    live.write_text("# live v1\n", encoding="utf-8")
    task = "live guarded shape"
    key = store.save_shape(site, "live guarded shape", "book", {}, str(live), {}, task,
                           live_verified=True, expected_map_version=v1)
    assert key is not None
    row = store.conn().execute("SELECT map_version, code FROM shapes WHERE site=? AND shape_key=?",
                               (site, key)).fetchone()
    assert row == (None, live.read_bytes().decode("utf-8"))

    v2 = store.save(site, {**MAP, "revision": 2}, v1, [], 0)
    store.activate(site, v2)
    replacement = tmp_path / "replacement.py"
    replacement.write_text("# live v2\n", encoding="utf-8")
    assert store.save_shape(site, "live guarded shape", "book", {}, str(replacement), {}, task,
                            live_verified=True, expected_map_version=v1) is None
    assert store.conn().execute("SELECT code FROM shapes WHERE site=? AND shape_key=?",
                                (site, key)).fetchone() == (live.read_bytes().decode("utf-8"),)
    assert store.save_shape(site, "live guarded shape", "book", {}, str(replacement), {}, task,
                            live_verified=True, expected_map_version=v2) == key
    assert store.conn().execute("SELECT map_version, code FROM shapes WHERE site=? AND shape_key=?",
                                (site, key)).fetchone() == (None, replacement.read_bytes().decode("utf-8"))


def test_save_shape_first_insert_guard_never_uses_an_overwriting_upsert(backend, tmp_path, monkeypatch):
    _activate()
    first = tmp_path / "first.py"
    first.write_text("# first insert\n", encoding="utf-8")
    second = tmp_path / "second.py"
    second.write_text("# concurrent replacement\n", encoding="utf-8")

    def no_shape_upsert(c, table, row):
        raise AssertionError("first-insert guard must not overwrite through upsert")

    monkeypatch.setattr(store, "upsert", no_shape_upsert)
    key = store.save_shape("s.org", "first insert shape", "book", {}, str(first), {}, "First insert?",
                           expected_code_sha="")
    assert key is not None
    assert store.save_shape("s.org", "first insert shape", "book", {}, str(second), {}, "First insert?",
                            expected_code_sha="") is None
    assert store.conn().execute("SELECT code FROM shapes WHERE site=? AND shape_key=?",
                                ("s.org", key)).fetchone() == (first.read_bytes().decode("utf-8"),)


def test_shape_write_guards_reject_stale_map_version_and_source_hash(backend, tmp_path):
    site = "s.org"
    v1 = store.save(site, MAP, None, [], 0)
    store.activate(site, v1)
    one = tmp_path / "one.py"
    one.write_text("# shape v1\n", encoding="utf-8")
    task = "Guarded shape?"
    key = store.save_shape(site, "guarded shape", "book", {}, str(one), {}, task)
    sha1 = hashlib.sha256(one.read_bytes()).hexdigest()

    v2 = store.save(site, {**MAP, "revision": 2}, v1, [], 0)
    store.activate(site, v2)
    two = tmp_path / "two.py"
    two.write_text("# shape v2\n", encoding="utf-8")
    assert store.save_shape(site, "guarded shape", "book", {}, str(two), {}, task,
                            expected_map_version=v1) is None
    assert store.conn().execute("SELECT code FROM shapes WHERE site=? AND shape_key=?",
                                (site, key)).fetchone()[0] == one.read_bytes().decode("utf-8")
    assert store.save_shape(site, "guarded shape", "book", {}, str(two), {}, task,
                            expected_map_version=v2) == key
    sha2 = hashlib.sha256(two.read_bytes()).hexdigest()

    three = tmp_path / "three.py"
    three.write_text("# patched shape\n", encoding="utf-8")
    assert store.update_shape_script(site, key, str(three), expected_code_sha=sha1,
                                     expected_map_version=v2) is False
    assert store.conn().execute("SELECT code FROM shapes WHERE site=? AND shape_key=?",
                                (site, key)).fetchone()[0] == two.read_bytes().decode("utf-8")
    assert store.update_shape_script(site, key, str(three), expected_code_sha=sha2,
                                     expected_map_version=v2) is True
    assert store.conn().execute("SELECT code FROM shapes WHERE site=? AND shape_key=?",
                                (site, key)).fetchone()[0] == three.read_bytes().decode("utf-8")


def test_shapes_for_reads_a_consistent_snapshot_in_one_query(backend, tmp_path, monkeypatch):
    _activate()
    script = tmp_path / "shape.py"
    script.write_text("# consistent shape\n", encoding="utf-8")
    key = store.save_shape("s.org", "consistent shape", "book", {}, str(script), {}, "Consistent?")
    raw = store.conn()
    queries = []

    class Spy:
        def execute(self, q, params=()):
            queries.append(q)
            return raw.execute(q, params)

        def __getattr__(self, name):
            return getattr(raw, name)

    spy = Spy()
    monkeypatch.setattr(store, "conn", lambda: spy)
    shapes = store.shapes_for("s.org")
    assert [s["key"] for s in shapes] == [key]
    assert shapes[0]["shape_code_sha"] == hashlib.sha256(script.read_bytes()).hexdigest()
    assert sum("FROM shapes" in q for q in queries) == 1
    assert not any(q.startswith("SELECT code, map_version FROM shapes") for q in queries)
