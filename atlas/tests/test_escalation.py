"""Tests for atlas.escalation: record_escalation, load_escalations, redaction, caps, concurrency."""
from __future__ import annotations

import json
import threading
from datetime import datetime
from pathlib import Path

import pytest

from atlas.escalation import (
    OUTCOMES,
    REASONS,
    SCHEMA_VERSION,
    EscalationRecord,
    default_log_path,
    load_escalations,
    record_escalation,
)


def test_round_trip_dataclass_and_started_at(tmp_path: Path):
    log_file = tmp_path / "nested" / "escalations.jsonl"
    rec = EscalationRecord(
        site="docs.unity.com",
        task="Find Rigidbody drag property",
        task_id="unity-1",
        reason="http_error",
        reason_detail="HTTP 404 Not Found",
        rung=2,
        outcome="script_fixed",
        observed={
            "url": "https://docs.unity.com/Manual/Bad.html",
            "status": 404,
            "title": "Not Found",
            "a11y_chars": 120,
            "links": [{"text": "Rigidbody", "href": "/Manual/class-Rigidbody.html", "score": 0.9}],
            "text_excerpt": "Page not found — café",
            "consent_dismissed": False,
        },
        steps=[{"action": "goto", "target": "/Manual/class-Rigidbody.html", "reason": "follow link", "url_after": "https://docs.unity.com/Manual/class-Rigidbody.html", "ok": True}],
        calls=1,
        seconds=2.5,
        final_url="https://docs.unity.com/Manual/class-Rigidbody.html",
        answer="drag",
        map_pages_added=1,
    )
    written = record_escalation(rec, path=log_file)
    assert written == log_file
    assert log_file.is_file()

    # Ensure ensure_ascii=False preserved UTF-8 characters.
    raw_text = log_file.read_text(encoding="utf-8")
    assert "café" in raw_text

    loaded = load_escalations(log_file)
    assert len(loaded) == 1
    row = loaded[0]
    assert row["schema"] == SCHEMA_VERSION
    assert row["site"] == "docs.unity.com"
    assert row["task_id"] == "unity-1"
    assert row["reason"] == "http_error"
    assert row["outcome"] == "script_fixed"
    assert row["answer"] == "drag"
    assert row["started_at"]
    # started_at must parse as ISO-8601 UTC.
    parsed_dt = datetime.fromisoformat(row["started_at"].replace("Z", "+00:00"))
    assert parsed_dt.tzinfo is not None


