"""Regression tests for contract-aware exact reuse, SQLite migration/cache safety, and drift host reuse."""
import gc
import hashlib
import json
import os
import sqlite3

import pytest

from atlas import drift, store

SITE = "contracts.test"
TASK = "What does the book 'Alpha' cost?"
SHAPE = "price of the book {title}"
MAP = {"site": SITE, "base_url": f"https://{SITE}/", "site_actions": [], "templates": [],
       "connectors": [], "pages": [], "links": []}


@pytest.fixture
def isolated_store(tmp_path, monkeypatch):
    monkeypatch.setattr(store, "DB", tmp_path / "store.db")
    monkeypatch.setattr(store, "DB_URL", None)
    monkeypatch.setattr(store, "SCRIPT_CACHE", tmp_path / "script-cache")
    monkeypatch.setattr(store, "EXPORT", tmp_path / "maps")
    monkeypatch.setattr(store, "EXPORT_PRIVATE", tmp_path / "maps-private")
    return tmp_path


def _activate(site=SITE, version=3):
    c = store.conn()
    c.execute("INSERT INTO active VALUES (?, ?, 'now', 'test')", (site, version))
    c.commit()
    c.close()


def _script(tmp_path, code="def run(page, params):\n    return params['title']\n"):
    path = tmp_path / "shape.py"
    path.write_text(code, encoding="utf-8")
    return path


def _seed_shape(tmp_path, site=SITE, live=False):
    script = _script(tmp_path)
    key = store.save_shape(site, SHAPE, "book", {"title": "Alpha"}, str(script), {}, TASK,
                           live_verified=live)
    assert key
    return key, script


def _pk_cols(table):
    rows = store.conn().execute(f"PRAGMA table_info({table})").fetchall()
    return [r[1] for r in sorted((r for r in rows if r[5]), key=lambda r: r[5])]


def test_task_index_and_compiled_coexist_per_contract(isolated_store):
    _activate()
    key, _ = _seed_shape(isolated_store)

    assert store.index_task(SITE, TASK, key, {"title": "Alpha"}, {"kind": "str"}) is True
    assert store.index_task(SITE, TASK, key, {"title": "Beta"}, {"kind": "obj"}, contract_key="typed:v1") is True

    rows = store.conn().execute(
        "SELECT contract_key, params_json FROM task_index WHERE site=? AND task_key=? ORDER BY contract_key",
        (SITE, TASK)).fetchall()
    assert rows == [("", '{"title":"Alpha"}'), ("typed:v1", '{"title":"Beta"}')]
    assert store.indexed_task(SITE, TASK)["params"] == {"title": "Alpha"}
    assert store.indexed_task(SITE, TASK, contract_key="typed:v1")["params"] == {"title": "Beta"}
    assert {r["contract_key"] for r in store.all_indexed()} == {"", "typed:v1"}

    assert store.save_compiled(SITE, TASK, {"url": "https://example.test/default"}) is True
    store.compiled_used(SITE, TASK)
    assert store.save_compiled(SITE, TASK, {"url": "https://example.test/typed"}, contract_key="typed:v1") is True
    assert store.conn().execute("SELECT COUNT(*) FROM compiled WHERE site=? AND task_key=?",
                                (SITE, TASK)).fetchone()[0] == 2
    assert store.compiled_for(SITE, TASK)["url"] == "https://example.test/default"
    assert store.compiled_for(SITE, TASK, contract_key="typed:v1")["url"] == "https://example.test/typed"
    assert store.compiled_for(SITE, TASK)["uses"] == 1
    assert store.compiled_for(SITE, TASK, contract_key="typed:v1")["uses"] == 0

    # Rebinding the default contract invalidates only that contract's compiled row.
    assert store.index_task(SITE, TASK, key, {"title": "Gamma"}, {"kind": "str"}) is True
    assert store.compiled_for(SITE, TASK) is None
    assert store.compiled_for(SITE, TASK, contract_key="typed:v1")["url"] == "https://example.test/typed"
    assert store.conn().execute("SELECT COUNT(*) FROM task_index WHERE site=? AND task_key=?",
                                (SITE, TASK)).fetchone()[0] == 2


