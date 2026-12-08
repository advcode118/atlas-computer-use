"""SQLite-to-store copy migration regressions."""
import sqlite3

from atlas import migrate, store


def test_migrate_prewave_store_coalesces_missing_start_url_key(tmp_path):
    """A v3 SQLite store predating start_url_key copies as the default URL-less binding, not SQL NULL."""
    src = tmp_path / "prewave.db"
    raw = sqlite3.connect(src)
    raw.execute(
        "CREATE TABLE task_index(site TEXT, task_key TEXT, shape_key TEXT, params_json TEXT, map_version INTEGER, "
        "answer_sig_json TEXT, verified_at TEXT, code_sha TEXT, task_text TEXT, contract_key TEXT NOT NULL DEFAULT '', "
        "PRIMARY KEY(site, task_key, contract_key))")
    raw.execute(
        "CREATE TABLE compiled(site TEXT, task_key TEXT, entry_json TEXT, map_version INTEGER, made_at TEXT, "
        "uses INTEGER DEFAULT 0, canary_ok INTEGER DEFAULT 0, canary_fail INTEGER DEFAULT 0, "
        "disabled INTEGER DEFAULT 0, code_sha TEXT, shape_key TEXT, params_json TEXT, binding_sha TEXT, "
        "contract_key TEXT NOT NULL DEFAULT '', PRIMARY KEY(site, task_key, contract_key))")
    raw.execute("INSERT INTO task_index(site, task_key, task_text) VALUES ('s.test', 'task', 'task')")
    raw.execute("INSERT INTO compiled(site, task_key, entry_json) VALUES ('s.test', 'task', '{}')")
    raw.execute("PRAGMA user_version=3")
    raw.commit()
    raw.close()

    target = tmp_path / "target.db"
    report = migrate.migrate(src, str(target), log=lambda *_: None)

    assert report["task_index"] == 1 and report["compiled"] == 1
    copied = sqlite3.connect(target)
    try:
        assert copied.execute("SELECT start_url_key FROM task_index").fetchone() == ("",)
        assert copied.execute("SELECT start_url_key FROM compiled").fetchone() == ("",)
    finally:
        copied.close()


def test_upsert_never_writes_null_start_url_key(tmp_path, monkeypatch):
    monkeypatch.setattr(store, "DB", tmp_path / "direct.db")
    monkeypatch.setattr(store, "DB_URL", None)
    with store.tx() as c:
        store.upsert(c, "task_index", {"site": "s.test", "task_key": "task", "task_text": "task",
                                       "start_url_key": None})
    assert store.conn().execute("SELECT start_url_key FROM task_index").fetchone() == ("",)
