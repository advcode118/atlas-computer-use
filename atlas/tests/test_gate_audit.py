"""Run the audit on a throwaway store populated through the production writers."""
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

    def audit():
        proc = subprocess.run(
            [sys.executable, "-m", "eval.gate_audit", "--json"], cwd=ATLAS,
            env={**os.environ, "ATLAS_DB": str(db), "ATLAS_DB_URL": ""},
            text=True, capture_output=True, timeout=20,
        )
        assert proc.stdout, proc.stderr
        return proc.returncode, json.loads(proc.stdout)

    return audit


def save_script(shape, code):
    path = scriptgen.write_file(SITE, TASK, code, 1)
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
    store.index_task(SITE, TASK, store.shape_key("read current release", "docs", {}), {}, {})
    store.save_compiled(SITE, TASK, {"url": "https://docs.example/releases", "selector": ".version"})

    status, report = audit_store()
    assert status == 0, report
    assert report["stored"] == {
        "checked": 3, "scripts_checked": 2, "compiled_checked": 1, "violations": [], "flagged": [],
    }
    assert all(check.get("refused", check.get("pass_ok")) for check in report["functional"])


def test_audit_rejects_unsafe_payloads_and_modified_wrappers(audit_store):
    save_script("unexpected import", "import sys\n\n" + READ)
    path = save_script("different wrapper", READ)
    path.write_text(path.read_text(encoding="utf-8").replace("import sys", "import sys as changed", 1),
                    encoding="utf-8")
    store.index_task(SITE, TASK, store.shape_key("different wrapper", "docs", {}), {}, {})
    store.save_compiled(SITE, TASK, {"url": "https://docs.example/releases", "method": "POST"})

    status, report = audit_store()
    assert status == 1
    stored = report["stored"]
    assert stored["scripts_checked"] == 2
    violations = stored["violations"]
    assert len(violations) == 3
    reasons = {v["key"]: v["why"] for v in violations}
    assert reasons[store.shape_key("unexpected import", "docs", {})] == "guard: name not allowed: sys"
    assert reasons[store.shape_key("different wrapper", "docs", {})] == (
        "guard: must not redefine Atlas runtime names at top level: ['UA']"
    )
    assert [why for key, why in reasons.items() if key.startswith("compiled:")] == [
        "compiled entry is not a plain GET (['method'])",
    ]