def test_existing_sqlite_db_migrates_contract_primary_keys_and_preserves_default_rows(isolated_store):
    db = isolated_store / "store.db"
    shape_key = store.shape_key(SHAPE, "book", {"title": "Alpha"})
    code = "def run(page, params):\n    return params['title']\n"
    script = isolated_store / "shape.py"
    script.write_text(code, encoding="utf-8")
    sha = hashlib.sha256(script.read_bytes()).hexdigest()
    params_json = store.canonical_params_json({"title": "Alpha"})
    binding = store.binding_sha(shape_key, {"title": "Alpha"}, sha, 3, "{}")

    raw = sqlite3.connect(db)
    raw.execute(
        "CREATE TABLE task_index(site TEXT, task_key TEXT, shape_key TEXT, params_json TEXT, map_version INTEGER, "
        "answer_sig_json TEXT, verified_at TEXT, code_sha TEXT, task_text TEXT, PRIMARY KEY(site, task_key))")
    raw.execute(
        "CREATE TABLE compiled(site TEXT, task_key TEXT, entry_json TEXT, map_version INTEGER, made_at TEXT, "
        "uses INTEGER DEFAULT 0, canary_ok INTEGER DEFAULT 0, canary_fail INTEGER DEFAULT 0, "
        "disabled INTEGER DEFAULT 0, code_sha TEXT, shape_key TEXT, params_json TEXT, binding_sha TEXT, "
        "PRIMARY KEY(site, task_key))")
    raw.execute(
        "INSERT INTO task_index(site, task_key, shape_key, params_json, map_version, answer_sig_json, verified_at, "
        "code_sha, task_text) VALUES (?, ?, ?, ?, 3, '{}', 'then', ?, ?)",
        (SITE, TASK, shape_key, params_json, sha, TASK))
    raw.execute(
        "INSERT INTO compiled(site, task_key, entry_json, map_version, made_at, code_sha, shape_key, params_json, "
        "binding_sha) VALUES (?, ?, ?, 3, 'then', ?, ?, ?, ?)",
        (SITE, TASK, '{"url":"https://example.test/legacy"}', sha, shape_key, params_json, binding))
    raw.commit()
    raw.close()

    first = store.conn()  # triggers the migration
    first.close()
    assert _pk_cols("task_index") == ["site", "task_key", "contract_key", "start_url_key"]
    assert _pk_cols("compiled") == ["site", "task_key", "contract_key", "start_url_key"]
    row = store.conn().execute("SELECT contract_key FROM task_index WHERE site=? AND task_key=?",
                               (SITE, TASK)).fetchone()
    assert row == ("",)

    # A pre-contract row is a default-contract row and remains usable after the shape exists.
    _activate()
    assert store.save_shape(SITE, SHAPE, "book", {"title": "Alpha"}, str(script), {}, TASK) == shape_key
    assert store.indexed_task(SITE, TASK)["params"] == {"title": "Alpha"}
    assert store.compiled_for(SITE, TASK)["url"] == "https://example.test/legacy"

    # The widened key is real: a second contract no longer replaces the migrated default row.
    assert store.index_task(SITE, TASK, shape_key, {"title": "Beta"}, {"kind": "obj"},
                            contract_key="typed:v1") is True
    assert store.conn().execute("SELECT COUNT(*) FROM task_index WHERE site=? AND task_key=?",
                                (SITE, TASK)).fetchone()[0] == 2

    # Running the migration path again is a no-op, not a second rebuild or an error.
    again = store.conn()
    again.close()
    assert _pk_cols("task_index") == ["site", "task_key", "contract_key", "start_url_key"]


