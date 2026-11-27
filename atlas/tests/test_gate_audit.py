"""Run the audit on a throwaway store populated through the production writers."""
import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from atlas import scriptgen, store

ATLAS = Path(__file__).resolve().parents[1]
SITE = "docs.example"
TASK = "Read the current release from the documentation."
END = "# --- end helpers ---\n"
READ = """def run(page, params):
    goto(page, 'https://docs.example/releases')
    return read_field(page, 'main .version')
"""


@pytest.fixture
def audit_store(tmp_path, monkeypatch):
    db = tmp_path / "audit.db"
    monkeypatch.setattr(store, "DB", db)
    monkeypatch.setattr(store, "DB_URL", None)
    monkeypatch.setattr(scriptgen, "OUT", tmp_path / "generated")

    return lambda: run_audit(db)


def run_audit(db):
    proc = subprocess.run(
        [sys.executable, "-m", "eval.gate_audit", "--json"], cwd=ATLAS,
        env={**os.environ, "ATLAS_DB": str(db), "ATLAS_DB_URL": ""},
        text=True, capture_output=True, timeout=60,
    )
    assert proc.stdout, proc.stderr
    return proc.returncode, json.loads(proc.stdout)


def save_script(shape, code, shot=1):
    path = scriptgen.write_file(SITE, TASK, code, shot)
    store.save_shape(SITE, shape, "docs", {}, str(path), {}, TASK)
    return path


def test_audit_requires_stored_scripts_even_with_compiled_rows(audit_store):
    store.save_compiled(SITE, TASK, {"url": "https://docs.example/releases", "selector": ".version"})
    status, report = audit_store()
    assert status == 1
    assert report["ok"] is False
    assert report["stored"]["violations"][0]["why"] == "no stored scripts checked"


def test_audit_checks_seeded_library(audit_store):
    save_script("read current release", READ)
    save_script("read documentation heading", READ.replace(".version", "h1")).unlink()
    store.save_compiled(SITE, TASK, {"url": "https://docs.example/releases", "selector": ".version"})

    status, report = audit_store()
    assert status == 0, report
    assert report["stored"] == {
        "checked": 3, "scripts_checked": 2, "compiled_checked": 1, "violations": [], "flagged": [],
        "legacy_runtime": 0, "legacy_runtimes": {},
    }
    assert all(check.get("refused", check.get("pass_ok")) for check in report["functional"])


def test_audit_rejects_unsafe_payloads_and_modified_wrappers(audit_store):
    save_script("unexpected import", "import sys\n\n" + READ)
    path = save_script("different wrapper", READ)
    changed_rt = scriptgen.RT.replace("import sys", "import sys as changed", 1)
    path.write_text(path.read_text(encoding="utf-8").replace("import sys", "import sys as changed", 1),
                    encoding="utf-8")
    path = save_script("different suffix", READ.replace(".version", ".release"))  # its own file
    path.write_text(path.read_text(encoding="utf-8").replace("main(_run_obs)", "main(run)", 1), encoding="utf-8")
    changed_suffix = scriptgen._MODEL_SUFFIX.replace("main(_run_obs)", "main(run)", 1)
    store.save_compiled(SITE, TASK, {"url": "https://docs.example/releases", "method": "POST"})

    status, report = audit_store()
    assert status == 1
    stored = report["stored"]
    assert stored["scripts_checked"] == 3
    violations = stored["violations"]
    assert len(violations) == 4
    reasons = {v["key"]: v["why"] for v in violations}
    assert reasons[store.shape_key("unexpected import", "docs", {})] == "guard: name not allowed: sys"
    assert reasons[store.shape_key("different wrapper", "docs", {})] == (
        f"unrecognised runtime: sha256 {sha(changed_rt)[:12]} is neither today's rt.py nor a known older one "
        "(rt_history.json)"
    )
    assert reasons[store.shape_key("different suffix", "docs", {})] == (
        f"unrecognised observation suffix: sha256 {sha(changed_suffix)[:12]} is neither today's nor a known older "
        "one (rt_history.json)"
    )
    assert [why for key, why in reasons.items() if key.startswith("compiled:")] == [
        "compiled entry is not a plain GET (['method'])",
    ]


