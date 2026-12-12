"""Exact reuse keys on the original task text (outer whitespace stripped only). Offline, SQLite."""
import pytest

from atlas import store

SITE = "s.org"
TASK = "Price of the book 'Sharp Objects'?"


@pytest.fixture
def db(tmp_path, monkeypatch):
    monkeypatch.setattr(store, "DB", tmp_path / "t.db")
    monkeypatch.setattr(store, "DB_URL", None)
    monkeypatch.setattr(store, "SCRIPT_CACHE", tmp_path / "cache")
    c = store.conn()
    c.execute("INSERT INTO active VALUES (?, 3, 'now', 'test')", (SITE,))
    c.commit()
    script = tmp_path / "shape.py"
    script.write_text("def run(page, params):\n    return params['title']\n", encoding="utf-8")
    return script


def _index(script, text=TASK, params=None):
    key = store.save_shape(SITE, "price of the book {title}", "book", {"title": "Sharp Objects"}, str(script), {},
                           text)
    assert store.index_task(SITE, text, key, params or {"title": "Sharp Objects"}, {}) is True
    return key


def test_key_keeps_case_and_inner_whitespace():
    assert store._task_key("  Price of  A?\n") == "Price of  A?"
    assert store._task_key("price of a?") != store._task_key("Price of A?")


def test_only_the_exact_text_is_an_exact_hit(db):
    _index(db)
    assert store.indexed_task(SITE, TASK)["params"] == {"title": "Sharp Objects"}
    assert store.indexed_task(SITE, f"  {TASK}\n")["params"] == {"title": "Sharp Objects"}  # outer space only
    for variant in (TASK.lower(), TASK.upper(), TASK.replace(" ", "  "), "price of the book 'sharp objects'?"):
        assert store.indexed_task(SITE, variant) is None  # falls through to verified shape reuse


def test_case_variants_do_not_share_or_overwrite_an_exact_binding(db):
    key = _index(db, TASK, {"title": "Sharp Objects"})
    other = "price of the book 'sharp objects'?"
    assert store.index_task(SITE, other, key, {"title": "sharp objects"}, {}) is True
    assert store.indexed_task(SITE, TASK)["params"] == {"title": "Sharp Objects"}
    assert store.indexed_task(SITE, other)["params"] == {"title": "sharp objects"}


def test_compiled_replay_is_exact_text_only(db):
    _index(db)
    assert store.save_compiled(SITE, TASK, {"url": "https://s.org/book/sharp-objects"}) is True
    assert store.compiled_for(SITE, TASK)["url"] == "https://s.org/book/sharp-objects"
    assert store.compiled_for(SITE, TASK.lower()) is None
    assert store.save_compiled(SITE, TASK.lower(), {"url": "https://s.org/x"}) is False


def test_verified_script_is_exact_text_only(db):
    store.save_verified_script(SITE, "Open the Docs", str(db))
    assert store.verified_script(SITE, "Open the Docs")
    assert store.verified_script(SITE, "open the docs") is None


def test_legacy_normalized_rows_are_never_exact(db):
    """Rows written under the old lowercased, space-collapsed key carry no task_text and are not exact hits,
    even when the lookup text happens to equal that key."""
    key = store.save_shape(SITE, "price of the book {title}", "book", {"title": "A"}, str(db), {}, "x")
    sha = store._code_sha(db.read_text(encoding="utf-8"))
    legacy = "price of the book 'sharp objects'?"
    c = store.conn()
    c.execute("INSERT INTO task_index(site, task_key, shape_key, params_json, map_version, answer_sig_json, code_sha) "
              "VALUES (?, ?, ?, '{\"title\": \"A\"}', 3, '{}', ?)", (SITE, legacy, key, sha))
    c.execute("INSERT INTO compiled(site, task_key, entry_json, map_version, code_sha, shape_key, params_json, "
              "binding_sha) VALUES (?, ?, '{}', 3, ?, ?, '{\"title\":\"A\"}', ?)",
              (SITE, legacy, sha, key, store.binding_sha(key, {"title": "A"}, sha, 3, "{}")))
    c.execute("INSERT INTO scripts(site, task_key, path, map_version, verified_at, code) VALUES (?, ?, ?, 3, 'now', ?)",
              (SITE, legacy, str(db), db.read_text(encoding="utf-8")))
    c.commit()
    assert store.indexed_task(SITE, legacy) is None
    assert store.compiled_for(SITE, legacy) is None
    assert store.verified_script(SITE, legacy) is None
    assert store.all_indexed() == []
    # a fresh verified index of the same text replaces the legacy row and is exact from then on
    assert store.index_task(SITE, legacy, key, {"title": "A"}, {}) is True
    assert store.indexed_task(SITE, legacy)["params"] == {"title": "A"}
    assert [r["task_key"] for r in store.all_indexed()] == [legacy]