def test_matching_sqlite_contract_pk_is_still_hardened_and_nulls_normalized(isolated_store):
    db = isolated_store / "store.db"
    raw = sqlite3.connect(db)
    raw.execute(
        "CREATE TABLE task_index(site TEXT, task_key TEXT, shape_key TEXT, params_json TEXT, map_version INTEGER, "
        "answer_sig_json TEXT, verified_at TEXT, code_sha TEXT, task_text TEXT, contract_key TEXT, "
        "PRIMARY KEY(site, task_key, contract_key))")
    raw.execute("INSERT INTO task_index(site, task_key, contract_key) VALUES ('s.test', 'task', NULL)")
    raw.commit()
    raw.close()

    first = store.conn()
    first.close()
    info = [r for r in store.conn().execute("PRAGMA table_info(task_index)") if r[1] == "contract_key"][0]
    assert (info[3], info[4]) == (1, "''")
    assert store.conn().execute("SELECT contract_key FROM task_index WHERE site='s.test'").fetchone() == ("",)

    c = store.conn()
    c.execute("INSERT INTO task_index(site, task_key) VALUES ('s.test', 'omitted')")
    assert c.execute("SELECT contract_key FROM task_index WHERE task_key='omitted'").fetchone() == ("",)
    c.rollback()
    c.close()


def test_sqlite_migration_deduplicates_identical_rows_and_quarantines_conflicts(isolated_store):
    db = isolated_store / "store.db"
    same_task = "legacy identical duplicate"
    conflict_task = "legacy conflicting duplicate"
    cols = ("site", "task_key", "shape_key", "params_json", "map_version", "answer_sig_json", "verified_at",
            "code_sha", "task_text", "contract_key")
    raw = sqlite3.connect(db)
    raw.execute(
        "CREATE TABLE task_index(site TEXT, task_key TEXT, shape_key TEXT, params_json TEXT, map_version INTEGER, "
        "answer_sig_json TEXT, verified_at TEXT, code_sha TEXT, task_text TEXT, contract_key TEXT, "
        "PRIMARY KEY(site, task_key, contract_key))")
    identical = (SITE, same_task, "shape", '{"title":"Alpha"}', 3, "{}", "then", "sha", same_task, None)
    raw.execute(f"INSERT INTO task_index({','.join(cols)}) VALUES ({','.join('?' * len(cols))})", identical)
    raw.execute(f"INSERT INTO task_index({','.join(cols)}) VALUES ({','.join('?' * len(cols))})", identical)
    for title in ("Alpha", "Beta"):
        row = (SITE, conflict_task, "shape", json.dumps({"title": title}, separators=(",", ":")), 3, "{}",
               "then", "sha", conflict_task, None)
        raw.execute(f"INSERT INTO task_index({','.join(cols)}) VALUES ({','.join('?' * len(cols))})", row)
    raw.commit()
    raw.close()

    first = store.conn()  # must not raise sqlite3.IntegrityError while rebuilding the key
    first.close()

    c = store.conn()
    try:
        rows = c.execute("SELECT task_key, contract_key, params_json FROM task_index ORDER BY task_key").fetchall()
        assert rows == [(same_task, "", '{"title":"Alpha"}')]
        quarantined = c.execute(
            "SELECT table_name, reason, row_json FROM migration_quarantine ORDER BY row_json").fetchall()
        assert len(quarantined) == 2
        assert {r[0] for r in quarantined} == {"task_index"}
        assert all("conflicting duplicate" in r[1] for r in quarantined)
        payloads = [json.loads(r[2]) for r in quarantined]
        assert {p["task_key"] for p in payloads} == {conflict_task}
        assert {p["contract_key"] for p in payloads} == {None}
        assert {p["params_json"] for p in payloads} == {'{"title":"Alpha"}', '{"title":"Beta"}'}
    finally:
        c.close()

    again = store.conn()  # every future open is clean too
    try:
        assert again.execute("SELECT COUNT(*) FROM task_index").fetchone()[0] == 1
    finally:
        again.close()


