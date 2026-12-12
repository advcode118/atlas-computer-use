"""The locked v11 set: 30 families, each asked four ways. Loads the pinned files and turns a family into a task."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

from arms import HERE, load_module

SUITE, GRADER, MANIFEST = HERE / "compass_heldout_v11.json", HERE / "heldout_grader.py", HERE / "compass_heldout_v11.sha256"
FROZEN = HERE.parent / "compass" / "triager_grader.py"
TIERS = ("cold", "exact", "reworded", "sibling")


def sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes().replace(b"\r\n", b"\n")).hexdigest()


def load(suite: Path = SUITE) -> tuple[list[dict[str, Any]], Any]:
    """Families and the grading function. Every file must match its pin."""
    pins = dict(reversed(line.split()) for line in MANIFEST.read_text(encoding="utf-8").splitlines() if line.strip())
    for path in (suite, GRADER, FROZEN):
        if pins.get(path.name) != sha(path):
            raise RuntimeError(f"{path.name} does not match its locked hash")
    grade = load_module("hv11_overlay", GRADER).make_grade_run(load_module("hv11_frozen", FROZEN).grade_run)
    return json.loads(suite.read_text(encoding="utf-8"))["families"], grade


def task(family: dict[str, Any], tier: str) -> dict[str, Any]:
    """One question with its key. A reworded question has the key of the base question."""
    source = family["sibling"] if tier == "sibling" else family["base"]
    out = {k: v for k, v in source.items() if k != "proof"}
    if tier == "reworded":
        out["goal"] = family["reworded"]["goal"]
    return {**out, "id": family["id"], "tier": family["kind"], "sites": family["sites"], "expected_status": "completed",
            "expected_actions": "1", "map_mode": "unmapped", "model_compare": False}