def test_null_contract_key_is_rejected_by_not_null_schema(db):
    import sqlite3
    key = _index(db)
    sha = store._code_sha(db.read_text(encoding="utf-8"))
    text = "null contract exact task"
    c = store.conn()
    with pytest.raises(sqlite3.IntegrityError):
        c.execute(
            "INSERT INTO task_index(site, task_key, task_text, shape_key, params_json, map_version, answer_sig_json, "
            "code_sha, contract_key) VALUES (?, ?, ?, ?, '{\"title\": \"A\"}', 3, '{}', ?, NULL)",
            (SITE, text, text, key, sha),
        )
    c.rollback()
    assert store.indexed_task(SITE, text) is None
    assert store.indexed_task(SITE, text, contract_key="") is None


def test_start_url_key_normalizes_root_and_preserves_nonroot_trailing_slash():
    assert store.start_url_key("HTTPS://EXAMPLE.test/a/b/#frag") == "https://example.test/a/b/"
    assert store.start_url_key("https://example.test/a/b") == "https://example.test/a/b"
    assert store.start_url_key("https://example.test/a/b") != store.start_url_key("https://example.test/a/b/")
    assert store.start_url_key("https://example.test") == "https://example.test/"
    assert store.start_url_key("HTTPS://EXAMPLE.test") == store.start_url_key("https://example.test/")
    assert store.start_url_key("https://example.test/a/b?x=1#frag") == "https://example.test/a/b?x=1"
    assert store.start_url_key("https://example.test/a/b?x=/") == "https://example.test/a/b?x=/"
    assert store.start_url_key("") == ""


def test_start_url_slash_variant_lookup_requires_explicit_opt_in(db):
    key = store.save_shape(SITE, "price of the book {title}", "book", {"title": "Sharp Objects"}, str(db), {}, TASK)
    bare, slash = "https://s.org/docs", "https://s.org/docs/"
    assert store.index_task(SITE, TASK, key, {"title": "Sharp Objects"}, {}, start_url=bare) is True
    assert store.indexed_task(SITE, TASK, start_url=slash) is None
    assert store.indexed_task(SITE, TASK, start_url=bare)["start_url_key"] == bare
    variant = store.indexed_task(SITE, TASK, start_url=slash, allow_start_variant=True)
    assert variant is not None and variant["start_url_key"] == bare


def test_start_url_key_preserves_spa_routes_but_strips_ordinary_anchors():
    assert store.start_url_key("https://example.test/app#/a") != store.start_url_key("https://example.test/app#/b")
    assert store.start_url_key("https://example.test/app#!/a") != store.start_url_key("https://example.test/app#!/b")
    assert store.start_url_key("https://example.test/app#/a") == "https://example.test/app#/a"
    assert store.start_url_key("https://example.test/app#!/a") == "https://example.test/app#!/a"
    assert store.start_url_key("https://example.test/app#section") == "https://example.test/app"
    assert store.start_url_key("https://example.test/app#top") == store.start_url_key("https://example.test/app")