def test_sqlite_migration_deduplicates_null_and_empty_contract_key_rows(isolated_store):
    db = isolated_store / "store.db"
    same_task = "legacy null and empty contract duplicate"
    cols = ("site", "task_key", "shape_key", "params_json", "map_version", "answer_sig_json", "verified_at",
            "code_sha", "task_text", "contract_key")
    raw = sqlite3.connect(db)
    raw.execute(
        "CREATE TABLE task_index(site TEXT, task_key TEXT, shape_key TEXT, params_json TEXT, map_version INTEGER, "
        "answer_sig_json TEXT, verified_at TEXT, code_sha TEXT, task_text TEXT, contract_key TEXT, "
        "PRIMARY KEY(site, task_key, contract_key))")
    base = (SITE, same_task, "shape", '{"title":"Alpha"}', 3, "{}", "then", "sha", same_task)
    for contract_key in (None, ""):
        raw.execute(f"INSERT INTO task_index({','.join(cols)}) VALUES ({','.join('?' * len(cols))})",
                    base + (contract_key,))
    raw.commit()
    raw.close()

    first = store.conn()  # triggers the rebuild
    first.close()

    c = store.conn()
    try:
        assert c.execute("SELECT task_key, contract_key, params_json FROM task_index").fetchall() == [
            (same_task, "", '{"title":"Alpha"}')]
        assert c.execute("SELECT COUNT(*) FROM migration_quarantine").fetchone()[0] == 0
    finally:
        c.close()


def test_windows_reserved_device_stems_and_export_dir_use_safe_site_names(isolated_store):
    from atlas import sites

    for key, expected in (
            ("aux.example", "%61ux.example"),
            ("con.foo", "%63on.foo"),
            ("nul.bar", "%6eul.bar"),
            ("com1.test", "%63om1.test"),
            ("aux", "%61ux")):
        assert sites.safe_site_filename(key) == expected
        assert sites.site_key_from_filename(expected) == key

    assert store.export_dir("aux.example").name == "%61ux.example"
    assert store.export_dir("127.0.0.1:8080").name == "127.0.0.1%3a8080"


def test_sqlite_column_migration_does_not_swallow_lock_errors():
    class Locked:
        def execute(self, q, params=()):
            if q.startswith("PRAGMA table_info"):
                return self
            raise sqlite3.OperationalError("database is locked")

        def fetchall(self):
            return []

        def __iter__(self):
            return iter([])

    with pytest.raises(sqlite3.OperationalError, match="database is locked"):
        store._add_sqlite_column(Locked(), "task_index", "contract_key TEXT NOT NULL DEFAULT ''")


def test_moved_host_intent_reuses_the_indexed_rows_nondefault_contract(isolated_store):
    old_site = "old-books.test"
    new_site = "new-books.test"
    key, _ = _seed_shape(isolated_store, site=old_site, live=True)
    contract_key = "obj:v1"
    assert store.index_task(old_site, TASK, key, {"title": "Alpha"}, {"kind": "obj"},
                            contract_key=contract_key) is True

    rows = [r for r in store.all_indexed() if r["site"] == old_site and r["task_key"] == TASK]
    assert len(rows) == 1 and rows[0]["contract_key"] == contract_key

    hit, params, mode, src = drift.intent_candidate({"task": TASK, "site": new_site}, new_site, [])
    assert hit is not None and mode == "host" and src == old_site
    assert hit["key"] == key and params == {"title": "Alpha"}


def test_drift_sweep_replays_the_indexed_rows_nondefault_contract(isolated_store):
    old_site = "sweep-books.test"
    key, _ = _seed_shape(isolated_store, site=old_site, live=True)
    assert store.index_task(old_site, TASK, key, {"title": "Alpha"}, {"kind": "obj"},
                            contract_key="obj:v1") is True

    rep = drift.sweep(lambda path, params, site: {"answer": "Alpha", "requests": []},
                      lambda res, entry, site: None)
    assert rep["counts"]["pass"] == 1 and rep["counts"]["broken"] == 0