def sha(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def old_parts():
    """(runtime, suffix) the committed replay library embeds: rt.py of f90487f (21 Nov, before the commit guard)."""
    lib = json.loads((ATLAS / "eval" / "replay_lib.json").read_text(encoding="utf-8"))
    body = "\n\n\n".join(lib["chunks"][h] for h in lib["shapes"][0]["script"]["chunks"]).partition("\n")[2]
    return body[:body.index(END) + len(END)], body[body.rindex("\n\n\n_OBS_JS = "):]


def save_old(shape, code, rt, suffix):
    path = save_script(shape, code)
    hdr = path.read_text(encoding="utf-8").partition("\n")[0]
    path.write_text(hdr + "\n" + rt + "\n\n" + code.strip() + suffix, encoding="utf-8")
    return path


def test_audit_strips_known_older_runtime_but_still_checks_its_payload(audit_store):
    rt, suffix = old_parts()
    save_old("old runtime read", READ, rt, suffix)
    save_old("old runtime import", "import sys\n\n" + READ, rt, suffix)
    save_old("old runtime edited", READ.replace(".version", ".release"),  # its own file
             rt.replace("import json", "import json  # edited", 1), suffix)

    status, report = audit_store()
    assert status == 1
    stored = report["stored"]
    assert stored["scripts_checked"] == 3 and stored["legacy_runtime"] == 2
    assert list(stored["legacy_runtimes"]) == [next(iter(stored["legacy_runtimes"]))]
    assert next(iter(stored["legacy_runtimes"])).startswith("f90487f")
    reasons = {v["key"]: v["why"] for v in stored["violations"]}
    assert len(stored["violations"]) == 2
    assert reasons[store.shape_key("old runtime import", "docs", {})] == "guard: name not allowed: sys"
    assert reasons[store.shape_key("old runtime edited", "docs", {})].startswith("unrecognised runtime: sha256 ")
    assert store.shape_key("old runtime read", "docs", {}) not in reasons


def test_replay_lib_import_then_gate_audit_is_clean(tmp_path):
    """The committed replay library (52 scripts saved under the 21 Nov runtime) audits clean once its older runtime
    is recognised, instead of 52 false 'must not redefine Atlas runtime names' violations."""
    sys.path.insert(0, str(ATLAS))
    from eval import replay_lib

    db = tmp_path / "replay.db"
    got = replay_lib.import_(ATLAS / "eval" / "replay_lib.json", db)
    assert got["shapes"] == 52
    status, report = run_audit(db)
    stored = report["stored"]
    assert stored["violations"] == [], stored["violations"][:3]
    assert (status, report["ok"], stored["scripts_checked"], stored["checked"]) == (0, True, 52, 52)
    assert stored["legacy_runtime"] == 52
    assert [k[:7] for k in stored["legacy_runtimes"]] == ["f90487f"]


def test_audit_scans_the_legacy_scripts_table_too(audit_store):
    """The audit covers both reuse tables: a bad exact-task script in `scripts` is a violation even with no shapes."""
    path = scriptgen.write_file(SITE, TASK, "import sys\n\n" + READ, 1)
    store.save_verified_script(SITE, TASK, str(path))

    status, report = audit_store()
    assert status == 1
    stored = report["stored"]
    assert stored["scripts_checked"] == 1
    assert len(stored["violations"]) == 1
    v = stored["violations"][0]
    assert v["key"].startswith("script:") and v["why"] == "guard: name not allowed: sys"


def test_present_but_bad_local_script_is_never_masked_by_the_db_copy(audit_store):
    """A missing local file may use the DB copy, but a present empty/binary/unreadable/invalid file cannot."""
    empty = save_script("empty local file", READ, 1)
    empty.write_text("", encoding="utf-8")
    binary = save_script("binary local file", READ, 2)
    binary.write_bytes(b"\xff\xfe\x00x")
    unreadable = save_script("unreadable local file", READ, 3)
    unreadable.unlink()
    unreadable.mkdir()
    invalid = save_script("invalid local file", READ, 4)
    invalid.write_text("def run(page, params:\n", encoding="utf-8")
    absent = save_script("absent local file", READ, 5)
    absent.unlink()  # absent is the one case that may fall back to the stored source

    status, report = audit_store()
    assert status == 1
    stored = report["stored"]
    assert stored["scripts_checked"] == 2  # the absent file's DB copy plus the present invalid source
    reasons = {v["key"]: v["why"] for v in stored["violations"]}
    assert reasons[store.shape_key("empty local file", "docs", {})] == "local script is empty"
    assert reasons[store.shape_key("binary local file", "docs", {})].startswith("local script is not UTF-8")
    assert reasons[store.shape_key("unreadable local file", "docs", {})].startswith("local script is unreadable")
    assert reasons[store.shape_key("invalid local file", "docs", {})].startswith("guard: syntax error")
    assert store.shape_key("absent local file", "docs", {}) not in reasons