def test_same_task_text_indexes_independently_by_start_url(db):
    key = store.save_shape(SITE, "price of the book {title}", "book", {"title": "Sharp Objects"}, str(db), {}, TASK)
    u38 = "https://s.org/ftp/python/3.8.0/"
    u39 = "https://s.org/ftp/python/3.9.0/"
    assert store.index_task(SITE, TASK, key, {"title": "3.8.0"}, {}, start_url=u38) is True
    assert store.index_task(SITE, TASK, key, {"title": "3.9.0"}, {}, start_url=u39) is True

    assert store.indexed_task(SITE, TASK, start_url=u38)["params"] == {"title": "3.8.0"}
    assert store.indexed_task(SITE, TASK, start_url=u39)["params"] == {"title": "3.9.0"}
    # Canonical spelling differences share the row; a different URL and a legacy URL-less lookup do not.
    assert store.indexed_task(SITE, TASK, start_url="HTTPS://S.ORG/ftp/python/3.8.0/#readme")["params"] == {"title": "3.8.0"}
    assert store.indexed_task(SITE, TASK, start_url="https://s.org/ftp/python/3.10.0/") is None
    assert store.indexed_task(SITE, TASK) is None


def test_legacy_urlless_exact_row_is_only_a_fallback_for_explicit_urls(db):
    key = store.save_shape(SITE, "price of the book {title}", "book", {"title": "Sharp Objects"}, str(db), {}, TASK)
    u38 = "https://s.org/ftp/python/3.8.0/"
    u39 = "https://s.org/ftp/python/3.9.0/"
    assert store.index_task(SITE, TASK, key, {"title": "legacy"}, {}) is True
    assert store.indexed_task(SITE, TASK, start_url=u38)["params"] == {"title": "legacy"}

    assert store.index_task(SITE, TASK, key, {"title": "3.8.0"}, {}, start_url=u38) is True
    assert store.indexed_task(SITE, TASK, start_url=u38)["params"] == {"title": "3.8.0"}
    assert store.indexed_task(SITE, TASK)["params"] == {"title": "legacy"}
    assert store.indexed_task(SITE, TASK, start_url=u39)["params"] == {"title": "legacy"}


def test_compiled_exact_replays_are_independent_by_start_url(db):
    key = store.save_shape(SITE, "price of the book {title}", "book", {"title": "Sharp Objects"}, str(db), {}, TASK)
    u38 = "https://s.org/ftp/python/3.8.0/"
    u39 = "https://s.org/ftp/python/3.9.0/"
    assert store.index_task(SITE, TASK, key, {"title": "3.8.0"}, {}, start_url=u38) is True
    assert store.index_task(SITE, TASK, key, {"title": "3.9.0"}, {}, start_url=u39) is True
    assert store.save_compiled(SITE, TASK, {"url": u38, "answer": "3.8"}, start_url=u38) is True
    assert store.save_compiled(SITE, TASK, {"url": u39, "answer": "3.9"}, start_url=u39) is True

    assert store.compiled_for(SITE, TASK, start_url=u38)["answer"] == "3.8"
    assert store.compiled_for(SITE, TASK, start_url=u39)["answer"] == "3.9"
    assert store.compiled_for(SITE, TASK, start_url="https://s.org/ftp/python/3.10.0/") is None
    assert store.compiled_for(SITE, TASK) is None


def test_all_indexed_returns_start_url_key_and_verified_start_url(db):
    key = store.save_shape(SITE, "price of the book {title}", "book", {"title": "Sharp Objects"}, str(db), {}, TASK)
    start = "https://s.org/app#/item/1"
    sig = {"_start_url": start}
    assert store.index_task(SITE, TASK, key, {"title": "Sharp Objects"}, sig, start_url=start) is True

    row = next(r for r in store.all_indexed() if r["site"] == SITE and r["task_key"] == TASK)
    assert row["start_url"] == start
    assert row["start_url_key"] == store.start_url_key(start)
    assert row["start_url_key"].endswith("#/item/1")