def test_moved_host_intent_uses_url_keyed_index_rows(isolated_store):
    old_site = "old-url-books.test"
    new_site = "new-url-books.test"
    key, _ = _seed_shape(isolated_store, site=old_site, live=True)
    start = f"https://{old_site}/app#/item/alpha"
    sig = {"_start_url": start}
    assert store.index_task(old_site, TASK, key, {"title": "Alpha"}, sig, start_url=start) is True

    rows = [r for r in store.all_indexed() if r["site"] == old_site and r["task_key"] == TASK]
    assert len(rows) == 1 and rows[0]["start_url_key"] == store.start_url_key(start)

    hit, params, mode, src = drift.intent_candidate({"task": TASK, "site": new_site}, new_site, [])
    assert hit is not None and mode == "host" and src == old_site
    assert hit["key"] == key and params == {"title": "Alpha"}


def test_drift_sweep_uses_url_keyed_index_rows(isolated_store):
    site = "sweep-url-books.test"
    key, _ = _seed_shape(isolated_store, site=site, live=True)
    start = f"https://{site}/app#/item/alpha"
    assert store.index_task(site, TASK, key, {"title": "Alpha"}, {"_start_url": start}, start_url=start) is True

    rep = drift.sweep(lambda path, params, site: {"answer": "Alpha", "requests": []},
                      lambda res, entry, site: None)
    assert rep["counts"]["pass"] == 1 and rep["counts"]["broken"] == 0


def test_sqlite_schema_runs_once_per_path_and_replacement_reinitializes(isolated_store, monkeypatch):
    calls = []
    real_migrate = store._migrate_sqlite

    def counted(conn):
        calls.append(str(store.DB))
        return real_migrate(conn)

    monkeypatch.setattr(store, "_migrate_sqlite", counted)
    first = store.conn()
    first.close()
    second = store.conn()
    second.close()
    assert calls == [str(store.DB)]

    store.log_event(SITE, None, "cache_check", "{}")  # an ordinary write must not invalidate the file identity
    third = store.conn()
    third.close()
    assert calls == [str(store.DB)]

    replacement = isolated_store / "replacement.db"
    raw = sqlite3.connect(replacement)
    raw.execute("CREATE TABLE replacement_marker(x)")
    raw.commit()
    raw.close()
    gc.collect()
    os.replace(replacement, store.DB)
    fourth = store.conn()
    fourth.close()
    assert calls == [str(store.DB), str(store.DB)]
    assert store.conn().execute("SELECT COUNT(*) FROM versions").fetchone()[0] == 0

    other = isolated_store / "other.db"
    monkeypatch.setattr(store, "DB", other)
    fifth = store.conn()
    fifth.close()
    assert calls == [str(isolated_store / "store.db"), str(isolated_store / "store.db"), str(other)]


def test_sqlite_delete_and_recreate_invalidates_schema_cache(isolated_store):
    c = store.conn()
    c.close()
    gc.collect()
    store.DB.unlink()
    for suffix in ("-wal", "-shm"):
        sidecar = isolated_store / (store.DB.name + suffix)
        if sidecar.exists():
            sidecar.unlink()

    recreated = store.conn()
    try:
        assert recreated.execute("SELECT COUNT(*) FROM versions").fetchone()[0] == 0
    finally:
        recreated.close()


def test_activate_and_rollback_do_not_reenter_the_connection_for_the_active_row(isolated_store, monkeypatch):
    v1 = store.save(SITE, MAP, None, [], 0)
    v2 = store.save(SITE, {**MAP, "templates": []}, v1, [], 0)

    def forbidden_active_version(site):
        raise AssertionError(f"active_version({site}) opened a second connection inside the write")

    monkeypatch.setattr(store, "active_version", forbidden_active_version)
    store.activate(SITE, v1)
    assert store.versions(SITE)[0]["status"] == "active"
    store.activate(SITE, v2)
    assert [v["status"] for v in store.versions(SITE)] == ["retired", "active"]
    store.rollback(SITE, v1)
    assert [v["status"] for v in store.versions(SITE)] == ["active", "rolled_back"]
