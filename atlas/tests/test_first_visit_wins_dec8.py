"""8 Dec first-visit wins: verified where-in membership grounding and read-only mirror redirects."""
import json

from atlas import contract, scriptgen
from atlas.compass import compute, engine


def _prov(expr: str, rows: list[dict]) -> str:
    eng = engine.CompassEngine()
    eng._goal_text = "sum the bytes of redis-6.2.0.tar.gz and redis-7.0.0.tar.gz"
    eng.values["rows"] = {"status": "ok", "grounded": True, "receipt_origin": "rows", "output": rows}
    inputs = eng._resolve_refs({"rows": "@rows.output"})
    act = engine.CompassAction(type="compute", inputs={"rows": "@rows.output"}, expression=expr)
    value = compute.evaluate(expr, inputs)
    prov, _ = eng._compute_provenance(act, inputs, output_value=value)
    return json.dumps(prov)


ROWS = [{"filename": f"redis-{v}.tar.gz", "bytes": 1000 + i}
        for i, v in enumerate(["6.2.0", "7.0.0", "7.2.0", "5.0.1"])]


def test_where_in_goal_list_grounds_only_when_every_name_matches_one_row():
    ok = "['redis-6.2.0.tar.gz', 'redis-7.0.0.tar.gz']"
    assert _prov(f"sum(pluck(where(rows, 'filename', 'in', {ok}), 'bytes'))", ROWS) == '"G"'
    assert _prov(f"len(where(rows, 'filename', 'in', {ok}))", ROWS) == '"G"'
    missing = "['redis-6.2.0.tar.gz', 'redis-9.9.9.tar.gz']"
    assert _prov(f"sum(pluck(where(rows, 'filename', 'in', {missing}), 'bytes'))", ROWS) == '"U"'
    dup = "['redis-6.2.0.tar.gz', 'redis-6.2.0.tar.gz']"
    assert _prov(f"sum(pluck(where(rows, 'filename', 'in', {dup}), 'bytes'))", ROWS) == '"U"'
    assert _prov("sum(pluck(where(rows, 'filename', 'in', []), 'bytes'))", ROWS) == '"U"'
    twice = ROWS + [dict(ROWS[0])]
    assert _prov(f"sum(pluck(where(rows, 'filename', 'in', {ok}), 'bytes'))", twice) == '"U"'


_REFUSAL = ("no active map for downloads.xiph.org: redirect target is outside the allowed host scope: "
            "https://ftp.osuosl.org/pub/xiph/releases/flac/")


def _spec(**kw):
    base = dict(task="Extract rows", site="downloads.xiph.org", id="flac", task_kind="extract_records",
                start_url="https://downloads.xiph.org/releases/flac/")
    base.update(kw)
    return contract.StepSpec(**base)


def test_mirror_alias_only_for_anonymous_read_only_public_hosts():
    assert scriptgen._mirror_redirect_alias(_spec(), {"errors": [_REFUSAL]}) == {
        "url": "https://ftp.osuosl.org/pub/xiph/releases/flac/", "host": "ftp.osuosl.org"}
    assert scriptgen._mirror_redirect_alias(_spec(), {"errors": [_REFUSAL], "verified": True}) is None
    assert scriptgen._mirror_redirect_alias(_spec(allowed_hosts=("downloads.xiph.org",)), {"errors": [_REFUSAL]}) is None
    assert scriptgen._mirror_redirect_alias(_spec(task_kind="mutate", effect_class="external_commit"),
                                            {"errors": [_REFUSAL]}) is None
    assert scriptgen._mirror_redirect_alias(_spec(auth_state="user"), {"errors": [_REFUSAL]}) is None
    for bad in ("https://127.0.0.1/x", "https://localhost/x", "https://10.0.0.5/x", "https://intranet/x",
                "https://u:p@mirror.example.org/x", "https://mirror.example.org:8443/x"):
        err = "redirect target is outside the allowed host scope: " + bad
        assert scriptgen._mirror_redirect_alias(_spec(), {"errors": [err]}) is None, bad
    assert scriptgen._mirror_redirect_alias(_spec(), {"errors": ["some other failure"]}) is None


def test_solve_step_reruns_on_mirror_and_binds_receipt_to_the_planned_step(monkeypatch):
    calls = []

    def fake_solve_script(task, model, **kw):
        calls.append(task)
        if len(calls) == 1:
            return {"errors": [_REFUSAL], "llm_calls": 0, "usd": 0.0}
        return {"verified": True, "ok_run": True, "answer": [{"filename": "flac-1.4.0.tar.xz"}], "errors": [],
                "llm_calls": 2, "usd": 0.01, "final_url": "https://ftp.osuosl.org/pub/xiph/releases/flac/",
                "visited_urls": ["https://ftp.osuosl.org/pub/xiph/releases/flac/"]}

    monkeypatch.setattr(scriptgen, "solve_script", fake_solve_script)
    receipt = scriptgen.solve_step(_spec(), "gpt-6.1-sol")
    assert len(calls) == 2
    assert calls[1]["start_url"] == "https://ftp.osuosl.org/pub/xiph/releases/flac/"
    assert receipt.site == "downloads.xiph.org"
    assert receipt.evidence["redirected_from"] == "https://downloads.xiph.org/releases/flac/"
    assert receipt.evidence["visited_urls"][0] == "https://downloads.xiph.org/releases/flac/"
    assert receipt.evidence["redirect_chain"][:2] == ["https://downloads.xiph.org/releases/flac/",
                                                      "https://ftp.osuosl.org/pub/xiph/releases/flac/"]
    assert any("redirected to mirror" in e for e in receipt.errors)


def test_filename_field_is_a_target_identity_field():
    from atlas.compass.engine import _target_identity_field_plausible
    target = {"key": "busybox-99-0-0-tar-bz2", "entity": "busybox-99.0.0.tar.bz2"}
    for field in ("filename", "file_name", "file", "basename"):
        assert _target_identity_field_plausible(field, target)
    assert not _target_identity_field_plausible("file_size", target)


def test_subject_container_matches_singular_or_plural_goal_phrase():
    from atlas.compass.engine import _subject_key_in_text
    goal = "Return JSON keys: display_requests, registry_events, display_event_count (ints)."
    assert _subject_key_in_text("display_events", goal)
    assert _subject_key_in_text("registry_event", goal)
    assert not _subject_key_in_text("keyboard_events", goal)
    assert not _subject_key_in_text("gcc_11", "Extract the date of GCC 12.1")



def test_date_iso_accepts_year_first_slash_dates_only():
    import pytest
    assert compute.evaluate("date_iso('2023/09/19')", {}) == "2023-09-19"
    assert compute.evaluate("date_iso('2023.03.21')", {}) == "2023-03-21"
    for bad in ("19/09/2023", "2023/13/01", "2023/09-19"):
        with pytest.raises(Exception):
            compute.evaluate(f"date_iso('{bad}')", {})
