"""dev3 shape set: rewordings and same-shape siblings of the dev3 tasks, for testing script reuse across tasks.

eval/tasks/dev3_shape.json holds one cu_task dict per task (same schema as bench.tasks_dev3) plus base_id (the dev3
task it derives from), variant and evidence (where the expected answer was checked on the live site).

* reworded  (<base_id>__rw): same question, same expected answer and markers, different wording.
* new_value (<base_id>__nv): same site, start_url and kind of page and question, a different item, so a different
  expected answer on a page of the same kind (another codename, colour, package, scene ...).

The two bot-blocked dev3 sites (adaic.org, linux.die.net) have no variants. NV_SKIPPED lists the dev3 tasks that have
a reworded variant but no new_value one, and why. Grade with eval.dev3.grade; eval/validate_shape_tasks.py checks
every task against the live sites with that grader (no model calls).
"""
from __future__ import annotations

import json
from pathlib import Path

from eval.dev3 import _cu, kind_of, site_key

import os

# ATLAS_SHAPE_TASKS: another task file in the same schema (e.g. eval/tasks/new15.json, new sites).
TASKS_FILE = Path(os.environ.get("ATLAS_SHAPE_TASKS") or Path(__file__).resolve().parent / "tasks" / "dev3_shape.json")
VARIANTS = ("reworded", "new_value")
EXT_VARIANTS = VARIANTS + ("original",)  # an ATLAS_SHAPE_TASKS set may carry its own originals
NV_SKIPPED = {
    "dev3_value_khronos_gl46": "the OpenGL page states one spec release date only (4.6 and GLSL 4.60 share it); the "
                               "sibling Khronos API pages checked (OpenGL ES, OpenCL, WebGL, Vulkan) state none",
    "dev3_form_demoqa_practice": "the confirmation heading is a fixed string; other inputs give the same answer",
    "dev3_form_formy_complete": "the success message is a fixed string independent of the inputs",
    "dev3_form_blazedemo_purchase": "the thank-you heading is a fixed string independent of route and name",
    "dev3_form_guru99_register": "the thank-you sentence is a fixed string independent of the inputs",
}
_EXTRA = ("base_id", "variant", "evidence")


def load_shape_tasks(variant=None) -> list[dict]:
    """Atlas task dicts shaped like eval.dev3.load_tasks, plus base_id and variant.

    variant: None (all), "reworded" or "new_value". cu_task excludes base_id/variant/evidence, so it is exactly a
    dev3-schema cu_task; the evidence stays available under task["evidence"].
    """
    allowed = EXT_VARIANTS if os.environ.get("ATLAS_SHAPE_TASKS") else VARIANTS
    if variant is not None and variant not in allowed:
        raise ValueError(f"variant must be one of {allowed} or None, not {variant!r}")
    answer_format = _cu()["answer_format"]
    out = []
    for row in json.loads(TASKS_FILE.read_text(encoding="utf-8")):
        if variant and row["variant"] != variant:
            continue
        cu = {k: v for k, v in row.items() if k not in _EXTRA}
        out.append({"id": cu["id"], "site": site_key(cu["start_url"]), "start_url": cu["start_url"],
                    "task": cu["description"], "kind": kind_of(row["base_id"]), "answer_format": answer_format,
                    "cu_task": cu, "base_id": row["base_id"], "variant": row["variant"],
                    "evidence": row.get("evidence")})
    return out