def test_env_var_default_path(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    env_log = tmp_path / "env_dir" / "log.jsonl"
    monkeypatch.setenv("ATLAS_ESCALATION_LOG", str(env_log))

    rec = EscalationRecord(site="example.com", task="t", reason="other")
    out = record_escalation(rec)
    assert out == env_log
    rows = load_escalations()
    assert len(rows) == 1
    assert rows[0]["site"] == "example.com"


def test_dict_input_and_unknown_reason_outcome(tmp_path: Path):
    log_file = tmp_path / "dict.jsonl"
    raw = {
        "site": "developer.hashicorp.com",
        "task": "Find cidrsubnet args",
        "reason": "brand_new_reason",
        "outcome": "weird_outcome",
        "extra": {"note": "keep me"},
    }
    record_escalation(raw, path=log_file)
    # Input dict must not be mutated.
    assert raw["reason"] == "brand_new_reason"
    assert raw["outcome"] == "weird_outcome"

    rows = load_escalations(log_file)
    assert len(rows) == 1
    row = rows[0]
    assert row["reason"] == "other"
    assert row["outcome"] == "error"
    assert row["extra"]["original_reason"] == "brand_new_reason"
    assert row["extra"]["original_outcome"] == "weird_outcome"
    assert row["extra"]["note"] == "keep me"
    assert row["schema"] == SCHEMA_VERSION
    assert row["started_at"]


def test_secret_redaction_all_patterns(tmp_path: Path):
    log_file = tmp_path / "secrets.jsonl"
    ant_key = "sk-ant-" + "api03-FakeAnthropicSecret1234567890"
    oai_key = "sk-" + "proj-FakeOpenAISecretKey9876543210"
    bearer_tok = "eyJhbGciOiJIUzI1NiJ9.FakeBearerPayload.Signature123"
    google_key = "AIza" + "SyFakeGoogleApiKey1234567890abcd"
    ghp_tok = "ghp_" + "FakeGithubClassicToken1234567890"
    gho_tok = "gho_" + "FakeGithubOAuthToken1234567890ab"
    gh_pat = "github_pat_" + "11FAKEPAT0123456789_abcdefghijklmnop"
    hex_32 = "0123456789abcdef0123456789abcdef"
    b64_36 = "YWJjZGVmZ2hpamtsbW5vcHFyc3R1dnd4eXowMTIz"

    rec = EscalationRecord(
        site="example.com",
        task=f"fetch with {ant_key} and {oai_key}",
        reason="script_error",
        reason_detail=f"Authorization: Bearer {bearer_tok}; google={google_key}",
        observed={
            "url": f"https://example.com/api?key={hex_32}&token={b64_36}",
            "text_excerpt": f"gh1={ghp_tok} gh2={gho_tok} gh3={gh_pat}",
        },
        extra={"cfg": f"client_secret={hex_32}"},
    )
    record_escalation(rec, path=log_file)
    raw_disk = log_file.read_text(encoding="utf-8")

    for secret in (ant_key, oai_key, bearer_tok, google_key, ghp_tok, gho_tok, gh_pat, hex_32, b64_36):
        assert secret not in raw_disk
    assert "[REDACTED]" in raw_disk

    rows = load_escalations(log_file)
    assert len(rows) == 1
    assert "Bearer [REDACTED]" in rows[0]["reason_detail"]
    assert "key=[REDACTED]" in rows[0]["observed"]["url"]
    assert "token=[REDACTED]" in rows[0]["observed"]["url"]
    assert "client_secret=[REDACTED]" in rows[0]["extra"]["cfg"]


def test_string_and_list_caps(tmp_path: Path):
    log_file = tmp_path / "caps.jsonl"
    rec = EscalationRecord(
        site="docs.unity.com",
        task="T" * 3000,
        reason="verifier_fail",
        reason_detail="D" * 900,
        observed={
            "url": "https://docs.unity.com/" + "u" * 2500,
            "text_excerpt": "E" * 2500,
            "links": [{"text": f"link-{i}", "href": f"/p/{i}", "score": 0.5} for i in range(30)],
        },
        steps=[{"action": "click", "target": f"btn-{i}", "ok": True} for i in range(35)],
        answer="A" * 2500,
        extra={"blob": "X" * 3000},
    )
    record_escalation(rec, path=log_file)
    row = load_escalations(log_file)[0]

    assert len(row["reason_detail"]) == 500
    assert len(row["observed"]["text_excerpt"]) == 1500
    assert len(row["observed"]["links"]) == 15
    assert len(row["steps"]) == 20
    assert len(row["task"]) == 2000
    assert len(row["answer"]) == 2000
    assert len(row["observed"]["url"]) == 2000
    assert len(row["extra"]["blob"]) == 2000


def test_never_raises_on_unwritable_path_or_bad_input(tmp_path: Path, caplog: pytest.LogCaptureFixture):
    # Create a regular file, then try to write to a child path beneath it (guaranteed OSError).
    blocker = tmp_path / "not_a_dir"
    blocker.write_text("file", encoding="utf-8")
    impossible_path = blocker / "sub" / "escalations.jsonl"

    rec = EscalationRecord(site="example.com", task="t", reason="other")
    with caplog.at_level("WARNING"):
        result = record_escalation(rec, path=impossible_path)
    assert result is None
    assert any("record_escalation failed" in m for m in caplog.messages)

    # Also never raises on invalid record type.
    assert record_escalation(None, path=tmp_path / "ok.jsonl") is None  # type: ignore[arg-type]


def test_load_skips_blank_and_bad_lines_and_loads_directory(tmp_path: Path):
    d = tmp_path / "logs"
    d.mkdir()
    f1 = d / "a.jsonl"
    f2 = d / "b.jsonl"
    other = d / "ignore.txt"

    valid1 = EscalationRecord(site="docs.unity.com", task="t1", reason="http_error").to_dict()
    valid2 = EscalationRecord(site="reference.wolfram.com", task="t2", reason="verifier_fail").to_dict()

    f1.write_text(
        "\n"
        + "   \n"
        + "{not valid json\n"
        + "[1, 2, 3]\n"
        + "\"just a string\"\n"
        + json.dumps(valid1)
        + "\n",
        encoding="utf-8",
    )
    f2.write_text(json.dumps(valid2) + "\n", encoding="utf-8")
    other.write_text(json.dumps(valid1) + "\n", encoding="utf-8")

    # Single file skips bad/blank/non-dict lines.
    assert len(load_escalations(f1)) == 1
    assert load_escalations(f1)[0]["site"] == "docs.unity.com"

    # Directory loads all *.jsonl only.
    dir_rows = load_escalations(d)
    assert len(dir_rows) == 2
    assert [r["site"] for r in dir_rows] == ["docs.unity.com", "reference.wolfram.com"]

    # List of paths (including a non-existent path) works cleanly.
    list_rows = load_escalations([f1, tmp_path / "missing.jsonl", f2])
    assert len(list_rows) == 2


def test_concurrent_appends(tmp_path: Path):
    log_file = tmp_path / "concurrent.jsonl"
    n_threads = 8
    per_thread = 25
    errors: list[Exception] = []

    def worker(tid: int) -> None:
        try:
            for i in range(per_thread):
                rec = EscalationRecord(
                    site="docs.unity.com",
                    task=f"task-{tid}-{i}",
                    task_id=f"t-{tid}-{i}",
                    reason="locator_timeout",
                    reason_detail=f"worker {tid} iter {i}",
                    rung=2,
                    outcome="script_fixed",
                )
                out = record_escalation(rec, path=log_file)
                assert out == log_file
        except Exception as exc:
            errors.append(exc)

    threads = [threading.Thread(target=worker, args=(t,)) for t in range(n_threads)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert not errors
    raw_lines = [ln for ln in log_file.read_text(encoding="utf-8").splitlines() if ln.strip()]
    expected = n_threads * per_thread
    assert len(raw_lines) == expected
    rows = load_escalations(log_file)
    assert len(rows) == expected
    assert len({r["task_id"] for r in rows}) == expected


def test_public_constants_and_default_path(monkeypatch: pytest.MonkeyPatch):
    assert SCHEMA_VERSION == 1
    assert REASONS == ("script_error", "http_error", "locator_timeout", "verifier_fail", "unmapped_url", "guard", "other")
    assert OUTCOMES == ("script_fixed", "fallback_answer", "abstain", "error")
    monkeypatch.delenv("ATLAS_ESCALATION_LOG", raising=False)
    p = default_log_path()
    assert p.parts[-3:] == ("data", "escalations", "escalations.jsonl")
