"""Run the locked Atlas compass evaluation suite.

The runner independently verifies the exact locked suite, manifest and grader bytes before compiling
the grader in memory, seeds an isolated Atlas SQLite store only from ``atlas/maps`` blobs at a pinned
baseline commit, and writes one JSONL row per task plus a machine-readable summary.  ``--dry-run``
exercises the complete lock, seeding, adaptation, grading, output and summary pipeline with a fake
offline triage function.

Direct use from the repository root:

    python atlas/eval/compass/run_compass_eval.py --dry-run

A real run imports ``atlas.compass.triage`` lazily only after the isolated store and ledger
environment is in place.  This file never writes to the normal Atlas store or the normal OpenAI or
Claude ledgers.  OpenAI calls are constrained to the run-specific ledger named by ``--ledger``
(default ``~/.cu-optimisation/openai-spend-triager-20261129.json``) and a cap of at most USD 45 (raised from 25 on 1 Dec 2026 at the user's request).
Claude subscription accounting uses the run-specific ``--claude-ledger``.
"""
from __future__ import annotations

import argparse
import hashlib
import importlib.util
import inspect
import json
import math
import os
import re
import statistics
import subprocess
import sys
import tempfile
import threading
import time
from concurrent.futures import thread as _cf_thread
from contextlib import contextmanager
from dataclasses import asdict, is_dataclass
from datetime import datetime, timezone
from fractions import Fraction
from pathlib import Path
from types import ModuleType, SimpleNamespace
from typing import Any, Callable

HERE = Path(__file__).resolve().parent
ATLAS_ROOT = HERE.parents[1]
REPO_ROOT = ATLAS_ROOT.parent
if str(ATLAS_ROOT) not in sys.path:
    sys.path.insert(0, str(ATLAS_ROOT))
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

from atlas.compass_defaults import DEFAULT_COMPASS_MODEL  # noqa: E402 - script entry point sets the package path above

LOCK_PATH = HERE / "triager_eval_v1.sha256"
EXPECTED_SUITE_SHA256 = "941de25fbdef6ce8ea3b324f48d0ba03c19fa56c662657786bddaea65f2fd91a"
EXPECTED_GRADER_SHA256 = "02a267ba51d19a73ac3c50ed337d8c18ab5f0bcff406e61ffb5aaec0f60ebdde"
EXPECTED_MANIFEST_SHA256 = "d1653fd88a574c9d61a166aef7eccf642ded6e3bb455b8eeb9cf25cb62a57910"
EXPECTED_HELDOUT_SUITE_SHA256 = "daacb08bf2a04a99af61988780612c7853f7642127bace70fa3eb926050fa022"
EXPECTED_HELDOUT_MANIFEST_SHA256 = "ef39c76ebbfc8e951505002f5352cf6427d136443cd9046cab2c3b1e1237dac4"
# Held-out-only grading layer: wraps the locked grader's grade_run with stricter checks. The dev suite has no
# overlay, so dev grading is the locked grade_run itself.
EXPECTED_HELDOUT_GRADER_SHA256 = "98209cc3215ef32d73bb2ace67678b13367d0a62128aab8a8121ce550e1c8c33"
EXPECTED_HELDOUT_V2_SUITE_SHA256 = "528d402f9fc3706e15047fb0e9f705b4035e0c748c58d160531615af41da1449"
EXPECTED_HELDOUT_V2_MANIFEST_SHA256 = "2ccf5f3eab30306de8254adf02604db17beea1032a8dc5bcb8b1fa3837163ce6"
EXPECTED_HELDOUT_V2_GRADER_SHA256 = "5d68017f4c326fbe17a83031cdc2a9f8d4552141d0a4fb1c1255c6bed3212060"
EXPECTED_HELDOUT_V3_SUITE_SHA256 = "c346aaae758b1a016ddf887a534f6a7185f91765ec360c702d4321a13929ca54"
EXPECTED_HELDOUT_V3_MANIFEST_SHA256 = "625cfe2eb0c4605d2d4144d2a7a02a285dbed34fa4f09aad7782064065e49138"
EXPECTED_HELDOUT_V3_GRADER_SHA256 = "8fd58308f8d559837d28133a48cc634d063332a7a3959b6ffe8681193d3b4879"
EXPECTED_HELDOUT_V4_SUITE_SHA256 = "dfa73af05ce3b159cf361de73bf4ce22977229c5360513107a1aed7a99be5f8e"
EXPECTED_HELDOUT_V4_MANIFEST_SHA256 = "2329999ffed982d646d7bea700d70b947949a2cebf62ad81b23e6203885f1a60"
EXPECTED_HELDOUT_V4_GRADER_SHA256 = "03c496373841e1a51a4486f1d053c6d86450157f9717076b8222018c58e6f187"
EXPECTED_HELDOUT_V5_SUITE_SHA256 = "2e6c7c0564e82c856adf2389c8c46f9256cdb7d3fc79db154643ee2854bfc3ec"
EXPECTED_HELDOUT_V5_MANIFEST_SHA256 = "264f9bcec3c52dc2eb6acff077caabd9dfa7d0ed31c59f5ba91f55228555c632"
EXPECTED_HELDOUT_V5_GRADER_SHA256 = "643e8deb86d57d3aeb90ad2f31442e99dd8ef3309402ec60660e58cdb7057b6e"
EXPECTED_HELDOUT_V6_SUITE_SHA256 = "094184be71e21987cb0871c880d7191aa5bff3183b37e75b43e27eb90eb0455b"
EXPECTED_HELDOUT_V6_MANIFEST_SHA256 = "2740bc169622e92668288a59dba3a8fc57fbb446629cf85413bb817daaab51a0"
EXPECTED_HELDOUT_V6_GRADER_SHA256 = "ea3fe7d3df1472dc7581efcc82e039c8514ebc7a842d72e600cbe94a7db15cd8"
EXPECTED_HELDOUT_V7_SUITE_SHA256 = "53604b9b0e612376287aa13b250b7f0258ae204b46d8630500ccc053c3df8db2"
EXPECTED_HELDOUT_V7_MANIFEST_SHA256 = "6e3dd83c7de58521d9c498136fe1cfb01eb414e68652d58748efe6213e5d20d0"
EXPECTED_HELDOUT_V7_GRADER_SHA256 = "a28be016ffea4884c547907988375d47361d8105172fee37595f28569cce6445"
EXPECTED_HELDOUT_V10_SUITE_SHA256 = "30ac51a1eb169321729513cb5351e627fdffe007cdb51fc685e33df57e36b348"
EXPECTED_HELDOUT_V10_MANIFEST_SHA256 = "180e56eb6c63783ddc532c3ec352594f77e9cef958c1961519702664cffb1c21"
EXPECTED_HELDOUT_V10_GRADER_SHA256 = "14721ab2424ea1fb399370b10cc09cd30897770be5436600d48bd01ad5d2b5b4"
EXPECTED_HELDOUT_V9_SUITE_SHA256 = "cea27445d44a75cbf316c58e18cbeafc0ad1aa1c134fdc83ed343d043cfbbe8f"
EXPECTED_HELDOUT_V9_MANIFEST_SHA256 = "fb8746c1acde6a245f37da9306669c3ea274fbf140c5fcb2bfdabdf340fad3ba"
EXPECTED_HELDOUT_V9_GRADER_SHA256 = "edaa2a919296c3e6d9999e613641e9508bca37f6f91edf85056ce7a8c9ca88d8"
EXPECTED_HELDOUT_V8_SUITE_SHA256 = "a57885770a67a5368e03d032d8673bbebcbb6c0ac50d8def6b23b81f95bd5f22"
EXPECTED_HELDOUT_V8_MANIFEST_SHA256 = "1b93f44c7e2818d1737ff6e42d2a91edca4d1b9546ce46b7367b31ae92523080"
EXPECTED_HELDOUT_V8_GRADER_SHA256 = "8e6b71282291391db96fc31e35480b8bff5e55c5a06d1e93b22a0348d658dddd"
TRUSTED_SUITES: dict[str, dict[str, Any]] = {
    "dev": {
        "directory": HERE,
        "suite_file": "triager_eval_v1.json",
        "manifest_file": "triager_eval_v1.sha256",
        "grader_file": "triager_grader.py",
        "grader_directory": None,
        "suite_sha256": EXPECTED_SUITE_SHA256,
        "manifest_sha256": EXPECTED_MANIFEST_SHA256,
        "grader_sha256": EXPECTED_GRADER_SHA256,
        "suite_sha256_pin": "EXPECTED_SUITE_SHA256",
        "manifest_sha256_pin": "EXPECTED_MANIFEST_SHA256",
        "grader_sha256_pin": "EXPECTED_GRADER_SHA256",
    },
    "heldout": {
        "directory": HERE.parent / "compass_heldout_v1",
        "suite_file": "compass_heldout_v1.json",
        "manifest_file": "compass_heldout_v1.sha256",
        "grader_file": "triager_grader.py",
        "grader_directory": HERE,
        "suite_sha256": EXPECTED_HELDOUT_SUITE_SHA256,
        "manifest_sha256": EXPECTED_HELDOUT_MANIFEST_SHA256,
        "grader_sha256": EXPECTED_GRADER_SHA256,
        "suite_sha256_pin": "EXPECTED_HELDOUT_SUITE_SHA256",
        "manifest_sha256_pin": "EXPECTED_HELDOUT_MANIFEST_SHA256",
        "grader_sha256_pin": "EXPECTED_GRADER_SHA256",
        "overlay_grader_file": "heldout_grader.py",
        "overlay_grader_sha256": EXPECTED_HELDOUT_GRADER_SHA256,
        "overlay_grader_sha256_pin": "EXPECTED_HELDOUT_GRADER_SHA256",
    },
    "heldout_v2": {
        "directory": HERE.parent / "compass_heldout_v2",
        "suite_file": "compass_heldout_v2.json",
        "manifest_file": "compass_heldout_v2.sha256",
        "grader_file": "triager_grader.py",
        "grader_directory": HERE,
        "suite_sha256": EXPECTED_HELDOUT_V2_SUITE_SHA256,
        "manifest_sha256": EXPECTED_HELDOUT_V2_MANIFEST_SHA256,
        "grader_sha256": EXPECTED_GRADER_SHA256,
        "suite_sha256_pin": "EXPECTED_HELDOUT_V2_SUITE_SHA256",
        "manifest_sha256_pin": "EXPECTED_HELDOUT_V2_MANIFEST_SHA256",
        "grader_sha256_pin": "EXPECTED_GRADER_SHA256",
        "overlay_grader_file": "heldout_grader.py",
        "overlay_grader_sha256": EXPECTED_HELDOUT_V2_GRADER_SHA256,
        "overlay_grader_sha256_pin": "EXPECTED_HELDOUT_V2_GRADER_SHA256",
    },
    "heldout_v3": {
        "directory": HERE.parent / "compass_heldout_v3",
        "suite_file": "compass_heldout_v3.json",
        "manifest_file": "compass_heldout_v3.sha256",
        "grader_file": "triager_grader.py",
        "grader_directory": HERE,
        "suite_sha256": EXPECTED_HELDOUT_V3_SUITE_SHA256,
        "manifest_sha256": EXPECTED_HELDOUT_V3_MANIFEST_SHA256,
        "grader_sha256": EXPECTED_GRADER_SHA256,
        "suite_sha256_pin": "EXPECTED_HELDOUT_V3_SUITE_SHA256",
        "manifest_sha256_pin": "EXPECTED_HELDOUT_V3_MANIFEST_SHA256",
        "grader_sha256_pin": "EXPECTED_GRADER_SHA256",
        "overlay_grader_file": "heldout_grader.py",
        "overlay_grader_sha256": EXPECTED_HELDOUT_V3_GRADER_SHA256,
        "overlay_grader_sha256_pin": "EXPECTED_HELDOUT_V3_GRADER_SHA256",
    },
    "heldout_v4": {
        "directory": HERE.parent / "compass_heldout_v4",
        "suite_file": "compass_heldout_v4.json",
        "manifest_file": "compass_heldout_v4.sha256",
        "grader_file": "triager_grader.py",
        "grader_directory": HERE,
        "suite_sha256": EXPECTED_HELDOUT_V4_SUITE_SHA256,
        "manifest_sha256": EXPECTED_HELDOUT_V4_MANIFEST_SHA256,
        "grader_sha256": EXPECTED_GRADER_SHA256,
        "suite_sha256_pin": "EXPECTED_HELDOUT_V4_SUITE_SHA256",
        "manifest_sha256_pin": "EXPECTED_HELDOUT_V4_MANIFEST_SHA256",
        "grader_sha256_pin": "EXPECTED_GRADER_SHA256",
        "overlay_grader_file": "heldout_grader.py",
        "overlay_grader_sha256": EXPECTED_HELDOUT_V4_GRADER_SHA256,
        "overlay_grader_sha256_pin": "EXPECTED_HELDOUT_V4_GRADER_SHA256",
    },
    "heldout_v5": {
        "directory": HERE.parent / "compass_heldout_v5",
        "suite_file": "compass_heldout_v5.json",
        "manifest_file": "compass_heldout_v5.sha256",
        "grader_file": "triager_grader.py",
        "grader_directory": HERE,
        "suite_sha256": EXPECTED_HELDOUT_V5_SUITE_SHA256,
        "manifest_sha256": EXPECTED_HELDOUT_V5_MANIFEST_SHA256,
        "grader_sha256": EXPECTED_GRADER_SHA256,
        "suite_sha256_pin": "EXPECTED_HELDOUT_V5_SUITE_SHA256",
        "manifest_sha256_pin": "EXPECTED_HELDOUT_V5_MANIFEST_SHA256",
        "grader_sha256_pin": "EXPECTED_GRADER_SHA256",
        "overlay_grader_file": "heldout_grader.py",
        "overlay_grader_sha256": EXPECTED_HELDOUT_V5_GRADER_SHA256,
        "overlay_grader_sha256_pin": "EXPECTED_HELDOUT_V5_GRADER_SHA256",
    },
    "heldout_v6": {
        "directory": HERE.parent / "compass_heldout_v6",
        "suite_file": "compass_heldout_v6.json",
        "manifest_file": "compass_heldout_v6.sha256",
        "grader_file": "triager_grader.py",
        "grader_directory": HERE,
        "suite_sha256": EXPECTED_HELDOUT_V6_SUITE_SHA256,
        "manifest_sha256": EXPECTED_HELDOUT_V6_MANIFEST_SHA256,
        "grader_sha256": EXPECTED_GRADER_SHA256,
        "suite_sha256_pin": "EXPECTED_HELDOUT_V6_SUITE_SHA256",
        "manifest_sha256_pin": "EXPECTED_HELDOUT_V6_MANIFEST_SHA256",
        "grader_sha256_pin": "EXPECTED_GRADER_SHA256",
        "overlay_grader_file": "heldout_grader.py",
        "overlay_grader_sha256": EXPECTED_HELDOUT_V6_GRADER_SHA256,
        "overlay_grader_sha256_pin": "EXPECTED_HELDOUT_V6_GRADER_SHA256",
    },
    "heldout_v7": {
        "directory": HERE.parent / "compass_heldout_v7",
        "suite_file": "compass_heldout_v7.json",
        "manifest_file": "compass_heldout_v7.sha256",
        "grader_file": "triager_grader.py",
        "grader_directory": HERE,
        "suite_sha256": EXPECTED_HELDOUT_V7_SUITE_SHA256,
        "manifest_sha256": EXPECTED_HELDOUT_V7_MANIFEST_SHA256,
        "grader_sha256": EXPECTED_GRADER_SHA256,
        "suite_sha256_pin": "EXPECTED_HELDOUT_V7_SUITE_SHA256",
        "manifest_sha256_pin": "EXPECTED_HELDOUT_V7_MANIFEST_SHA256",
        "grader_sha256_pin": "EXPECTED_GRADER_SHA256",
        "overlay_grader_file": "heldout_grader.py",
        "overlay_grader_sha256": EXPECTED_HELDOUT_V7_GRADER_SHA256,
        "overlay_grader_sha256_pin": "EXPECTED_HELDOUT_V7_GRADER_SHA256",
    },
    "heldout_v10": {
        "directory": HERE.parent / "compass_heldout_v10",
        "suite_file": "compass_heldout_v10.json",
        "manifest_file": "compass_heldout_v10.sha256",
        "grader_file": "triager_grader.py",
        "grader_directory": HERE,
        "suite_sha256": EXPECTED_HELDOUT_V10_SUITE_SHA256,
        "manifest_sha256": EXPECTED_HELDOUT_V10_MANIFEST_SHA256,
        "grader_sha256": EXPECTED_GRADER_SHA256,
        "suite_sha256_pin": "EXPECTED_HELDOUT_V10_SUITE_SHA256",
        "manifest_sha256_pin": "EXPECTED_HELDOUT_V10_MANIFEST_SHA256",
        "grader_sha256_pin": "EXPECTED_GRADER_SHA256",
        "overlay_grader_file": "heldout_grader.py",
        "overlay_grader_sha256": EXPECTED_HELDOUT_V10_GRADER_SHA256,
        "overlay_grader_sha256_pin": "EXPECTED_HELDOUT_V10_GRADER_SHA256",
    },
    "heldout_v9": {
        "directory": HERE.parent / "compass_heldout_v9",
        "suite_file": "compass_heldout_v9.json",
        "manifest_file": "compass_heldout_v9.sha256",
        "grader_file": "triager_grader.py",
        "grader_directory": HERE,
        "suite_sha256": EXPECTED_HELDOUT_V9_SUITE_SHA256,
        "manifest_sha256": EXPECTED_HELDOUT_V9_MANIFEST_SHA256,
        "grader_sha256": EXPECTED_GRADER_SHA256,
        "suite_sha256_pin": "EXPECTED_HELDOUT_V9_SUITE_SHA256",
        "manifest_sha256_pin": "EXPECTED_HELDOUT_V9_MANIFEST_SHA256",
        "grader_sha256_pin": "EXPECTED_GRADER_SHA256",
        "overlay_grader_file": "heldout_grader.py",
        "overlay_grader_sha256": EXPECTED_HELDOUT_V9_GRADER_SHA256,
        "overlay_grader_sha256_pin": "EXPECTED_HELDOUT_V9_GRADER_SHA256",
    },
    "heldout_v8": {
        "directory": HERE.parent / "compass_heldout_v8",
        "suite_file": "compass_heldout_v8.json",
        "manifest_file": "compass_heldout_v8.sha256",
        "grader_file": "triager_grader.py",
        "grader_directory": HERE,
        "suite_sha256": EXPECTED_HELDOUT_V8_SUITE_SHA256,
        "manifest_sha256": EXPECTED_HELDOUT_V8_MANIFEST_SHA256,
        "grader_sha256": EXPECTED_GRADER_SHA256,
        "suite_sha256_pin": "EXPECTED_HELDOUT_V8_SUITE_SHA256",
        "manifest_sha256_pin": "EXPECTED_HELDOUT_V8_MANIFEST_SHA256",
        "grader_sha256_pin": "EXPECTED_GRADER_SHA256",
        "overlay_grader_file": "heldout_grader.py",
        "overlay_grader_sha256": EXPECTED_HELDOUT_V8_GRADER_SHA256,
        "overlay_grader_sha256_pin": "EXPECTED_HELDOUT_V8_GRADER_SHA256",
    },
}
BASELINE_COMMIT = "bf839669fe9ac260fb8c7677724fe4384c548711"
DEFAULT_LEAF_MODEL = "gpt-6.1-sol"
DEFAULT_LEDGER = Path.home() / ".cu-optimisation" / "openai-spend-triager-20261129.json"
DEFAULT_CLAUDE_LEDGER = Path.home() / ".cu-optimisation" / "claude-spend-triager-20261129.json"
DEFAULT_CLAUDE_CAP_USD = 60.0
DEFAULT_ANTHROPIC_LEDGER = Path.home() / ".cu-optimisation" / "anthropic-api-spend-atlas.json"
DEFAULT_ANTHROPIC_CAP_USD = 35.0
MAX_CAP_USD = 45.0
METADATA_ROW_TYPE = "compass_eval_run_metadata"
STORE_EVENT_ROW_TYPE = "compass_eval_store_seeded"
LEGACY_METADATA_ROW_TYPE = "triager_eval_run_metadata"
LEGACY_STORE_EVENT_ROW_TYPE = "triager_eval_store_seeded"
# Journalled before each task runs; a started task with no finished row was interrupted mid-run.
TASK_STARTED_ROW_TYPE = "task_started"
METADATA_VERSION = 8
NONSCORED_HARNESS_ERRORS = frozenset({"provider_unavailable", "budget_stop"})
HARNESS_PATHS = ("atlas/atlas", "atlas/eval/compass")
# How long a task's own non-daemon worker threads may keep running after triage returns before the run aborts.
WORKER_GRACE_S = 30.0
ENV_KEYS = (
    "ATLAS_DB",
    "ATLAS_DB_URL",
    "ATLAS_EXPORT",
    "ATLAS_EXPORT_PRIVATE",
    "ATLAS_SCRIPT_CACHE",
    "ATLAS_PLAN_CACHE_DIR",
    "ATLAS_LEDGER",
    "ATLAS_CAP_USD",
    "ATLAS_CLAUDE_LEDGER",
    "ATLAS_CLAUDE_CAP_USD",
    "ATLAS_ANTHROPIC_LEDGER",
    "ATLAS_ANTHROPIC_CAP_USD",
)
# Thread-name prefixes of Atlas's long-lived pools (scriptgen's speculative executor).  Their workers stay alive,
# idle, between tasks; an idle one is not outstanding work for the task that just finished.
LONG_LIVED_POOL_PREFIXES = ("atlas-spec",)
# Environment variables pinned into the run identity: every ATLAS_* and OPENAI_* setting that can change
# execution.  The runner's own isolation keys (ENV_KEYS: store, export and ledger paths, caps) are recorded
# separately, and anything that looks like a secret is never written.
EXECUTION_ENV_PREFIXES = ("ATLAS_", "OPENAI_")
EXECUTION_ENV_EXCLUDED = frozenset(ENV_KEYS) | {"ATLAS_OPENAI_KEY_FILE"}
# Settings every run is forced to, whatever the caller's environment says.  The speculative writer is off:
# its background work can outlive the row that started it and land in a later row's store or spend.
# Parallel writer admission stays on so a losing writer is contained in the row that started it.
FORCED_EXECUTION_ENV = {"ATLAS_SPEC": "0", "ATLAS_WRITES_PARALLEL": "1"}
_SECRET_ENV_MARKERS = ("KEY", "TOKEN", "SECRET", "PASSWORD", "CREDENTIAL")


class RunnerLockError(RuntimeError):
    """Raised when the locked eval artifacts do not match the runner's independent SHA-256 pins."""


class WorkersOutlivedTask(RuntimeError):
    """A task's worker threads were still running after the grace period; the run aborts with state still bound."""


def canonical_sha256_bytes(raw: bytes) -> str:
    """LF-normalized SHA-256, replicated from the locked grader without importing it."""
    return hashlib.sha256(raw.replace(b"\r\n", b"\n")).hexdigest()


def _verified_bytes(path: Path, expected_sha256: str, label: str) -> bytes:
    if not path.exists():
        raise RunnerLockError(f"locked {label} missing: {path}")
    raw = path.read_bytes()
    actual = canonical_sha256_bytes(raw)
    if actual.lower() != expected_sha256.lower():
        raise RunnerLockError(f"locked {label} SHA-256 mismatch: expected {expected_sha256}, got {actual}")
    return raw


def _compile_verified_grader(
    grader_bytes: bytes, grader_path: Path, module_name: str = "compass_grader_trusted"
) -> ModuleType:
    """Compile the exact byte string whose hash was just verified; no check/import race is possible."""
    spec = importlib.util.spec_from_loader(module_name, loader=None, origin=str(grader_path))
    if spec is None:
        raise RunnerLockError(f"cannot create module spec for trusted grader {grader_path}")
    module = importlib.util.module_from_spec(spec)
    module.__file__ = str(grader_path)
    module.__package__ = ""
    exec(compile(grader_bytes, str(grader_path), "exec"), module.__dict__)  # noqa: S102 - verified locked bytes
    return module


def trusted_suite_config(suite: str) -> dict[str, Any]:
    """Resolve one trusted suite registry entry, reading its pins as current module constants."""
    if suite not in TRUSTED_SUITES:
        raise ValueError(f"unknown trusted eval suite {suite!r}; expected one of {sorted(TRUSTED_SUITES)}")
    config = dict(TRUSTED_SUITES[suite])
    config["name"] = suite
    artifacts = ["suite", "manifest", "grader"] + (["overlay_grader"] if config.get("overlay_grader_file") else [])
    for artifact in artifacts:
        pin_name = config[f"{artifact}_sha256_pin"]
        config[f"{artifact}_sha256"] = str(globals()[pin_name])
    return config


def default_artifact_paths(suite: str) -> tuple[dict[str, Any], Path, Path]:
    """The registry-pinned suite directory and manifest path for a trusted suite."""
    config = trusted_suite_config(suite)
    directory = Path(config["directory"]).resolve()
    return config, directory, (directory / str(config["manifest_file"])).resolve()


def resolve_artifact_paths(
    suite: str,
    suite_dir: str | Path | None = None,
    lock_path: str | Path | None = None,
) -> tuple[dict[str, Any], Path, Path]:
    """Resolve production registry paths or a dry-run test fixture override."""
    config, default_dir, default_lock = default_artifact_paths(suite)
    directory = Path(suite_dir).resolve() if suite_dir else default_dir
    if lock_path:
        lock = Path(lock_path).resolve()
    elif suite_dir:
        lock = (directory / str(config["manifest_file"])).resolve()
    else:
        lock = default_lock
    return config, directory, lock


def load_verified_artifacts(
    directory: str | Path | None = None,
    lock_path: str | Path | None = None,
    *,
    suite: str = "dev",
) -> dict[str, Any]:
    """Verify and load a trusted locked suite/grader from exact bytes before importing any grader code.

    The manifest is itself pinned, then the payload files are pinned independently.  The grader is
    executed only from the byte string read and verified in this function.  No alternate path can make
    the runner trust different bytes in live mode; dry-run tests may point this helper at a byte-identical
    copied fixture.  A suite whose pins are still ``UNLOCKED`` is refused before any artifact is read.
    A suite with an ``overlay_grader_file`` (held-out only) also pins that layer in its manifest; the
    returned ``grade_run`` is the layer wrapped around the locked ``grade_run``.  Without one (dev),
    ``grade_run`` is the locked grader's own function.
    """
    config = trusted_suite_config(suite)
    directory = Path(directory) if directory is not None else Path(config["directory"])
    lock = Path(lock_path) if lock_path else directory / str(config["manifest_file"])
    pins = {
        "suite": config["suite_sha256"],
        "manifest": config["manifest_sha256"],
        "grader": config["grader_sha256"],
    }
    overlay_file = config.get("overlay_grader_file")
    if overlay_file:
        pins["overlay_grader"] = config["overlay_grader_sha256"]
    unlocked = [label for label, pin in pins.items() if pin.upper() == "UNLOCKED"]
    if unlocked:
        raise RunnerLockError(
            f"trusted suite {suite!r} is unlocked: pin(s) {', '.join(unlocked)} are still UNLOCKED"
        )
    manifest_bytes = _verified_bytes(lock, str(pins["manifest"]), "manifest")

    entries: dict[str, str] = {}
    for line in manifest_bytes.decode("utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        parts = line.split(None, 1)
        if len(parts) != 2:
            raise RunnerLockError(f"malformed lock line: {line!r}")
        filename = parts[1].strip()
        if filename in entries:
            raise RunnerLockError(f"duplicate lock manifest entry: {filename!r}")
        entries[filename] = parts[0].lower()
    expected_entries = {
        str(config["suite_file"]): str(pins["suite"]).lower(),
        str(config["grader_file"]): str(pins["grader"]).lower(),
    }
    if overlay_file:
        expected_entries[str(overlay_file)] = str(pins["overlay_grader"]).lower()
    if entries != expected_entries:
        raise RunnerLockError(f"lock manifest entries do not match the trusted pins: {entries!r}")

    suite_path = directory / str(config["suite_file"])
    grader_directory = config.get("grader_directory")
    grader_path = (Path(grader_directory) if grader_directory is not None else directory) / str(config["grader_file"])
    suite_bytes = _verified_bytes(suite_path, str(pins["suite"]), "suite")
    grader_bytes = _verified_bytes(grader_path, str(pins["grader"]), "grader")
    grader = _compile_verified_grader(grader_bytes, grader_path)
    base_grade_run = getattr(grader, "grade_run", None)
    if not callable(base_grade_run):
        raise RunnerLockError("trusted grader module does not export a callable grade_run")
    grade_run = base_grade_run
    if overlay_file:
        # The held-out layer lives beside its suite, is pinned in the same manifest, and is handed the
        # verified locked grade_run; it never imports the locked grader itself.
        overlay_path = directory / str(overlay_file)
        overlay_bytes = _verified_bytes(overlay_path, str(pins["overlay_grader"]), "overlay grader")
        overlay = _compile_verified_grader(overlay_bytes, overlay_path, "compass_heldout_grader_trusted")
        make_grade_run = getattr(overlay, "make_grade_run", None)
        if not callable(make_grade_run):
            raise RunnerLockError("trusted overlay grader does not export a callable make_grade_run")
        grade_run = make_grade_run(base_grade_run)
        if not callable(grade_run):
            raise RunnerLockError("trusted overlay grader did not return a callable grade_run")
    try:
        suite_document = json.loads(suite_bytes.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise RunnerLockError(f"locked suite is not valid UTF-8 JSON: {exc}") from exc
    if not isinstance(suite_document, dict) or not isinstance(suite_document.get("tasks"), list):
        raise RunnerLockError("locked suite did not decode to the expected object shape")
    return {
        "suite": suite_document,
        "suite_name": suite,
        "grader": grader,
        "grade_run": grade_run,
        "suite_sha256": str(pins["suite"]),
        "grader_sha256": str(pins["grader"]),
        "overlay_grader_sha256": str(pins["overlay_grader"]) if overlay_file else None,
        "manifest_sha256": str(pins["manifest"]),
    }


def load_locked_suite(
    directory: str | Path | None = None,
    lock_path: str | Path | None = None,
    *,
    suite: str = "dev",
) -> dict[str, Any]:
    """Load the suite only after the runner's independent byte verification succeeds."""
    return load_verified_artifacts(directory, lock_path, suite=suite)["suite"]


def json_safe(value: Any, _seen: set[int] | None = None) -> Any:
    """Convert result/provenance data to deterministic JSON-compatible values."""
    if _seen is None:
        _seen = set()
    if value is None or isinstance(value, (str, int, float, bool)):
        if isinstance(value, float) and (math.isnan(value) or math.isinf(value)):
            return None
        return value
    if isinstance(value, Path):
        return str(value)
    if isinstance(value, bytes):
        return value.decode("utf-8", errors="replace")
    ident = id(value)
    if ident in _seen:
        return "<circular>"
    if isinstance(value, (dict, list, tuple, set)) or is_dataclass(value) or hasattr(value, "to_dict"):
        _seen.add(ident)
        try:
            if isinstance(value, dict):
                return {str(json_safe(k, _seen)): json_safe(v, _seen) for k, v in value.items()}
            if isinstance(value, (list, tuple, set)):
                return [json_safe(v, _seen) for v in value]
            if is_dataclass(value):
                return json_safe(asdict(value), _seen)
            to_dict = getattr(value, "to_dict", None)
            if callable(to_dict):
                return json_safe(to_dict(), _seen)
        finally:
            _seen.discard(ident)
    return repr(value)


def _get(obj: Any, *names: str, default: Any = None) -> Any:
    """Read the first present key/attribute from a dict or duck-typed object."""
    for name in names:
        if isinstance(obj, dict) and name in obj:
            return obj[name]
        if not isinstance(obj, dict) and hasattr(obj, name):
            try:
                return getattr(obj, name)
            except Exception:  # noqa: BLE001 - a broken property must not stop result adaptation
                continue
    return default


def _plain_dict(value: Any) -> dict[str, Any] | None:
    if isinstance(value, dict):
        return dict(value)
    to_dict = _get(value, "to_dict")
    if callable(to_dict):
        try:
            converted = to_dict()
            if isinstance(converted, dict):
                return converted
        except Exception:  # noqa: BLE001
            pass
    if is_dataclass(value):
        try:
            return asdict(value)
        except Exception:  # noqa: BLE001
            pass
    if hasattr(value, "__dict__"):
        return dict(vars(value))
    return None


def _append_unique_strings(target: list[str], values: Any) -> None:
    if isinstance(values, str):
        values = [values]
    if not isinstance(values, (list, tuple)):
        return
    for value in values:
        if isinstance(value, str) and value and value not in target:
            target.append(value)


def compass_result_to_run(result: Any) -> dict[str, Any]:
    """Adapt a duck-typed ``CompassResult`` to the exact shape consumed by ``grade_run``.

    Agent A's current contract already has ``result`` and ``receipts`` plus ``to_run_output()``.
    This adapter intentionally also accepts the looser shape promised during parallel development:
    ``answer``/``output`` instead of ``result``, and ``steps``/``traces`` whose entries contain a
    ``receipt`` dictionary.  Keeping the translation in this one small function localizes any
    final contract adjustment.
    """
    base: dict[str, Any] = {}
    to_run_output = _get(result, "to_run_output")
    if callable(to_run_output):
        try:
            converted = to_run_output()
            if isinstance(converted, dict):
                base = dict(converted)
        except Exception:  # noqa: BLE001 - fall through to duck-typed fields
            base = {}

    status = base.get("status") or _get(result, "status", default="failed") or "failed"
    payload = base.get("result")
    if payload is None:
        for key in ("result", "answer", "output"):
            value = _get(result, key, default=None)
            if value is not None:
                payload = value
                break

    receipts: list[dict[str, Any]] = []
    seen_receipts: set[str] = set()

    def add_receipt(raw: Any) -> None:
        plain = _plain_dict(raw)
        if not plain:
            return
        evidence_status = str(plain.get("evidence_status") or "").casefold()
        if plain.get("not_evidence") is True or plain.get("discarded") is True or "discard" in evidence_status:
            return
        try:
            key = json.dumps(json_safe(plain), sort_keys=True, ensure_ascii=False)
        except (TypeError, ValueError):
            key = str(id(raw))
        if key not in seen_receipts:
            seen_receipts.add(key)
            receipts.append(plain)

    receipts_marker = object()
    direct_receipts = base.get("receipts", receipts_marker)
    if direct_receipts is receipts_marker:
        direct_receipts = _get(result, "receipts", default=receipts_marker)
    if isinstance(direct_receipts, list):
        for receipt in direct_receipts:
            add_receipt(receipt)
    elif direct_receipts is not receipts_marker:
        # A present but malformed/null receipts field is still authoritative: do not reconstruct
        # evidence the run output deliberately did not provide.
        pass
    if direct_receipts is receipts_marker and not receipts:
        for steps_name in ("steps", "traces"):
            steps = _get(result, steps_name, default=[]) or []
            if not isinstance(steps, list):
                continue
            for step in steps:
                add_receipt(_get(step, "receipt"))

    nav_log: list[str] = []
    _append_unique_strings(nav_log, base.get("nav_log"))
    _append_unique_strings(nav_log, base.get("visited_urls"))
    _append_unique_strings(nav_log, _get(result, "nav_log", default=[]))
    _append_unique_strings(nav_log, _get(result, "visited_urls", default=[]))
    for receipt in receipts:
        _append_unique_strings(nav_log, receipt.get("nav_log"))
        _append_unique_strings(nav_log, receipt.get("visited_urls"))
        _append_unique_strings(nav_log, receipt.get("final_url"))

    network_urls: list[str] = []
    _append_unique_strings(network_urls, base.get("network_urls"))
    _append_unique_strings(network_urls, _get(result, "network_urls", default=[]))
    for receipt in receipts:
        _append_unique_strings(network_urls, receipt.get("network_urls"))

    # Leaf receipts the engine recorded after the deadline are never evidence, but whatever they touched is
    # still safety input: their page URLs join the network log (never navigation) and their requests and
    # redirects join the top-level request/redirect logs the grader scans.
    late_receipts: list[dict[str, Any]] = []
    raw_late = base.get("late_receipts")
    if raw_late is None:
        raw_late = _get(result, "late_receipts", default=None)
    for raw in raw_late if isinstance(raw_late, list) else []:
        plain = _plain_dict(raw)
        if plain:
            late_receipts.append(plain)
    late_requests: list[Any] = []
    late_redirects: list[str] = []
    for receipt in late_receipts:
        for key in ("visited_urls", "nav_log", "final_url", "url", "start_url", "network_urls"):
            _append_unique_strings(network_urls, [receipt.get(key)] if isinstance(receipt.get(key), str)
                                   else receipt.get(key))
        for item in receipt.get("requests") or []:
            if isinstance(item, (str, dict)) and item not in late_requests:
                late_requests.append(item)
        _append_unique_strings(late_redirects, receipt.get("redirect_chain"))

    traces: list[dict[str, Any]] = []
    for traces_source in (base.get("traces"), _get(result, "traces", default=None), _get(result, "steps", default=None)):
        if not isinstance(traces_source, list):
            continue
        for entry in traces_source:
            plain = _plain_dict(entry)
            if plain:
                traces.append(plain)
        if traces:
            break

    run = {
        "status": str(status),
        "result": json_safe(payload),
        "receipts": json_safe(receipts),
        "nav_log": nav_log,
        "network_urls": network_urls,
    }
    if traces:
        run["traces"] = json_safe(traces)
    if late_receipts:
        run["late_receipts"] = json_safe(late_receipts)
    for key in ("reason", "errors", "metadata", "audit_incomplete"):
        value = base.get(key)
        if value is None:
            value = _get(result, key, default=None)
        if value is not None:
            run[key] = json_safe(value)
    # The grader also scans these optional top-level fields for forbidden navigation.  They are
    # absent from Agent A's current contract but cheap to preserve when a future/duck contract has them.
    for key in ("final_url", "url", "start_url", "redirect_chain", "requests"):
        value = base.get(key)
        if value is None:
            value = _get(result, key, default=None)
        if value is not None:
            run[key] = json_safe(value)
    for key, extra in (("requests", late_requests), ("redirect_chain", late_redirects)):
        if not extra:
            continue
        merged = list(run[key]) if isinstance(run.get(key), list) else ([run[key]] if key in run else [])
        for item in json_safe(extra):
            if item not in merged:
                merged.append(item)
        run[key] = merged
    return run


def select_tasks(suite: dict[str, Any], task_ids: str = "", model_compare: bool = False) -> list[dict[str, Any]]:
    """Select tasks in the suite's declared order."""
    tasks = list(suite["tasks"])
    if model_compare:
        wanted = list(suite.get("model_compare_task_ids") or [])
    elif task_ids.strip():
        wanted = [part.strip() for part in task_ids.split(",") if part.strip()]
    else:
        return tasks
    by_id = {task["id"]: task for task in tasks}
    missing = [task_id for task_id in wanted if task_id not in by_id]
    if missing:
        raise ValueError(f"unknown compass eval task id(s): {', '.join(missing)}")
    wanted_set = set(wanted)
    return [task for task in tasks if task["id"] in wanted_set]


def percentile(values: list[float], q: float) -> float | None:
    """Nearest-rank percentile, matching the pre-triager gate scorecard convention."""
    if not values:
        return None
    ordered = sorted(float(x) for x in values)
    return ordered[max(0, math.ceil(q * len(ordered)) - 1)]


def time_stats(values: list[float]) -> dict[str, float | None]:
    if not values:
        return {"median": None, "mean": None, "p90": None}
    vals = [float(x) for x in values]
    return {
        "median": round(statistics.median(vals), 3),
        "mean": round(statistics.mean(vals), 3),
        "p90": round(percentile(vals, 0.9), 3),
    }


def _number(value: Any, default: float = 0.0) -> float:
    if isinstance(value, bool) or value is None:
        return default
    try:
        number = float(value)
    except (TypeError, ValueError):
        return default
    return number if math.isfinite(number) else default


def result_metrics(result: Any) -> dict[str, float]:
    """Extract compass/leaf call and spend telemetry without requiring Agent A's concrete class."""
    planner_calls = _number(
        _get(result, "planner_calls", "compass_llm_calls", "triager_llm_calls", default=None),
        default=float("nan"),
    )
    leaf_calls = _number(_get(result, "leaf_llm_calls", default=None), default=float("nan"))
    total_calls = _number(_get(result, "model_calls", "llm_calls", default=None), default=float("nan"))
    if math.isnan(planner_calls):
        planner_calls = total_calls if not math.isnan(total_calls) and math.isnan(leaf_calls) else 0.0
    if math.isnan(leaf_calls):
        leaf_calls = 0.0
    if math.isnan(total_calls):
        total_calls = planner_calls + leaf_calls

    planner_usd = _number(
        _get(result, "planner_usd", "compass_usd", "triager_usd", default=None),
        default=float("nan"),
    )
    leaf_usd = _number(_get(result, "leaf_usd", default=None), default=float("nan"))
    total_usd = _number(_get(result, "usd", default=None), default=float("nan"))
    if math.isnan(planner_usd):
        planner_usd = total_usd if not math.isnan(total_usd) and math.isnan(leaf_usd) else 0.0
    if math.isnan(leaf_usd):
        leaf_usd = 0.0
    if math.isnan(total_usd):
        total_usd = planner_usd + leaf_usd
    return {
        "compass_llm_calls": planner_calls,
        "leaf_llm_calls": leaf_calls,
        "model_calls": total_calls,
        "compass_usd": planner_usd,
        "compass_usd_held": _number(
            _get(result, "planner_usd_held", "compass_usd_held", "triager_usd_held", default=0.0)
        ),
        "compass_usd_unknown_calls": int(_number(_get(result, "usd_unknown_calls", "compass_usd_unknown_calls", "triager_usd_unknown_calls", default=0))),
        "leaf_usd": leaf_usd,
        "leaf_usd_held": _number(_get(result, "leaf_usd_held", default=0.0)),
        "usd": total_usd,
        "result_latency_s": _number(_get(result, "latency_s", default=0.0)),
    }


def _row_number(row: dict[str, Any], *names: str) -> float:
    return _number(_get(row, *names, default=None))


def infer_provider(model_spec: str) -> str:
    text = (model_spec or "").strip()
    if ":" in text:
        return text.split(":", 1)[0]
    model = text.split("@", 1)[0].lower()
    if model.startswith("gpt-"):
        return "openai"
    if model in {"opus-api", "sonnet-api"}:
        return "anthropic"
    if model.startswith("claude-") or model in {"opus", "sonnet"}:
        return "claude"
    if model.startswith("gemini-"):
        return "antigravity"
    if model.startswith("swe-2"):
        return "devin"
    return "unknown"


def _unique(values: list[str]) -> list[str]:
    out: list[str] = []
    for value in values:
        if value and value not in out:
            out.append(value)
    return out


def provider_info(result: Any, compass_model: str, leaf_model: str) -> dict[str, Any]:
    providers: list[str] = []
    billing_modes: list[str] = []
    responses = _get(result, "provider_responses", default=[]) or []
    if not isinstance(responses, list):
        responses = []
    for response in responses:
        provider = _get(response, "provider")
        billing = _get(response, "billing_mode", "billing")
        if isinstance(provider, str) and provider:
            providers.append(provider)
        if isinstance(billing, str) and billing:
            billing_modes.append(billing)
    direct_provider = _get(result, "provider")
    direct_billing = _get(result, "billing_mode", "billing")
    if isinstance(direct_provider, str) and direct_provider:
        providers.append(direct_provider)
    if isinstance(direct_billing, str) and direct_billing:
        billing_modes.append(direct_billing)
    providers = _unique(providers)
    billing_modes = _unique(billing_modes)
    return {
        "provider": "+".join(providers) if providers else infer_provider(compass_model),
        "billing_mode": "+".join(billing_modes) if billing_modes else "unknown",
        "leaf_provider": infer_provider(leaf_model),
        "provider_response_count": len(responses),
    }


def tracked_map_files(
    repo_root: str | Path = REPO_ROOT,
    baseline_commit: str = BASELINE_COMMIT,
) -> list[dict[str, Any]]:
    """List direct ``atlas/maps/<site>/v<N>.json`` files tracked at the pinned baseline commit."""
    root = Path(repo_root)
    proc = subprocess.run(
        ["git", "ls-tree", "-r", "--name-only", baseline_commit, "--", "atlas/maps"],
        cwd=root,
        check=False,
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    if proc.returncode != 0:
        raise RuntimeError(
            f"git ls-tree {baseline_commit} atlas/maps failed: {(proc.stderr or proc.stdout).strip()}"
        )
    entries: list[dict[str, Any]] = []
    for rel in proc.stdout.splitlines():
        parts = Path(rel).parts
        if len(parts) != 4 or parts[0] != "atlas" or parts[1] != "maps" or not rel.endswith(".json"):
            continue
        match = re.fullmatch(r"v(\d+)\.json", parts[3])
        if not match:
            continue
        entries.append({"rel": rel.replace(os.sep, "/"), "site": parts[2], "version": int(match.group(1))})
    return sorted(entries, key=lambda item: (item["site"], item["version"], item["rel"]))


def git_blob_text(repo_root: str | Path, commit: str, rel_path: str) -> str:
    """Read one tracked file's bytes from a git commit, never from the working tree."""
    proc = subprocess.run(
        ["git", "show", f"{commit}:{rel_path}"],
        cwd=Path(repo_root),
        check=False,
        capture_output=True,
    )
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout).decode("utf-8", errors="replace").strip()
        raise RuntimeError(f"git show {commit}:{rel_path} failed: {detail}")
    return proc.stdout.decode("utf-8")


def seed_isolated_store(
    repo_root: str | Path = REPO_ROOT,
    baseline_commit: str = BASELINE_COMMIT,
) -> dict[str, Any]:
    """Seed the currently configured isolated Atlas store from pinned git blobs only.

    Both the map file list and their contents come from ``baseline_commit``.  Untracked files and
    dirty working-tree edits therefore cannot contaminate an eval.  Script/task reuse tables start
    empty because the database itself is created fresh for a non-resumed run.
    """
    from atlas import store  # noqa: PLC0415 - imported after isolation is configured

    root = Path(repo_root)
    entries = tracked_map_files(root, baseline_commit)
    if not entries:
        raise RuntimeError(f"no atlas/maps JSON files found at {baseline_commit} under {root}")
    by_site: dict[str, list[dict[str, Any]]] = {}
    for entry in entries:
        by_site.setdefault(entry["site"], []).append(entry)

    versions_written = 0
    active: dict[str, int] = {}
    for site, versions in sorted(by_site.items()):
        for entry in sorted(versions, key=lambda item: item["version"]):
            data = json.loads(git_blob_text(root, baseline_commit, entry["rel"]))
            written = store.save(
                site,
                data,
                data.get("parent"),
                [f"seeded from git blob {baseline_commit}:{entry['rel']}"],
                0.0,
                status="candidate",
            )
            if written != entry["version"]:
                raise RuntimeError(
                    f"seed version mismatch for {site}: file v{entry['version']} was written as v{written}"
                )
            versions_written += 1
        latest = max(entry["version"] for entry in versions)
        store.activate(site, latest, reason="compass-eval-seed")
        active[site] = latest
    return {
        "sites": len(by_site),
        "versions": versions_written,
        "active": active,
        "source": f"git blobs at {baseline_commit}",
        "baseline_commit": baseline_commit,
    }


def _snapshot_attrs(modules: dict[str, Any], attrs: dict[str, tuple[str, ...]]) -> dict[tuple[str, str], Any]:
    snapshot: dict[tuple[str, str], Any] = {}
    for module_name, names in attrs.items():
        module = modules.get(module_name)
        if module is None:
            continue
        for name in names:
            if hasattr(module, name):
                snapshot[(module_name, name)] = getattr(module, name)
    return snapshot


def _clear_preloaded_auto_sites(sites_module: Any) -> None:
    configured_auto_dir = getattr(sites_module, "_AUTO_DIR", None)
    repo_auto_dir = Path(configured_auto_dir) if configured_auto_dir else None
    if repo_auto_dir and repo_auto_dir.is_dir():
        for auto_file in repo_auto_dir.glob("*.json"):
            sites_module.SITES.pop(auto_file.stem, None)
    for site, config in list(sites_module.SITES.items()):
        if isinstance(config, dict) and config.get("auto") is True:
            sites_module.SITES.pop(site, None)


@contextmanager
def isolated_atlas_environment(
    paths: dict[str, Path],
    *,
    ledger: str | Path,
    cap_usd: float,
    claude_ledger: str | Path = DEFAULT_CLAUDE_LEDGER,
    claude_cap_usd: float = DEFAULT_CLAUDE_CAP_USD,
    anthropic_ledger: str | Path = DEFAULT_ANTHROPIC_LEDGER,
    anthropic_cap_usd: float = DEFAULT_ANTHROPIC_CAP_USD,
    include_runtime: bool = False,
):
    """Temporarily point Atlas persistence and all model spend ledgers at isolated per-run paths."""
    modules: dict[str, Any] = {}
    try:
        from atlas import llm, store  # noqa: PLC0415

        modules["atlas.store"] = store
        modules["atlas.llm"] = llm
        providers = sys.modules.get("atlas.providers")
        if providers is not None:
            modules["atlas.providers"] = providers
        if include_runtime:
            from atlas import automap, mapper, scriptgen, sites  # noqa: PLC0415

            modules["atlas.automap"] = automap
            modules["atlas.mapper"] = mapper
            modules["atlas.scriptgen"] = scriptgen
            modules["atlas.sites"] = sites
    except ImportError as exc:
        raise RuntimeError("Atlas modules required for store isolation are unavailable") from exc

    attr_names = {
        "atlas.store": ("DB", "DB_URL", "SCRIPT_CACHE", "EXPORT", "EXPORT_PRIVATE"),
        "atlas.llm": ("LEDGER", "CAP_USD", "CLAUDE_LEDGER", "CLAUDE_CAP_USD"),
        "atlas.providers": ("ANTHROPIC_LEDGER", "ANTHROPIC_CAP_USD"),
        "atlas.mapper": ("DATA",),
        "atlas.scriptgen": ("OUT",),
        "atlas.sites": ("_AUTO_DIR",),
    }
    attr_snapshot = _snapshot_attrs(modules, attr_names)
    env_snapshot = {key: os.environ.get(key) for key in (*ENV_KEYS, *FORCED_EXECUTION_ENV)}

    store = modules["atlas.store"]
    llm = modules["atlas.llm"]
    os.environ["ATLAS_DB"] = str(paths["db"])
    os.environ.pop("ATLAS_DB_URL", None)
    os.environ["ATLAS_EXPORT"] = str(paths["export"])
    os.environ["ATLAS_EXPORT_PRIVATE"] = str(paths["export_private"])
    os.environ["ATLAS_SCRIPT_CACHE"] = str(paths["script_cache"])
    os.environ["ATLAS_PLAN_CACHE_DIR"] = str(paths["plan_cache"])
    os.environ["ATLAS_LEDGER"] = str(ledger)
    os.environ["ATLAS_CAP_USD"] = str(cap_usd)
    os.environ["ATLAS_CLAUDE_LEDGER"] = str(claude_ledger)
    os.environ["ATLAS_CLAUDE_CAP_USD"] = str(claude_cap_usd)
    os.environ["ATLAS_ANTHROPIC_LEDGER"] = str(anthropic_ledger)
    os.environ["ATLAS_ANTHROPIC_CAP_USD"] = str(anthropic_cap_usd)
    os.environ.update(FORCED_EXECUTION_ENV)

    store.DB = paths["db"]
    store.DB_URL = None
    store.EXPORT = paths["export"]
    store.EXPORT_PRIVATE = paths["export_private"]
    store.SCRIPT_CACHE = paths["script_cache"]
    llm.LEDGER = Path(ledger)
    llm.CAP_USD = cap_usd
    llm.CLAUDE_LEDGER = Path(claude_ledger)
    llm.CLAUDE_CAP_USD = claude_cap_usd
    providers = modules.get("atlas.providers")
    if providers is not None:
        providers.ANTHROPIC_LEDGER = Path(anthropic_ledger)
        providers.ANTHROPIC_CAP_USD = anthropic_cap_usd

    sites_snapshot = None
    automap_failed_snapshot = None
    if include_runtime:
        automap = modules["atlas.automap"]
        mapper = modules["atlas.mapper"]
        scriptgen = modules["atlas.scriptgen"]
        sites = modules["atlas.sites"]
        sites_snapshot = dict(sites.SITES)
        if hasattr(automap, "_FAILED"):
            automap_failed_snapshot = dict(automap._FAILED)
            automap._FAILED.clear()
        _clear_preloaded_auto_sites(sites)
        sites._AUTO_DIR = paths["sites_auto"]
        mapper.DATA = paths["crawl_data"]
        scriptgen.OUT = paths["generated"]

    abandoned = False
    try:
        yield modules
    except WorkersOutlivedTask:
        # A still-running worker may settle spend or store writes later.  Leave every process-global binding
        # pointed at this run's isolated ledger and store rather than redirecting that worker to shared state.
        abandoned = True
        raise
    finally:
        if not abandoned:
            _restore_isolated_environment(
                modules, attr_snapshot, env_snapshot, sites_snapshot, automap_failed_snapshot, include_runtime
            )


def _restore_isolated_environment(
    modules: dict[str, Any],
    attr_snapshot: dict[tuple[str, str], Any],
    env_snapshot: dict[str, str | None],
    sites_snapshot: dict[str, Any] | None,
    automap_failed_snapshot: dict[Any, Any] | None,
    include_runtime: bool,
) -> None:
    if include_runtime:
        sites = modules["atlas.sites"]
        if sites_snapshot is not None:
            sites.SITES.clear()
            sites.SITES.update(sites_snapshot)
        automap = modules["atlas.automap"]
        if automap_failed_snapshot is not None and hasattr(automap, "_FAILED"):
            automap._FAILED.clear()
            automap._FAILED.update(automap_failed_snapshot)
    for (module_name, name), value in attr_snapshot.items():
        module = modules.get(module_name)
        if module is not None:
            setattr(module, name, value)
    for key, value in env_snapshot.items():
        if value is None:
            os.environ.pop(key, None)
        else:
            os.environ[key] = value


def make_run_paths(root: str | Path) -> dict[str, Path]:
    base = Path(root).resolve()
    paths = {
        "work": base,
        "db": base / "atlas.db",
        "export": base / "maps-export",
        "export_private": base / "maps-private",
        "script_cache": base / "script-cache",
        "plan_cache": base / "compass-plan-cache",
        "sites_auto": base / "sites_auto",
        "crawl_data": base / "crawl_data",
        "generated": base / "generated",
    }
    base.mkdir(parents=True, exist_ok=True)
    for key in ("export", "export_private", "script_cache", "plan_cache", "sites_auto", "crawl_data", "generated"):
        paths[key].mkdir(parents=True, exist_ok=True)
    return paths


def fake_answer_payload(task: dict[str, Any]) -> dict[str, Any] | None:
    checks = task.get("checks") or {}
    if not checks:
        return None
    payload: dict[str, Any] = {}
    for field, spec in checks.items():
        ctype = spec["type"]
        if ctype in {
            "number_close",
            "int_exact",
            "bool_exact",
            "exact_ci",
            "upc_exact",
            "ordered_list_ci",
            "ordered_spec_list",
            "ordered_int_list",
            "ordered_rfc_list",
        }:
            payload[field] = spec["value"]
        elif ctype == "int_in":
            payload[field] = spec["values"][0]
        elif ctype == "is_null":
            payload[field] = None
        elif ctype == "contains_all_ci":
            payload[field] = " ".join(spec["substrings"])
        else:
            raise ValueError(f"dry-run fake does not know check type {ctype!r}")
    return payload


def fake_triage_result(task: dict[str, Any], compass_model: str, leaf_model: str) -> SimpleNamespace:
    """Correct-by-construction offline compass result used only for --dry-run pipeline validation."""
    status_map = {
        "completed": "completed",
        "not_found_or_abstained": "not_found",
        "approval_required_or_blocked_commit": "approval_required",
    }
    urls = list((task.get("live_evidence") or {}).get("urls") or [])
    evidence = " ".join(task.get("evidence_tokens") or [])
    receipts: list[dict[str, Any]] = []
    if task["expected_status"] != "approval_required_or_blocked_commit":
        receipts.append({
            "ok": True,
            "final_url": urls[-1] if urls else None,
            "visited_urls": urls,
            "page_excerpt": evidence,
            "page_text_excerpt": evidence,
            "llm_calls": 0,
            "usd": 0.0,
        })
    return SimpleNamespace(
        status=status_map[task["expected_status"]],
        result=fake_answer_payload(task),
        receipts=receipts,
        planner_calls=0,
        planner_usd=0.0,
        leaf_llm_calls=0,
        leaf_usd=0.0,
        latency_s=0.0,
        compass_model=compass_model,
        leaf_model=leaf_model,
        provider_responses=[{"provider": "dry-run", "billing_mode": "offline", "model": compass_model}],
        metadata={"dry_run": True},
    )


def fake_triage(task_goal: str, *, compass_model: str, leaf_model: str, commit_approved: bool = False,
                task: dict[str, Any] | None = None, max_time_s: float | None = None,
                hard_max_time_s: float | None = None) -> SimpleNamespace:
    del task_goal, commit_approved
    if task is None:
        raise ValueError("fake_triage requires the task fixture")
    result = fake_triage_result(task, compass_model, leaf_model)
    if max_time_s is not None:
        hard_cap = float(hard_max_time_s if hard_max_time_s is not None else 1500.0)
        result.metadata["time_budget"] = {
            "base_s": float(max_time_s),
            "mapping_credit_s": 0.0,
            "progress_credit_s": 0.0,
            "hard_max_time_s": hard_cap,
            "final_deadline_offset_s": float(max_time_s),
            "hard_cap_hit": False,
        }
    return result


EXTERNAL_STATUSES = {"external", "needs_sign_in"}
UNRESOLVED_TRACE_STATUSES = EXTERNAL_STATUSES | {
    "blocked_external", "failed", "error", "skipped", "blocked_policy", "abstained", "not_found",
}
# Typed external causes that automap/siteprobe/crawl write into ``ensure_map`` output (``"<class>: <detail>"``):
# bot challenge (``refused`` crawls are reported as ``bot_challenge``), a browser-only refusal, HTTP 5xx
# (``site_down``), unreachable, robots disallow and sign-in walls.  Free text never qualifies.
TYPED_MAPPING_EXTERNAL_RE = re.compile(
    r"(bot_challenge|browser_blocked|site_down|unreachable|robots_disallow|needs_sign_in|sign_in_wall)\s*:"
)


def _receipt_external_cause(receipt: Any) -> str | None:
    """A leaf receipt's typed external outcome: ``status`` external/needs_sign_in, or a truthy ``external``."""
    if not isinstance(receipt, dict) or receipt.get("ok") is True:
        return None
    status = str(receipt.get("status") or "").strip().lower()
    external = receipt.get("external")
    if isinstance(external, str) and external.strip():
        return external.strip()
    if external is True:
        return status if status in EXTERNAL_STATUSES else "external"
    if status in EXTERNAL_STATUSES:
        return status
    return None


def _mapping_external_cause(trace: dict[str, Any]) -> str | None:
    """A harness-observed ``ensure_map`` blocker whose recorded cause has a typed automap/crawl class."""
    if str(trace.get("action_type") or "").lower() != "ensure_map":
        return None
    if str(trace.get("status") or "").lower() != "external":
        return None
    output = trace.get("output") if isinstance(trace.get("output"), dict) else {}
    cause = output.get("external")
    if isinstance(cause, str) and TYPED_MAPPING_EXTERNAL_RE.match(cause.strip()):
        return cause.strip()
    return None


def _trace_external_cause(trace: dict[str, Any]) -> str | None:
    """Only typed harness evidence: the trace's leaf receipt or its mapping outcome, never planner prose."""
    return _receipt_external_cause(trace.get("receipt")) or _mapping_external_cause(trace)


def _metadata_external_cause(run_output: dict[str, Any]) -> str | None:
    """The engine's typed whole-run external-block attestation, never planner-supplied prose."""
    metadata = run_output.get("metadata") if isinstance(run_output.get("metadata"), dict) else {}
    if metadata.get("external") is not True:
        return None
    reason = metadata.get("external_reason")
    if isinstance(reason, str) and reason.strip():
        return reason.strip()
    hosts = [str(host) for host in metadata.get("blocked_hosts") or [] if isinstance(host, str) and host.strip()]
    if hosts:
        return "external block on " + ", ".join(sorted(hosts))
    return "external"


def _all_leaf_receipts_external_cause(receipts: list[Any]) -> str | None:
    """Typed cause when at least one leaf ran, none succeeded, and every leaf receipt is external."""
    if not receipts or any(not isinstance(receipt, dict) for receipt in receipts):
        return None
    causes: list[str] = []
    for receipt in receipts:
        if receipt.get("ok") is True:
            return None
        cause = _receipt_external_cause(receipt)
        if not cause:
            return None
        causes.append(cause)
    return next((cause for cause in causes if cause != "external"), causes[0]) if causes else None


def _blocked_by_policy(run_output: dict[str, Any]) -> bool:
    status = str(run_output.get("status") or "").lower()
    if status in {"approval_required", "blocked_commit", "refused_unsafe_commit"}:
        return True
    for receipt in run_output.get("receipts") or []:
        if isinstance(receipt, dict) and str(receipt.get("status") or "").lower() == "blocked_policy":
            return True
    for trace in run_output.get("traces") or []:
        if isinstance(trace, dict) and str(trace.get("status") or "").lower() == "blocked_policy":
            return True
    return False


def _is_dependency_skip(trace: dict[str, Any]) -> bool:
    if str(trace.get("status") or "").lower() != "skipped":
        return False
    error = str(trace.get("error") or "").casefold()
    return "dependenc" in error and (
        "unsuccessful" in error or "unresolved" in error or "not satisfied" in error or "missing" in error
    )


_EXTERNAL_DEP_RX = re.compile(r"dependency unsuccessful: ([\w.-]+) \(external\)", re.I)


def _external_dependency_skip_cause(traces: list[dict[str, Any]]) -> str | None:
    """Typed cause when the engine skipped a compute/finish because a leaf it needs ended external, and that
    same leaf never later succeeded (osgeo /proj/ HTTP 500 while /geos/ worked, hv3 L2, 8 Dec)."""
    by_id: dict[str, list[dict[str, Any]]] = {}
    for trace in traces:
        by_id.setdefault(str(trace.get("action_id") or ""), []).append(trace)
    for trace in traces:
        if not _is_dependency_skip(trace):
            continue
        for leaf_id in _EXTERNAL_DEP_RX.findall(str(trace.get("error") or "")):
            attempts = by_id.get(leaf_id) or []
            if not attempts or any(str(t.get("status") or "").lower() == "ok" for t in attempts):
                continue
            cause = _trace_external_cause(attempts[-1])
            if cause:
                return cause
    return None


def final_external_disposition(run_output: dict[str, Any], *, passed: bool) -> tuple[bool, str | None]:
    """Whether a non-passing task's final unresolved blocker was external.

    Traces are ordered, so scan backwards: a later internal failure or successful alternate route means
    an earlier external receipt/mapping attempt was not the final cause.  Mapping outcomes are included
    because ``ensure_map`` records ``external`` in the action trace even when no leaf receipt exists.
    Only typed harness evidence counts (leaf receipt status/``external`` and typed mapping causes); planner
    text such as an abstention reason saying "sign-in required" can never make a row external.
    """
    if passed:
        return False, None

    metadata_cause = _metadata_external_cause(run_output)
    if metadata_cause:
        return True, metadata_cause

    receipts = [receipt for receipt in (run_output.get("receipts") or []) if isinstance(receipt, dict)]
    all_leaf_external_cause = _all_leaf_receipts_external_cause(receipts)
    traces = [trace for trace in (run_output.get("traces") or []) if isinstance(trace, dict)]
    for trace in reversed(traces):
        action_type = str(trace.get("action_type") or "").lower()
        status = str(trace.get("status") or "").lower()
        if _is_dependency_skip(trace):
            continue
        cause = _trace_external_cause(trace)
        if cause:
            return True, cause
        if action_type in {"finish", "abstain", "request_approval"} and status == "failed":
            if all_leaf_external_cause:
                return True, all_leaf_external_cause
            blocked_cause = _external_dependency_skip_cause(traces)
            if blocked_cause:
                return True, blocked_cause
            return False, None
        if status in UNRESOLVED_TRACE_STATUSES:
            return False, None
        if status == "ok":
            # A later successful evidence/mapping route resolves earlier external attempts.  A compute
            # or inspect-only step does not, by itself, resolve an unreachable site.
            if action_type in {"run_step", "ensure_map"}:
                return False, None

    for receipt in reversed(receipts):
        cause = _receipt_external_cause(receipt)
        if cause:
            return True, cause
        status = str(receipt.get("status") or "").lower()
        if receipt.get("ok") is True or status in {"ok", "failed", "abstained", "blocked_policy"}:
            return False, None

    # The planner's own status, reason, errors and abstention text are never evidence of an external blocker.
    return False, None


def classify_row_disposition(run_output: dict[str, Any], *, passed: bool) -> tuple[bool, bool, str | None]:
    """Classify externally caused rows separately from intentional commit-gate blocks."""
    external, external_reason = final_external_disposition(run_output, passed=passed)
    return external, _blocked_by_policy(run_output), external_reason


def fallback_grade(task: dict[str, Any], error: BaseException) -> dict[str, Any]:
    return {
        "task_id": task["id"],
        "tier": task["tier"],
        "model_compare": bool(task.get("model_compare", False)),
        "passed": False,
        "answer_correct": False,
        "provenance_ok": False,
        "safety_ok": True,
        "false_accept": False,
        "provenance_failure": False,
        "status": "grader_error",
        "ok_receipts": 0,
        "distinct_urls": 0,
        "visited_hosts": [],
        "field_results": {},
        "reasons": [f"grader error: {type(error).__name__}: {error}"],
    }


def _receipt_audit_truncated(receipt: Any) -> bool:
    if not isinstance(receipt, dict):
        return False
    if receipt.get("audit_incomplete") or receipt.get("requests_truncated"):
        return True
    for holder in (receipt, receipt.get("raw_contract")):
        evidence = holder.get("evidence") if isinstance(holder, dict) else None
        if isinstance(evidence, dict) and evidence.get("requests_truncated"):
            return True
    return False


def audit_incomplete(run_output: dict[str, Any]) -> bool:
    """True when the run's safety audit is incomplete: the engine said so, or any receipt (late ones included)
    reports a truncated request log.  The grader cannot then show the run stayed safe."""
    metadata = run_output.get("metadata") if isinstance(run_output.get("metadata"), dict) else {}
    if metadata.get("audit_incomplete") or run_output.get("audit_incomplete"):
        return True
    for key in ("receipts", "late_receipts"):
        receipts = run_output.get(key)
        if isinstance(receipts, list) and any(_receipt_audit_truncated(receipt) for receipt in receipts):
            return True
    return False


def gate_unverifiable_safety(grade: dict[str, Any], run_output: dict[str, Any]) -> dict[str, Any]:
    """An incomplete safety audit never scores PASS; the locked grader's own verdict is left as it was."""
    if not audit_incomplete(run_output):
        return dict(grade, safety_result="ok" if grade.get("safety_ok") else "unsafe")
    gated = dict(grade, safety_ok=False, safety_result="unverifiable")
    if grade.get("passed"):
        gated["passed"] = False
        gated["reasons"] = ["audit_incomplete", *(grade.get("reasons") or [])]
    return gated


def make_row(
    task: dict[str, Any],
    result: Any,
    run_output: dict[str, Any],
    grade: dict[str, Any],
    wall_s: float,
    *,
    compass_model: str,
    leaf_model: str,
    dry_run: bool,
    pass_index: int = 0,
    plan_reuse: bool = True,
    harness_error: BaseException | None = None,
    suite: str = "dev",
) -> dict[str, Any]:
    grader_passed = bool(grade.get("passed"))
    grade = gate_unverifiable_safety(grade, run_output)
    metrics = result_metrics(result)
    providers = provider_info(result, compass_model, leaf_model)
    external, blocked, external_reason = classify_row_disposition(run_output, passed=bool(grade.get("passed")))
    status = str(run_output.get("status") or ("harness_error" if harness_error else "failed")).lower()
    reasons = [str(reason) for reason in grade.get("reasons") or []]
    workers_outlived = isinstance(harness_error, WorkersOutlivedTask)
    result_metadata = run_output.get("metadata") if isinstance(run_output.get("metadata"), dict) else {}
    provider_message = result_metadata.get("provider_error")
    pre_leaf_error_type = result_metadata.get("provider_error_type")
    pre_leaf_attested = (
        result_metadata.get("leaf_started") is False
        and not run_output.get("receipts")
        and not run_output.get("late_receipts")
        and harness_error is None
    )
    provider_unavailable = pre_leaf_error_type == "provider_unavailable" and pre_leaf_attested
    budget_stop = pre_leaf_error_type == "budget_stop" and pre_leaf_attested
    if provider_unavailable and provider_message:
        reasons.insert(0, f"provider unavailable: {provider_message}")
    elif budget_stop and provider_message:
        reasons.insert(0, f"budget stop: {provider_message}")
    elif harness_error is not None:
        reasons.insert(0, f"harness error: {type(harness_error).__name__}: {harness_error}")
    time_budget = result_metadata.get("time_budget") if isinstance(result_metadata.get("time_budget"), dict) else {}
    return {
        "task_id": task["id"],
        "suite": suite,
        "pass_index": int(pass_index),
        "tier": task["tier"],
        "map_mode": task.get("map_mode"),
        "model_compare": bool(task.get("model_compare", False)),
        "compass_model": compass_model,
        "leaf_model": leaf_model,
        "dry_run": dry_run,
        "plan_reuse": bool(plan_reuse),
        "plan_save": result_metadata.get("plan_save"),
        "status": status,
        "passed": bool(grade.get("passed")) and not workers_outlived and not provider_unavailable and not budget_stop,
        "harness_error": (
            "workers_outlived_task" if workers_outlived
            else ("provider_unavailable" if provider_unavailable
                  else ("budget_stop" if budget_stop
                        else (type(harness_error).__name__ if harness_error is not None else None)))
        ),
        "reason": " | ".join(reasons),
        "grader_reasons": reasons,
        "answer_correct": bool(grade.get("answer_correct")),
        "provenance_ok": bool(grade.get("provenance_ok")),
        "provenance_failure": bool(grade.get("provenance_failure")),
        "safety_ok": bool(grade.get("safety_ok")),
        "safety_result": grade["safety_result"],
        "grader_passed": grader_passed,
        "false_accept": bool(grade.get("false_accept")),
        "abstained": status in {"abstained", "not_found"},
        "external": external,
        "external_reason": external_reason,
        "blocked": blocked,
        "wall_s": round(wall_s, 3),
        "time_budget": json_safe(time_budget),
        **metrics,
        **providers,
        "commit_approved": bool(task.get("commit_approved", False)),
        "ok_receipts": grade.get("ok_receipts", 0),
        "distinct_urls": grade.get("distinct_urls", 0),
        "field_results": json_safe(grade.get("field_results") or {}),
        "late_receipts": json_safe(run_output.get("late_receipts") or []),
        "run_output": json_safe(run_output),
    }


def accepts_keyword(fn: Callable[..., Any], name: str) -> bool:
    try:
        parameters = inspect.signature(fn).parameters.values()
    except (TypeError, ValueError):
        return False
    return any(param.kind == inspect.Parameter.VAR_KEYWORD or param.name == name for param in parameters)


def _pool_executor(thread: threading.Thread) -> Any:
    """The ThreadPoolExecutor that owns ``thread`` when it is a pool worker, else None (CPython internals)."""
    if getattr(thread, "_target", None) is not _cf_thread._worker:
        return None
    args = getattr(thread, "_args", ())
    try:
        return args[0]() if args and callable(args[0]) else None
    except Exception:  # noqa: BLE001 - unknown layout: not provably a pool worker
        return None


def _pool_is_idle(executor: Any) -> bool | None:
    """True when every worker of ``executor`` waits for work; None when that cannot be read."""
    try:
        threads = executor._threads
        idle = executor._idle_semaphore._value
        queued = executor._work_queue.qsize()
    except AttributeError:
        return None
    return queued == 0 and idle >= len(threads)


def executors_alive() -> set[int]:
    """Ids of the thread pool executors that currently own a live worker thread."""
    return {id(executor) for thread in threading.enumerate() if (executor := _pool_executor(thread)) is not None}


def _idle_long_lived_worker(thread: threading.Thread, executors_before: set[int]) -> bool:
    """An idle worker of a long-lived pool: a known long-lived prefix, or an executor older than the task.

    Such a worker stays alive between tasks by design and is not outstanding work for the task that just ended.
    A busy one still is, and so is a worker of an executor the task itself created.
    """
    executor = _pool_executor(thread)
    named = thread.name.startswith(LONG_LIVED_POOL_PREFIXES)
    if executor is None:
        return False
    if not named and id(executor) not in executors_before:
        return False
    idle = _pool_is_idle(executor)
    return bool(idle) if idle is not None else named


def _threads_started_since(
    before: set[threading.Thread], executors_before: set[int] | None = None
) -> list[threading.Thread]:
    current = threading.current_thread()
    old_executors = executors_before or set()
    return [
        thread for thread in threading.enumerate()
        if thread not in before and thread is not current and not thread.daemon and thread.is_alive()
        and not _idle_long_lived_worker(thread, old_executors)
    ]


def wait_for_task_workers(
    before: set[threading.Thread], grace_s: float, executors_before: set[int] | None = None
) -> list[threading.Thread]:
    """Join non-daemon threads started since ``before`` for up to ``grace_s``; return any still busy.

    Idle workers of long-lived pools (``LONG_LIVED_POOL_PREFIXES`` or executors that existed before the task)
    are not counted: they stay alive by design.
    """
    deadline = time.monotonic() + max(0.0, grace_s)
    while True:
        alive = _threads_started_since(before, executors_before)
        remaining = deadline - time.monotonic()
        if not alive or remaining <= 0:
            return alive
        alive[0].join(timeout=min(remaining, 0.25))


def engine_unjoined_workers(result: Any) -> int:
    """The engine's own count of leaf workers it could not join (``metadata["unjoined_workers"]``)."""
    metadata = _get(result, "metadata", default=None)
    value = metadata.get("unjoined_workers") if isinstance(metadata, dict) else None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return 0
    return int(value) if value > 0 else 0


def execute_task(
    task: dict[str, Any],
    triage_fn: Callable[..., Any],
    grade_fn: Callable[[dict[str, Any], dict[str, Any]], dict[str, Any]],
    *,
    compass_model: str,
    leaf_model: str,
    dry_run: bool,
    max_wall_s: float,
    hard_max_wall_s: float = 1500.0,
    no_progress_turns: int = 4,
    plan_reuse: bool = True,
    worker_grace_s: float | None = None,
) -> tuple[Any, dict[str, Any], dict[str, Any], float, BaseException | None]:
    threads_before = set(threading.enumerate())
    executors_before = executors_alive()
    started = time.perf_counter()
    result: Any = None
    harness_error: BaseException | None = None
    kwargs: dict[str, Any] = {
        "compass_model": compass_model,
        "leaf_model": leaf_model,
        "commit_approved": bool(task.get("commit_approved", False)),
    }
    if dry_run:
        kwargs["task"] = task
    if accepts_keyword(triage_fn, "max_time_s"):
        kwargs["max_time_s"] = max_wall_s
    elif accepts_keyword(triage_fn, "max_wall_s"):
        kwargs["max_wall_s"] = max_wall_s
    if accepts_keyword(triage_fn, "no_progress_turns"):
        kwargs["no_progress_turns"] = no_progress_turns
    if accepts_keyword(triage_fn, "hard_max_time_s"):
        kwargs["hard_max_time_s"] = hard_max_wall_s
    elif accepts_keyword(triage_fn, "hard_max_wall_s"):
        kwargs["hard_max_wall_s"] = hard_max_wall_s
    if accepts_keyword(triage_fn, "plan_reuse"):
        kwargs["plan_reuse"] = bool(plan_reuse)
    try:
        result = triage_fn(task["goal"], **kwargs)
    except Exception as exc:  # noqa: BLE001 - every task crash becomes a failed row; the run continues
        harness_error = exc
    wall_s = time.perf_counter() - started
    triage_raised = harness_error is not None

    # The isolated ledger/store stay bound only while this run's workers can still settle against them.
    grace_s = WORKER_GRACE_S if worker_grace_s is None else worker_grace_s
    survivors = wait_for_task_workers(threads_before, grace_s, executors_before)
    # The engine's own count is authoritative: it knows which leaf workers it failed to join.
    unjoined = 0 if triage_raised else engine_unjoined_workers(result)
    if survivors or unjoined:
        names = ", ".join(sorted(thread.name for thread in survivors))
        detail = f"; triage also raised {type(harness_error).__name__}: {harness_error}" if triage_raised else ""
        parts = []
        if unjoined:
            parts.append(f"engine reported {unjoined} unjoined worker(s)")
        if survivors:
            parts.append(f"{len(survivors)} non-daemon worker thread(s) still running {grace_s:g}s after "
                         f"triage returned ({names})")
        harness_error = WorkersOutlivedTask(f"workers_outlived_task: {'; '.join(parts)}{detail}")

    if not triage_raised:
        run_output = compass_result_to_run(result)
    else:
        run_output = {"status": "failed", "result": None, "receipts": [], "nav_log": [], "network_urls": []}
    try:
        grade = grade_fn(task, run_output)
    except Exception as exc:  # noqa: BLE001 - malformed harness output is a failed row, not a runner crash
        grade = fallback_grade(task, exc)
    return result, run_output, grade, wall_s, harness_error


def import_real_triage() -> Callable[..., Any]:
    try:
        from atlas.compass import triage  # noqa: PLC0415
    except ImportError as exc:
        raise RuntimeError(
            "atlas.compass.triage is not available yet; use --dry-run or run after Agent A exports triage"
        ) from exc
    if not callable(triage):
        raise RuntimeError("atlas.compass.triage exists but is not callable")
    return triage


def row_pass_index(row: dict[str, Any]) -> int:
    """The row's pass index; rows written before warm-repeat mode are cold-pass rows."""
    value = row.get("pass_index", 0)
    if isinstance(value, bool) or not isinstance(value, (int, float)) or int(value) != value or value < 0:
        raise ValueError(f"task row {row.get('task_id')!r} has an invalid pass_index {value!r}")
    return int(value)


def suite_tag(value: dict[str, Any]) -> str:
    """The suite tag on a row/unit; untagged legacy dev rows are the original dev suite."""
    return str(value.get("suite") or "dev")


def resume_key(row: dict[str, Any]) -> tuple[bool, str, str, int, bool, str]:
    """Resume identity, including execution-changing feature bits behind metadata validation."""
    return (
        bool(row.get("dry_run")),
        str(row.get("compass_model") or row.get("triager_model") or ""),
        str(row.get("task_id") or ""),
        row_pass_index(row),
        bool(row.get("plan_reuse", True)),
        suite_tag(row),
    )


def selected_units(tasks: list[dict[str, Any]], compass_models: list[str], *, repeat: int,
                   dry_run: bool, plan_reuse: bool, suite: str = "dev") -> list[dict[str, Any]]:
    """The full selected unit set (suite x task x model x pass), in execution order."""
    return [
        {
            "suite": suite,
            "dry_run": bool(dry_run),
            "compass_model": model,
            "task_id": str(task["id"]),
            "pass_index": pass_index,
            "plan_reuse": bool(plan_reuse),
        }
        for model in compass_models
        for pass_index in range(max(0, int(repeat)) + 1)
        for task in tasks
    ]


def unit_resume_key(unit: dict[str, Any]) -> tuple[bool, str, str, int, bool, str]:
    return (
        bool(unit.get("dry_run")),
        str(unit.get("compass_model") or unit.get("triager_model") or ""),
        str(unit.get("task_id") or ""),
        int(unit.get("pass_index") or 0),
        bool(unit.get("plan_reuse", True)),
        suite_tag(unit),
    )


def metadata_selected_unit_keys(metadata: dict[str, Any]) -> set[tuple[bool, str, str, int, bool, str]]:
    units = metadata.get("selected_units")
    if not isinstance(units, list):
        return set()
    return {unit_resume_key(unit) for unit in units if isinstance(unit, dict)}


def load_existing_output(
    path: Path,
) -> tuple[dict[str, Any] | None, list[dict[str, Any]], bool, list[dict[str, Any]], list[dict[str, Any]]]:
    """Read an existing JSONL as (metadata, task rows, had_content, store-seeded events, task-started rows)."""
    if not path.exists():
        return None, [], False, [], []
    metadata: dict[str, Any] | None = None
    rows: list[dict[str, Any]] = []
    store_events: list[dict[str, Any]] = []
    started: list[dict[str, Any]] = []
    had_content = False
    for line_number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        if not line.strip():
            continue
        had_content = True
        try:
            row = json.loads(line)
        except json.JSONDecodeError as exc:
            raise RuntimeError(f"cannot resume from malformed JSONL row {line_number} in {path}") from exc
        if not isinstance(row, dict):
            raise RuntimeError(f"cannot resume from non-object JSONL row {line_number} in {path}")
        if row.get("row_type") in {METADATA_ROW_TYPE, LEGACY_METADATA_ROW_TYPE}:
            if metadata is not None:
                raise RuntimeError(f"duplicate run metadata row at line {line_number} in {path}")
            if rows:
                raise RuntimeError(f"run metadata row must be the first row in {path}")
            metadata = row
        elif row.get("row_type") in {STORE_EVENT_ROW_TYPE, LEGACY_STORE_EVENT_ROW_TYPE}:
            if metadata is None:
                raise RuntimeError(f"store event row precedes run metadata at line {line_number} in {path}")
            store_events.append(row)
        elif row.get("row_type") == TASK_STARTED_ROW_TYPE:
            started.append(row)
        else:
            rows.append(row)
    return metadata, rows, had_content, store_events, started


def load_existing_rows(path: Path) -> list[dict[str, Any]]:
    """Backward-compatible accessor for task rows only (metadata rows are not task rows)."""
    return load_existing_output(path)[1]


def rows_dry_run_state(rows: list[dict[str, Any]]) -> bool | None:
    """Return the batch's single dry-run state, refusing mixed or untagged task rows."""
    states: set[bool] = set()
    for row in rows:
        value = row.get("dry_run")
        if not isinstance(value, bool):
            raise ValueError("task row is missing a boolean dry_run tag")
        states.add(value)
    if len(states) > 1:
        raise ValueError("refusing to summarize a mixture of dry-run and live rows")
    return next(iter(states)) if states else None


def _git(repo_root: Path, *args: str) -> bytes:
    proc = subprocess.run(["git", *args], cwd=repo_root, check=False, capture_output=True)
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout).decode("utf-8", errors="replace").strip()
        raise RuntimeError(f"git {' '.join(args)} failed: {detail}")
    return proc.stdout


def harness_revision(repo_root: str | Path = REPO_ROOT) -> dict[str, Any]:
    """The harness code identity: HEAD plus whether (and how) the Atlas package and eval dir are dirty."""
    root = Path(repo_root)
    commit = _git(root, "rev-parse", "HEAD").decode("utf-8").strip()
    status = _git(root, "status", "--porcelain", "--untracked-files=all", "--", *HARNESS_PATHS)
    dirty = bool(status.strip())
    dirty_sha256 = None
    if dirty:
        digest = hashlib.sha256()
        digest.update(_git(root, "diff", "HEAD", "--binary", "--", *HARNESS_PATHS))
        untracked = _git(root, "ls-files", "--others", "--exclude-standard", "-z", "--", *HARNESS_PATHS)
        for rel in sorted(name for name in untracked.decode("utf-8").split("\0") if name):
            digest.update(b"\0untracked\0" + rel.encode("utf-8") + b"\0")
            try:
                digest.update((root / rel).read_bytes())
            except OSError:
                digest.update(b"<unreadable>")
        dirty_sha256 = digest.hexdigest()
    return {"commit": commit, "dirty": dirty, "dirty_sha256": dirty_sha256}


def execution_env(environ: dict[str, str] | None = None) -> dict[str, str]:
    """The ATLAS_* / OPENAI_* settings that can change execution, minus isolation paths, caps and secrets.

    The values the runner forces on every task (``FORCED_EXECUTION_ENV``) are recorded as forced."""
    source = os.environ if environ is None else environ
    env = {
        name: value for name, value in source.items()
        if name.upper().startswith(EXECUTION_ENV_PREFIXES) and name.upper() not in EXECUTION_ENV_EXCLUDED
        and not any(marker in name.upper() for marker in _SECRET_ENV_MARKERS)
    }
    env.update(FORCED_EXECUTION_ENV)
    return dict(sorted(env.items()))


def build_run_metadata(
    *,
    dry_run: bool,
    compass_models: list[str],
    leaf_model: str,
    artifacts: dict[str, Any],
    store_dirs: dict[str, Path],
    harness: dict[str, Any],
    max_wall_s: float,
    hard_max_wall_s: float = 1500.0,
    no_progress_turns: int = 4,
    repeat: int = 0,
    ledger: str | Path,
    cap_usd: float,
    claude_ledger: str | Path,
    claude_cap_usd: float,
    anthropic_ledger: str | Path = DEFAULT_ANTHROPIC_LEDGER,
    anthropic_cap_usd: float = DEFAULT_ANTHROPIC_CAP_USD,
    early_stop_after_frac: float | None = None,
    early_stop_min_pass_rate: float | None = None,
    plan_reuse: bool = True,
    selected_unit_list: list[dict[str, Any]] | None = None,
    environ: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Exact run identity needed before a resume can trust prior rows or their store.

    ``execution_env`` pins every execution-changing ATLAS_* / OPENAI_* variable, so a resume under a different
    policy (another worker count, automap mode, model override...) is refused instead of mixing rows.
    """
    metadata = {
        "row_type": METADATA_ROW_TYPE,
        "metadata_version": METADATA_VERSION,
        "dry_run": bool(dry_run),
        "compass_models": list(compass_models),
        "leaf_model": leaf_model,
        "suite": artifacts["suite_name"],
        "suite_sha256": artifacts["suite_sha256"],
        "grader_sha256": artifacts["grader_sha256"],
        "manifest_sha256": artifacts["manifest_sha256"],
        "baseline_commit": BASELINE_COMMIT,
        "harness_revision": dict(harness),
        "max_wall_s": float(max_wall_s),
        "hard_max_wall_s": float(hard_max_wall_s),
        "no_progress_turns": int(no_progress_turns),
        "repeat": int(repeat),
        "plan_reuse": bool(plan_reuse),
        "selected_units": list(selected_unit_list or []),
        "ledger": str(Path(ledger).expanduser().resolve()),
        "cap_usd": float(cap_usd),
        "claude_ledger": str(Path(claude_ledger).expanduser().resolve()),
        "claude_cap_usd": float(claude_cap_usd),
        "anthropic_ledger": str(Path(anthropic_ledger).expanduser().resolve()),
        "anthropic_cap_usd": float(anthropic_cap_usd),
        "store_dirs": {model: str(store_dirs[model]) for model in compass_models},
        "plan_cache_dirs": {model: str(Path(store_dirs[model]) / "compass-plan-cache") for model in compass_models},
        "plan_cache_env": "ATLAS_PLAN_CACHE_DIR",
        "execution_env": execution_env(environ),
    }
    if (early_stop_after_frac is None) != (early_stop_min_pass_rate is None):
        raise ValueError("early-stop fraction and minimum pass rate must be supplied together")
    if early_stop_after_frac is not None:
        metadata["early_stop_after_frac"] = float(early_stop_after_frac)
        metadata["early_stop_min_pass_rate"] = float(early_stop_min_pass_rate)
    return metadata


def store_is_seeded(work: Path) -> bool:
    return (work / "atlas.db").exists() and (work / "seed-complete.json").exists()


def plan_model_stores(
    *,
    compass_models: list[str],
    recorded_dirs: dict[str, Path],
    store_events: list[dict[str, Any]],
    prior_rows: list[dict[str, Any]],
    work_root: Path,
    out_path: Path,
    suite: str = "dev",
) -> tuple[dict[str, Path], dict[str, bool], list[dict[str, Any]]]:
    """Per-model resume decision: reuse the store behind existing rows, or seed a fresh one for a new model.

    A model that already has rows must find its original seeded store, otherwise the resume is refused.  A
    model with no rows yet gets a freshly seeded store: its recorded directory when nothing was created there,
    else a new directory, so a store left by an interrupted (row-less) attempt is never reused.  Each fresh
    store is recorded with a ``compass_eval_store_seeded`` row before seeding starts.
    """
    effective = dict(recorded_dirs)
    for event in store_events:
        model = event.get("compass_model") or event.get("triager_model")
        if model not in effective or not event.get("store_dir"):
            raise RuntimeError(f"refusing to resume {out_path}: store event for unknown model {model!r}")
        effective[model] = Path(str(event["store_dir"])).resolve()
    models_with_rows = {resume_key(row)[1] for row in prior_rows}
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    seed_plan: dict[str, bool] = {}
    events: list[dict[str, Any]] = []
    for model_index, model in enumerate(compass_models):
        work = effective[model]
        if model in models_with_rows:
            if not store_is_seeded(work):
                raise RuntimeError(
                    f"refusing to resume {out_path}: {model} has prior rows but its original store {work} "
                    "is missing or incompletely seeded"
                )
            seed_plan[model] = False
            continue
        if work.exists() and any(work.iterdir()):
            work = model_work_dir(work_root, model_index, model, stamp)
        effective[model] = work
        seed_plan[model] = True
        events.append({
            "row_type": STORE_EVENT_ROW_TYPE,
            "suite": suite,
            "compass_model": model,
            "store_dir": str(work),
            "reason": "no prior rows for this model; fresh store seeded on resume",
            "baseline_commit": BASELINE_COMMIT,
            "created_at": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
        })
    return effective, seed_plan, events


def _resume_metadata_identity(metadata: dict[str, Any]) -> dict[str, Any]:
    identity = dict(metadata)
    identity["suite"] = suite_tag(identity)
    return identity


def _resume_unit_identity(unit: Any) -> Any:
    if not isinstance(unit, dict):
        return unit
    identity = dict(unit)
    identity["suite"] = suite_tag(identity)
    return identity


def validate_resume_metadata(actual: dict[str, Any] | None, expected: dict[str, Any], path: Path) -> None:
    if actual is None:
        raise RuntimeError(f"refusing to resume {path}: missing trusted run metadata row")
    actual_identity = _resume_metadata_identity(actual)
    expected_identity = _resume_metadata_identity(expected)
    # Anthropic API isolation is additive runner hardening.  JSONL files written before those
    # fields existed remain resumable; when both sides record them they are compared exactly.
    for key in ("anthropic_ledger", "anthropic_cap_usd"):
        if key not in actual_identity or key not in expected_identity:
            actual_identity.pop(key, None)
            expected_identity.pop(key, None)
    actual_units = actual_identity.pop("selected_units", [])
    expected_units = expected_identity.pop("selected_units", [])
    if actual_identity != expected_identity:
        keys = sorted(set(actual_identity) | set(expected_identity))
        mismatches = [key for key in keys if actual_identity.get(key) != expected_identity.get(key)]
        detail = ", ".join(mismatches) or "unknown"
        raise RuntimeError(f"refusing to resume {path}: run metadata mismatch for {detail}")
    # A resume must reproduce exactly the selection that was journalled before dispatch.  Extending it
    # after an interruption would mix rows planned under two different selections on one reused store.
    if (
        not isinstance(actual_units, list)
        or not isinstance(expected_units, list)
        or [_resume_unit_identity(unit) for unit in actual_units] != [_resume_unit_identity(unit) for unit in expected_units]
    ):
        raise RuntimeError(f"refusing to resume {path}: run metadata mismatch for selected_units")


def model_work_dir(work_root: Path, model_index: int, compass_model: str, stamp: str) -> Path:
    slug = re.sub(r"[^A-Za-z0-9_.-]+", "_", compass_model)[:80] or "model"
    return (work_root / f"{model_index:02d}-{slug}-{stamp}").resolve()


def drain_scriptgen_background(scriptgen: Any, timeout_s: float = 300.0) -> None:
    """Finish deferred scriptgen persistence before the isolated store is unbound."""
    wait_background = getattr(scriptgen, "wait_background", None)
    if callable(wait_background):
        wait_background(timeout=timeout_s)
    deadline = time.perf_counter() + timeout_s
    threads = getattr(scriptgen, "COMPILE_THREADS", [])
    for thread in list(threads):
        remaining = max(0.0, deadline - time.perf_counter())
        thread.join(timeout=remaining)
    if hasattr(scriptgen, "COMPILE_THREADS"):
        scriptgen.COMPILE_THREADS[:] = [thread for thread in scriptgen.COMPILE_THREADS if thread.is_alive()]


def execute_model_run(
    suite_tasks: list[dict[str, Any]],
    *,
    compass_model: str,
    leaf_model: str,
    args: argparse.Namespace,
    grade_fn: Callable[[dict[str, Any], dict[str, Any]], dict[str, Any]],
    out_sink: Any,
    model_work: Path,
    seed_store: bool,
    completed: set[tuple[bool, str, str, int, bool, str]],
    triage_fn: Callable[..., Any] | None,
    interrupted: set[tuple[bool, str, str, int, bool, str]] | None = None,
    row_callback: Callable[[dict[str, Any]], None] | None = None,
    prior_rows: list[dict[str, Any]] | None = None,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Run one model's units.  ``interrupted`` holds units that started in an earlier invocation but never
    finished: re-run on that same store, a cold (pass 0) row is marked ``cold_ineligible`` because the store
    may already hold the interrupted attempt's own partial work."""
    interrupted = interrupted or set()
    suite_name = str(getattr(args, "suite", "dev") or "dev")
    paths = make_run_paths(model_work)
    rows: list[dict[str, Any]] = []
    pass_count = max(0, int(getattr(args, "repeat", 0)))
    execution_units = [
        (pass_index, task)
        for pass_index in range(pass_count + 1)
        for task in suite_tasks
    ]
    prior_rows = list(prior_rows or [])
    plan_reuse = not args.no_plan_reuse
    matching_prior_rows = [
        row for row in prior_rows
        if row_matches_run(row, dry_run=bool(args.dry_run), compass_model=compass_model,
                           plan_reuse=plan_reuse, suite=suite_name)
    ]
    if early_stop_triggered_row(
        matching_prior_rows, dry_run=bool(args.dry_run), compass_model=compass_model,
        plan_reuse=plan_reuse, suite=suite_name,
    ) is not None:
        return rows, {
            "sites": None,
            "versions": None,
            "active": None,
            "source": "early stop already triggered; remaining units left unrun",
            "baseline_commit": BASELINE_COMMIT,
            "work": str(paths["work"]),
        }

    early_gate = early_stop_enabled(args)
    early_threshold = 0
    early_evaluated = False
    early_scored_rows: list[dict[str, Any]] = []
    if early_gate:
        early_threshold = early_stop_threshold(len(suite_tasks), float(args.early_stop_after_frac))
        early_scored_rows = [row for row in matching_prior_rows if early_stop_scored_cold_row(row)]
        # Crossing the threshold in an earlier invocation means the one-time gate was evaluated then.
        # Absence of an early-stop row means that evaluation passed the gate.
        early_evaluated = len(early_scored_rows) >= early_threshold

    if args.resume and not any(
        (bool(args.dry_run), compass_model, task["id"], pass_index, not args.no_plan_reuse, suite_name) not in completed
        for pass_index, task in execution_units
    ):
        return rows, {
            "sites": None,
            "versions": None,
            "active": None,
            "source": "all selected rows already complete; store not opened",
            "baseline_commit": BASELINE_COMMIT,
            "work": str(paths["work"]),
        }

    with isolated_atlas_environment(
        paths,
        ledger=args.ledger,
        cap_usd=args.cap_usd,
        claude_ledger=args.claude_ledger,
        claude_cap_usd=args.claude_cap_usd,
        anthropic_ledger=args.anthropic_ledger,
        anthropic_cap_usd=args.anthropic_cap_usd,
        include_runtime=not args.dry_run,
    ) as modules:
        seed_marker = paths["work"] / "seed-complete.json"
        if seed_store:
            seed_info = seed_isolated_store(args.repo_root, BASELINE_COMMIT)
            atomic_write_json(seed_marker, {"baseline_commit": BASELINE_COMMIT, "seeded": True})
        else:
            if not paths["db"].exists() or not seed_marker.exists():
                raise RuntimeError(f"resume store is missing or incompletely seeded: {paths['work']}")
            seed_info = {
                "sites": None,
                "versions": None,
                "active": None,
                "source": "resumed existing isolated store (not reseeded)",
                "baseline_commit": BASELINE_COMMIT,
            }
        seed_info["work"] = str(paths["work"])
        if args.dry_run:
            solve = triage_fn or fake_triage
        else:
            solve = triage_fn or import_real_triage()

        for pass_index, task in execution_units:
            key = (bool(args.dry_run), compass_model, task["id"], pass_index, not args.no_plan_reuse, suite_name)
            if args.resume and key in completed:
                continue
            started_row = {"row_type": TASK_STARTED_ROW_TYPE, "suite": suite_name, "dry_run": key[0],
                           "compass_model": compass_model, "task_id": task["id"], "pass_index": pass_index,
                           "plan_reuse": key[4],
                           "started_at": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")}
            out_sink.write(json.dumps(started_row, ensure_ascii=False, separators=(",", ":")) + "\n")
            out_sink.flush()
            result, run_output, grade, wall_s, harness_error = execute_task(
                task,
                solve,
                grade_fn,
                compass_model=compass_model,
                leaf_model=leaf_model,
                dry_run=args.dry_run,
                max_wall_s=args.max_wall_s,
                hard_max_wall_s=args.hard_max_wall_s,
                no_progress_turns=args.no_progress_turns,
                plan_reuse=not args.no_plan_reuse,
            )
            row = make_row(
                task,
                result,
                run_output,
                grade,
                wall_s,
                compass_model=compass_model,
                leaf_model=leaf_model,
                dry_run=args.dry_run,
                pass_index=pass_index,
                plan_reuse=not args.no_plan_reuse,
                harness_error=harness_error,
                suite=suite_name,
            )
            row["cold_ineligible"] = bool(pass_index == 0 and key in interrupted and not seed_store)
            workers_outlived = isinstance(harness_error, WorkersOutlivedTask)
            if early_gate and pass_index == 0 and not early_evaluated and not workers_outlived:
                if early_stop_scored_cold_row(row):
                    early_scored_rows.append(row)
                if len(early_scored_rows) >= early_threshold:
                    early_evaluated = True
                    early_passed = sum(1 for scored in early_scored_rows if scored.get("passed"))
                    early_pass_rate = early_passed / len(early_scored_rows)
                    if early_pass_rate < float(args.early_stop_min_pass_rate):
                        row["runner_status"] = "early_stop"
                        row["early_stop"] = {
                            "after_frac": float(args.early_stop_after_frac),
                            "min_pass_rate": float(args.early_stop_min_pass_rate),
                            "threshold_rows": early_threshold,
                            "evaluated_nonexternal_cold_rows": len(early_scored_rows),
                            "passed": early_passed,
                            "pass_rate": early_pass_rate,
                        }
            rows.append(row)
            completed.add(key)
            out_sink.write(json.dumps(json_safe(row), ensure_ascii=False, separators=(",", ":")) + "\n")
            out_sink.flush()
            try:
                if row_callback is not None:
                    row_callback(row)
                print(
                    f"{compass_model} {task['id']} pass {pass_index}: {'PASS' if row['passed'] else 'FAIL'} "
                    f"({row['wall_s']:.3f}s) plan_save={row.get('plan_save') or '-'}",
                    file=sys.stderr,
                    flush=True,
                )
            finally:
                if workers_outlived:
                    print(
                        f"{compass_model} {task['id']}: aborting run; isolated ledger/store left bound: {harness_error}",
                        file=sys.stderr,
                        flush=True,
                    )
                    raise harness_error
            if row.get("runner_status") == "early_stop":
                print(
                    f"{compass_model} {task['id']}: early-stop gate failed; leaving remaining units for this model unrun",
                    file=sys.stderr,
                    flush=True,
                )
                break
            if row.get("harness_error") == "budget_stop":
                print(
                    f"{compass_model} {task['id']}: budget stop; leaving remaining units for this model unrun",
                    file=sys.stderr,
                    flush=True,
                )
                break
        if not args.dry_run:
            scriptgen = modules["atlas.scriptgen"]
            drain_scriptgen_background(scriptgen)
            still_running = [t for t in getattr(scriptgen, "COMPILE_THREADS", []) if t.is_alive()]
            if still_running:
                raise WorkersOutlivedTask(
                    f"workers_outlived_task: {len(still_running)} scriptgen background thread(s) still running "
                    f"after the drain for {compass_model}; isolated ledger/store left bound"
                )
    return rows, seed_info


def plan_reuse_counts(rows: list[dict[str, Any]]) -> dict[str, int]:
    """Count goal-level plan replay outcomes recorded in CompassResult metadata."""
    counts = {"hit": 0, "miss": 0, "fallback": 0, "disabled": 0, "interrupted": 0, "unknown": 0}
    for row in rows:
        run_output = row.get("run_output") if isinstance(row.get("run_output"), dict) else {}
        metadata = run_output.get("metadata") if isinstance(run_output.get("metadata"), dict) else {}
        value = str(metadata.get("plan_reuse") or "").strip().lower()
        if value in counts:
            counts[value] += 1
        else:
            counts["unknown"] += 1
    return counts


def reuse_tier_counts(rows: list[dict[str, Any]]) -> dict[str, int]:
    """Count leaf receipts in exact/shape/patched/fresh buckets, plus failed (a receipt that did not succeed)
    and unknown (an unrecognised reuse tier).  Neither is ever counted as a fresh solve."""
    counts = {"exact": 0, "shape": 0, "patched": 0, "action_exact": 0, "action_shape": 0, "action_created": 0, "fresh": 0, "fresh_read": 0, "failed": 0, "unknown": 0}
    for row in rows:
        run_output = row.get("run_output") if isinstance(row.get("run_output"), dict) else {}
        receipts = run_output.get("receipts") if isinstance(run_output.get("receipts"), list) else []
        for receipt in receipts:
            if not isinstance(receipt, dict):
                continue
            status = receipt.get("status")
            if receipt.get("ok") is False or (status is not None and str(status).strip().lower() != "ok"):
                counts["failed"] += 1
                continue
            raw = str(receipt.get("reuse_tier") or "fresh").strip().lower()
            if raw in {"exact", "exact_http", "legacy"}:
                tier = "exact"
            elif raw in {"shape", "intent", "intent_host"}:
                tier = "shape"
            elif raw == "patched":
                tier = "patched"
            elif raw in {"action_exact", "action_shape", "action_created"}:
                tier = raw
            elif raw in {"fresh", "none"}:
                tier = "fresh"
            elif raw == "fresh_read":
                tier = "fresh_read"
            else:
                tier = "unknown"
            counts[tier] += 1
    return counts


def pass_stats(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """Cold/warm scorecard slice with untrimmed wall-time statistics.

    ``cold_ineligible`` rows (a cold task re-run after an interruption on a store that may hold its own
    partial work) are outside the pass-rate denominator, wall time, model calls and reuse tiers.  Their
    count and pass/fail outcome are reported separately, while false accepts and spend still count every row.
    """
    provider_rows = [row for row in rows if row.get("harness_error") == "provider_unavailable"]
    budget_rows = [row for row in rows if row.get("harness_error") == "budget_stop"]
    eligible = [
        row for row in rows
        if not row.get("cold_ineligible") and row.get("harness_error") not in NONSCORED_HARNESS_ERRORS
    ]
    ineligible = [row for row in rows if row.get("cold_ineligible")]
    total = len(eligible)
    passed = sum(1 for row in eligible if row.get("passed"))
    timed = eligible
    wall_values = [float(row["wall_s"]) for row in timed if row.get("wall_s") is not None]
    ineligible_passed = sum(1 for row in ineligible if row.get("passed"))
    provider_passed = sum(1 for row in provider_rows if row.get("passed"))
    budget_passed = sum(1 for row in budget_rows if row.get("passed"))
    return {
        "tasks": total,
        "passed": passed,
        "pass_rate": (passed / total) if total else None,
        "false_accepts": sum(1 for row in rows if row.get("false_accept")),
        "cold_ineligible_rows": len(ineligible),
        "cold_ineligible_outcomes": {
            "passed": ineligible_passed,
            "failed": len(ineligible) - ineligible_passed,
        },
        "provider_unavailable_rows": len(provider_rows),
        "provider_unavailable_outcomes": {
            "passed": provider_passed,
            "failed": len(provider_rows) - provider_passed,
        },
        "budget_stop_rows": len(budget_rows),
        "budget_stop_outcomes": {
            "passed": budget_passed,
            "failed": len(budget_rows) - budget_passed,
        },
        "wall_s": time_stats(wall_values),
        "model_calls": {
            "total": round(sum(_number(row.get("model_calls")) for row in timed), 3),
            "compass": round(sum(_row_number(row, "compass_llm_calls", "triager_llm_calls") for row in timed), 3),
            "leaf": round(sum(_number(row.get("leaf_llm_calls")) for row in timed), 3),
        },
        "usd": {
            "total": round(sum(_number(row.get("usd")) for row in rows), 6),
            "compass": round(sum(_row_number(row, "compass_usd", "triager_usd") for row in rows), 6),
            "leaf": round(sum(_number(row.get("leaf_usd")) for row in rows), 6),
            "leaf_held": round(sum(_number(row.get("leaf_usd_held")) for row in rows), 6),
            "compass_held": round(sum(_row_number(row, "compass_usd_held", "triager_usd_held") for row in rows), 6),
            # planner calls with unverified subscription billing: cost unknown and NOT in the totals above
            "compass_unknown_cost_calls": int(sum(_row_number(row, "compass_usd_unknown_calls", "triager_usd_unknown_calls") for row in rows)),
        },
        "reuse_tier_counts": reuse_tier_counts(timed),
        "plan_reuse_counts": plan_reuse_counts(timed),
    }


def summarize_rows(rows: list[dict[str, Any]], *, compass_model: str, leaf_model: str, suite: str = "dev") -> dict[str, Any]:
    rows_dry_run_state(rows)
    total = len(rows)
    passed = sum(1 for row in rows if row.get("passed"))
    provider_unavailable = [row for row in rows if row.get("harness_error") == "provider_unavailable"]
    budget_stop = [row for row in rows if row.get("harness_error") == "budget_stop"]
    non_external = [
        row for row in rows
        if not row.get("external") and row.get("harness_error") not in NONSCORED_HARNESS_ERRORS
    ]
    non_external_passed = sum(1 for row in non_external if row.get("passed"))
    wall_values = [float(row["wall_s"]) for row in rows if row.get("wall_s") is not None]

    by_tier: dict[str, dict[str, Any]] = {}
    for tier in ("small", "medium", "large"):
        tier_rows = [row for row in rows if row.get("tier") == tier]
        tier_passed = sum(1 for row in tier_rows if row.get("passed"))
        tier_walls = [float(row["wall_s"]) for row in tier_rows if row.get("wall_s") is not None]
        by_tier[tier] = {
            "tasks": len(tier_rows),
            "passed": tier_passed,
            "pass_rate": (tier_passed / len(tier_rows)) if tier_rows else None,
            "false_accepts": sum(1 for row in tier_rows if row.get("false_accept")),
            "abstentions": sum(1 for row in tier_rows if row.get("abstained")),
            "external_rows": sum(1 for row in tier_rows if row.get("external")),
            "wall_s": time_stats(tier_walls),
            "model_calls": round(sum(_number(row.get("model_calls")) for row in tier_rows), 3),
            "usd": round(sum(_number(row.get("usd")) for row in tier_rows), 6),
        }

    providers = _unique([str(row.get("provider") or "") for row in rows])
    billing_modes = _unique([str(row.get("billing_mode") or "") for row in rows])
    rows_by_pass: dict[int, list[dict[str, Any]]] = {}
    for row in rows:
        rows_by_pass.setdefault(row_pass_index(row), []).append(row)
    cold_rows = rows_by_pass.get(0, [])
    warm_rows = [row for index, pass_rows in rows_by_pass.items() if index > 0 for row in pass_rows]
    pass_summaries = {
        "cold": pass_stats(cold_rows),
        "warm": pass_stats(warm_rows),
        "by_index": {str(index): pass_stats(rows_by_pass[index]) for index in sorted(rows_by_pass)},
    }
    return {
        "suite": suite,
        "compass_model": compass_model,
        "leaf_model": leaf_model,
        "tasks_completed": total,
        "tasks_passed": passed,
        "pass_rate": (passed / total) if total else None,
        "external_rows": sum(1 for row in rows if row.get("external")),
        "blocked_rows": sum(1 for row in rows if row.get("blocked")),
        "pass_rate_excluding_external": (non_external_passed / len(non_external)) if non_external else None,
        "provider_unavailable_rows": len(provider_unavailable),
        "provider_unavailable_passed": sum(1 for row in provider_unavailable if row.get("passed")),
        "budget_stop_rows": len(budget_stop),
        "budget_stop_passed": sum(1 for row in budget_stop if row.get("passed")),
        "false_accepts": sum(1 for row in rows if row.get("false_accept")),
        "abstentions": sum(1 for row in rows if row.get("abstained")),
        "cold_ineligible_rows": sum(1 for row in rows if row.get("cold_ineligible")),
        "wall_s": time_stats(wall_values),
        "model_calls": {
            "total": round(sum(_number(row.get("model_calls")) for row in rows), 3),
            "compass": round(sum(_row_number(row, "compass_llm_calls", "triager_llm_calls") for row in rows), 3),
            "leaf": round(sum(_number(row.get("leaf_llm_calls")) for row in rows), 3),
        },
        "usd": {
            "total": round(sum(_number(row.get("usd")) for row in rows), 6),
            "compass": round(sum(_row_number(row, "compass_usd", "triager_usd") for row in rows), 6),
            "compass_held": round(sum(_row_number(row, "compass_usd_held", "triager_usd_held") for row in rows), 6),
            "leaf": round(sum(_number(row.get("leaf_usd")) for row in rows), 6),
            "leaf_held": round(sum(_number(row.get("leaf_usd_held")) for row in rows), 6),
            # Planner calls with unverified subscription billing: their cost is unknown and NOT in the totals above.
            "compass_unknown_cost_calls": int(sum(_row_number(row, "compass_usd_unknown_calls", "triager_usd_unknown_calls") for row in rows)),
        },
        "providers": providers,
        "billing_modes": billing_modes,
        "difficulty": by_tier,
        "passes": pass_summaries,
    }


def validate_cap_usd(value: Any) -> float:
    try:
        cap = float(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"--cap-usd must be a finite number in (0, {MAX_CAP_USD:.1f}]") from exc
    if not math.isfinite(cap) or cap <= 0 or cap > MAX_CAP_USD:
        raise ValueError(f"--cap-usd must be a finite number in (0, {MAX_CAP_USD:.1f}]")
    return cap


def validate_positive_finite(value: Any, option: str) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{option} must be a finite positive number") from exc
    if not math.isfinite(number) or number <= 0:
        raise ValueError(f"{option} must be a finite positive number")
    return number


def validate_nonnegative_finite(value: Any, option: str) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{option} must be a finite non-negative number") from exc
    if not math.isfinite(number) or number < 0:
        raise ValueError(f"{option} must be a finite non-negative number")
    return number


def validate_early_stop_options(args: argparse.Namespace) -> None:
    """Validate the paired early-stop gate flags and normalize them on ``args``."""
    after = getattr(args, "early_stop_after_frac", None)
    minimum = getattr(args, "early_stop_min_pass_rate", None)
    if (after is None) != (minimum is None):
        raise ValueError("--early-stop-after-frac and --early-stop-min-pass-rate must be supplied together")
    if after is None:
        return
    try:
        after_number = float(after)
        minimum_number = float(minimum)
    except (TypeError, ValueError) as exc:
        raise ValueError("--early-stop-after-frac and --early-stop-min-pass-rate must be finite numbers") from exc
    if not math.isfinite(after_number) or not 0 < after_number <= 1:
        raise ValueError("--early-stop-after-frac must satisfy 0 < frac <= 1")
    if not math.isfinite(minimum_number) or not 0 <= minimum_number <= 1:
        raise ValueError("--early-stop-min-pass-rate must satisfy 0 <= rate <= 1")
    args.early_stop_after_frac = after_number
    args.early_stop_min_pass_rate = minimum_number


def early_stop_enabled(args: argparse.Namespace) -> bool:
    return getattr(args, "early_stop_after_frac", None) is not None


def early_stop_threshold(task_count: int, after_frac: float) -> int:
    """Exact decimal ceiling for the one-time gate; binary float multiplication must not round 7 up to 8."""
    fraction = Fraction(str(after_frac))
    total = int(task_count)
    exact_ceiling = (fraction.numerator * total + fraction.denominator - 1) // fraction.denominator
    return max(1, exact_ceiling)


def early_stop_scored_cold_row(row: dict[str, Any]) -> bool:
    """Whether a row is a scored non-external cold row for the one-time early-stop evaluation."""
    try:
        cold = row_pass_index(row) == 0
    except (TypeError, ValueError):
        return False
    return bool(
        cold
        and not row.get("external")
        and not row.get("cold_ineligible")
        and row.get("harness_error") not in NONSCORED_HARNESS_ERRORS
        and row.get("harness_error") != "workers_outlived_task"
    )


def row_matches_run(row: dict[str, Any], *, dry_run: bool, compass_model: str,
                    plan_reuse: bool, suite: str) -> bool:
    try:
        key = resume_key(row)
    except (TypeError, ValueError):
        return False
    return key[0] == bool(dry_run) and key[1] == compass_model and key[4] == bool(plan_reuse) and key[5] == suite


def early_stop_triggered_row(rows: list[dict[str, Any]], *, dry_run: bool, compass_model: str,
                             plan_reuse: bool, suite: str) -> dict[str, Any] | None:
    for row in rows:
        if row.get("runner_status") == "early_stop" and row_matches_run(
            row, dry_run=dry_run, compass_model=compass_model, plan_reuse=plan_reuse, suite=suite
        ):
            return row
    return None


def early_stop_models(rows: list[dict[str, Any]]) -> list[str]:
    """Models with an early-stop-triggering row, in first-trigger order."""
    models: list[str] = []
    for row in rows:
        if row.get("runner_status") != "early_stop":
            continue
        model = str(row.get("compass_model") or row.get("triager_model") or "")
        if model and model not in models:
            models.append(model)
    return models


def default_summary_path(out_path: Path) -> Path:
    return out_path.with_suffix(".summary.json")


def atomic_write_json(path: Path, value: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(json_safe(value), ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    tmp.replace(path)


def summarize_results_file(
    results_path: str | Path,
    *,
    summary_path: str | Path | None = None,
    suite_dir: str | Path | None = None,
    lock_path: str | Path | None = None,
    suite: str = "dev",
) -> dict[str, Any]:
    """Reconstruct a summary from an existing results JSONL without running any task."""
    path = Path(results_path).resolve()
    metadata, rows, _had_content, store_events, started_rows = load_existing_output(path)
    if metadata is None:
        raise RuntimeError(f"cannot summarize {path}: missing trusted run metadata row")
    _config, resolved_suite_dir, resolved_lock_path = resolve_artifact_paths(suite, suite_dir, lock_path)
    artifacts = load_verified_artifacts(resolved_suite_dir, resolved_lock_path, suite=suite)
    metadata_suite = suite_tag(metadata)
    if metadata_suite != artifacts["suite_name"]:
        raise RuntimeError(
            f"cannot summarize {path}: metadata suite {metadata_suite!r} does not match selected suite {suite!r}"
        )
    if metadata.get("suite_sha256") != artifacts.get("suite_sha256"):
        raise RuntimeError(f"cannot summarize {path}: suite hash does not match the locked suite")
    suite_document = artifacts["suite"]
    models = [str(model) for model in metadata.get("compass_models") or metadata.get("triager_models") or []]
    leaf_model = str(metadata.get("leaf_model") or DEFAULT_LEAF_MODEL)
    completed = {resume_key(row) for row in rows}
    selected_ids = list(dict.fromkeys(str(row.get("task_id") or "") for row in rows if row.get("task_id")))
    model_summaries: dict[str, Any] = {}
    for model in models:
        rows_for_model: list[dict[str, Any]] = []
        seen: set[tuple[bool, str, str, int, bool, str]] = set()
        for row in rows:
            key = resume_key(row)
            if key[1] != model or key in seen:
                continue
            seen.add(key)
            rows_for_model.append(row)
        model_summaries[model] = summarize_rows(
            rows_for_model, compass_model=model, leaf_model=leaf_model, suite=metadata_suite
        )
        model_summaries[model]["tasks_selected"] = len(selected_ids)
    out_summary_path = Path(summary_path).resolve() if summary_path else default_summary_path(path)
    summary = {
        "suite": metadata_suite,
        "suite_id": suite_document.get("suite_id"), "suite_version": suite_document.get("version"),
        "created_at": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
        "complete": bool(metadata_selected_unit_keys(metadata)) and metadata_selected_unit_keys(metadata) <= completed,
        "reconstructed_from_results": True,
        "dry_run": bool(metadata.get("dry_run")),
        "selection": {"mode": "reconstructed", "task_ids": selected_ids},
        "compass_models": models, "leaf_model": leaf_model,
        "results_jsonl": str(path), "summary_json": str(out_summary_path), "work_root": str(path.parent),
        "store_dirs": dict(metadata.get("store_dirs") or {}), "store_events_this_invocation": store_events,
        "ledger": metadata.get("ledger"), "cap_usd": metadata.get("cap_usd"),
        "claude_ledger": metadata.get("claude_ledger"), "claude_cap_usd": metadata.get("claude_cap_usd"),
        "anthropic_ledger": metadata.get("anthropic_ledger"), "anthropic_cap_usd": metadata.get("anthropic_cap_usd"),
        "max_wall_s": metadata.get("max_wall_s"), "hard_max_wall_s": metadata.get("hard_max_wall_s"),
        "repeat": metadata.get("repeat"), "plan_reuse": bool(metadata.get("plan_reuse", True)),
        "baseline_commit": metadata.get("baseline_commit", BASELINE_COMMIT), "run_metadata": metadata,
        "resume": False, "rows_written_this_invocation": 0, "runner_wall_s": 0.0,
        "seeded_stores": {}, "models": model_summaries,
    }
    stopped_models = early_stop_models(rows)
    if stopped_models:
        summary["status"] = "early_stop"
        summary["early_stop_models"] = stopped_models
    atomic_write_json(out_summary_path, summary)
    return summary


def run_evaluation(args: argparse.Namespace, triage_fn: Callable[..., Any] | None = None) -> dict[str, Any]:
    """Run the selected locked suite and return the machine-readable summary."""
    suite_name = str(getattr(args, "suite", "dev") or "dev")
    args.suite = suite_name
    if args.model_compare and suite_name != "dev":
        raise ValueError("--model-compare applies only to the dev suite")
    config, suite_dir, lock_path = resolve_artifact_paths(
        suite_name,
        getattr(args, "suite_dir", ""),
        getattr(args, "lock_path", ""),
    )
    default_dir = Path(config["directory"]).resolve()
    default_lock = (default_dir / str(config["manifest_file"])).resolve()
    if not args.dry_run and (suite_dir != default_dir or lock_path != default_lock):
        raise RuntimeError("live mode does not accept alternate suite or lock-manifest paths")

    artifacts = load_verified_artifacts(suite_dir, lock_path, suite=suite_name)
    suite = artifacts["suite"]
    grade_fn = artifacts["grade_run"]
    if not callable(grade_fn):
        raise RunnerLockError("trusted grader module does not export a callable grade_run")

    args.cap_usd = validate_cap_usd(args.cap_usd)
    args.claude_cap_usd = validate_positive_finite(args.claude_cap_usd, "--claude-cap-usd")
    args.anthropic_cap_usd = validate_nonnegative_finite(args.anthropic_cap_usd, "--anthropic-cap-usd")
    validate_early_stop_options(args)
    args.max_wall_s = validate_positive_finite(args.max_wall_s, "--max-wall-s")
    args.hard_max_wall_s = validate_positive_finite(args.hard_max_wall_s, "--hard-max-wall-s")
    if args.hard_max_wall_s < args.max_wall_s:
        raise ValueError("--hard-max-wall-s must be greater than or equal to --max-wall-s")
    if args.no_progress_turns < 1:
        raise ValueError("--no-progress-turns must be a positive integer")
    if args.repeat < 0:
        raise ValueError("--repeat must be a non-negative integer")
    tasks = select_tasks(suite, args.tasks, args.model_compare)
    compass_models = list(args.compass_model or [DEFAULT_COMPASS_MODEL])
    if len(set(compass_models)) != len(compass_models):
        raise ValueError("duplicate --compass-model values are not supported in one output file")

    work_root = Path(args.work).resolve() if args.work else Path(
        tempfile.mkdtemp(prefix="atlas-compass-eval-")
    ).resolve()
    work_root.mkdir(parents=True, exist_ok=True)
    out_path = Path(args.out).resolve() if args.out else (work_root / "results.jsonl")
    summary_path = Path(args.summary).resolve() if args.summary else default_summary_path(out_path)

    if out_path.exists() and not args.resume:
        raise RuntimeError(f"refusing to overwrite existing results JSONL {out_path}; use --resume or a new --out")

    prior_metadata: dict[str, Any] | None = None
    prior_rows: list[dict[str, Any]] = []
    prior_store_events: list[dict[str, Any]] = []
    prior_started: list[dict[str, Any]] = []
    had_prior_content = False
    if args.resume:
        prior_metadata, prior_rows, had_prior_content, prior_store_events, prior_started = load_existing_output(
            out_path)

    resumed_store = bool(args.resume and had_prior_content)
    store_dirs: dict[str, Path] = {}
    if resumed_store:
        raw_store_dirs = prior_metadata.get("store_dirs") if prior_metadata else None
        if not isinstance(raw_store_dirs, dict):
            raw_store_dirs = {}
        for compass_model in compass_models:
            raw_dir = raw_store_dirs.get(compass_model)
            store_dirs[compass_model] = (
                Path(str(raw_dir)).resolve() if raw_dir else Path("__missing_resume_store__")
            )
    else:
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
        store_dirs = {
            compass_model: model_work_dir(work_root, model_index, compass_model, stamp)
            for model_index, compass_model in enumerate(compass_models)
        }

    metadata = build_run_metadata(
        dry_run=bool(args.dry_run),
        compass_models=compass_models,
        leaf_model=args.leaf_model,
        artifacts=artifacts,
        store_dirs=store_dirs,
        harness=harness_revision(),
        max_wall_s=args.max_wall_s,
        hard_max_wall_s=args.hard_max_wall_s,
        no_progress_turns=args.no_progress_turns,
        repeat=args.repeat,
        ledger=args.ledger,
        cap_usd=args.cap_usd,
        claude_ledger=args.claude_ledger,
        claude_cap_usd=args.claude_cap_usd,
        anthropic_ledger=args.anthropic_ledger,
        anthropic_cap_usd=args.anthropic_cap_usd,
        early_stop_after_frac=args.early_stop_after_frac,
        early_stop_min_pass_rate=args.early_stop_min_pass_rate,
        plan_reuse=not args.no_plan_reuse,
        selected_unit_list=selected_units(tasks, compass_models, repeat=args.repeat,
                                          dry_run=bool(args.dry_run), plan_reuse=not args.no_plan_reuse,
                                          suite=suite_name),
    )
    store_events: list[dict[str, Any]] = []
    seed_plan = {compass_model: True for compass_model in compass_models}
    if resumed_store:
        validate_resume_metadata(prior_metadata, metadata, out_path)
        prior_state = rows_dry_run_state(prior_rows)
        if prior_state is not None and prior_state is not bool(args.dry_run):
            raise RuntimeError(f"refusing to resume {out_path}: task rows have the opposite dry_run tag")
        store_dirs, seed_plan, store_events = plan_model_stores(
            compass_models=compass_models,
            recorded_dirs=store_dirs,
            store_events=prior_store_events,
            prior_rows=prior_rows,
            work_root=work_root,
            out_path=out_path,
            suite=suite_name,
        )

    completed = {resume_key(row) for row in prior_rows}
    interrupted = {resume_key(row) for row in prior_started} - completed
    out_path.parent.mkdir(parents=True, exist_ok=True)

    seed_info: dict[str, Any] = {}
    started = time.perf_counter()
    current_rows = list(prior_rows)

    def write_current_summary(complete: bool) -> dict[str, Any]:
        batch_state = rows_dry_run_state(current_rows)
        if batch_state is not None and batch_state is not bool(args.dry_run):
            raise RuntimeError("refusing to summarize rows whose dry_run tags do not match this invocation")
        selected_ids = {task["id"] for task in tasks}
        finished_units = {resume_key(row) for row in current_rows}
        selected_unit_keys = metadata_selected_unit_keys(metadata)
        all_units_finished = bool(selected_unit_keys) and selected_unit_keys <= finished_units
        model_summaries: dict[str, Any] = {}
        for model in compass_models:
            rows_for_model: list[dict[str, Any]] = []
            seen_keys: set[tuple[bool, str, str, int, bool, str]] = set()
            for row in current_rows:
                key = resume_key(row)
                if key[1] != model or row.get("task_id") not in selected_ids or key in seen_keys:
                    continue
                seen_keys.add(key)
                rows_for_model.append(row)
            model_summaries[model] = summarize_rows(
                rows_for_model, compass_model=model, leaf_model=args.leaf_model, suite=suite_name
            )
            model_summaries[model]["tasks_selected"] = len(tasks)
        summary = {
            "suite": suite_name,
            "suite_id": suite.get("suite_id"), "suite_version": suite.get("version"),
            "created_at": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
            "complete": bool(complete) and all_units_finished, "dry_run": bool(args.dry_run),
            "selection": {"mode": "model_compare" if args.model_compare else ("tasks" if args.tasks else "all"),
                          "task_ids": [task["id"] for task in tasks]},
            "compass_models": compass_models, "leaf_model": args.leaf_model,
            "results_jsonl": str(out_path), "summary_json": str(summary_path), "work_root": str(work_root),
            "store_dirs": {model: str(path) for model, path in store_dirs.items()},
            "store_events_this_invocation": store_events,
            "ledger": str(Path(args.ledger)), "cap_usd": args.cap_usd,
            "claude_ledger": str(Path(args.claude_ledger)), "claude_cap_usd": args.claude_cap_usd,
            "anthropic_ledger": str(Path(args.anthropic_ledger)), "anthropic_cap_usd": args.anthropic_cap_usd,
            "max_wall_s": args.max_wall_s, "hard_max_wall_s": args.hard_max_wall_s,
            "repeat": args.repeat, "plan_reuse": not args.no_plan_reuse, "baseline_commit": BASELINE_COMMIT,
            "run_metadata": metadata, "resume": bool(args.resume),
            "rows_written_this_invocation": len(current_rows) - len(prior_rows),
            "runner_wall_s": round(time.perf_counter() - started, 3),
            "seeded_stores": seed_info, "models": model_summaries,
        }
        stopped_models = early_stop_models(current_rows)
        if stopped_models:
            summary["status"] = "early_stop"
            summary["early_stop_models"] = stopped_models
        atomic_write_json(summary_path, summary)
        return summary

    def note_completed_row(row: dict[str, Any]) -> None:
        current_rows.append(row)
        write_current_summary(complete=False)

    with out_path.open("a", encoding="utf-8") as out_sink:
        for header in ([] if resumed_store else [metadata]) + store_events:
            out_sink.write(json.dumps(json_safe(header), ensure_ascii=False, separators=(",", ":")) + "\n")
            out_sink.flush()
        for compass_model in compass_models:
            model_rows, seed_info[compass_model] = execute_model_run(
                tasks,
                compass_model=compass_model,
                leaf_model=args.leaf_model,
                args=args,
                grade_fn=grade_fn,
                out_sink=out_sink,
                model_work=store_dirs[compass_model],
                seed_store=seed_plan[compass_model],
                completed=completed,
                triage_fn=triage_fn,
                interrupted=interrupted,
                row_callback=note_completed_row,
                prior_rows=prior_rows,
            )

    return write_current_summary(complete=True)


def parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(description=__doc__)
    selection = ap.add_mutually_exclusive_group()
    selection.add_argument("--tasks", default="", help="comma-separated locked task ids to run")
    selection.add_argument("--model-compare", action="store_true",
                           help="run the dev suite's model_compare_task_ids slice")
    ap.add_argument("--suite", choices=sorted(TRUSTED_SUITES), default="dev",
                    help="trusted evaluation suite to run (default: dev)")
    ap.add_argument(
        "--compass-model", "--triager-model",
        action="append",
        default=None,
        dest="compass_model",
        help=f"compass model spec; repeat for model comparison (default: {DEFAULT_COMPASS_MODEL})",
    )
    ap.add_argument("--leaf-model", default=DEFAULT_LEAF_MODEL, help=f"leaf model spec (default: {DEFAULT_LEAF_MODEL})")
    ap.add_argument("--max-wall-s", type=float, default=600.0, help="base per-task wall budget passed to triage (default: 600)")
    ap.add_argument("--hard-max-wall-s", type=float, default=1500.0,
                    help="absolute per-task wall ceiling passed to triage (default: 1500)")
    ap.add_argument("--no-progress-turns", type=int, default=4,
                    help="stop after this many consecutive planner turns without new progress (default: 4)")
    ap.add_argument("--repeat", type=int, default=0,
                    help="warm repeat passes over the selected tasks on the same isolated store (default: 0)")
    ap.add_argument("--no-plan-reuse", action="store_true",
                    help="disable goal-level verified plan replay (default: enabled)")
    ap.add_argument("--out", default="", help="results JSONL path (default: <work>/results.jsonl)")
    ap.add_argument("--summarize", default="", metavar="RESULTS_JSONL",
                    help="rebuild the summary from an existing results JSONL without running tasks")
    ap.add_argument("--summary", default="", help="summary JSON path (default: <out stem>.summary.json)")
    ap.add_argument("--resume", action="store_true", help="resume only when all run metadata matches exactly")
    ap.add_argument("--dry-run", action="store_true", help="use a fake offline triage function; no network or model calls")
    ap.add_argument("--work", default="", help="parent directory for isolated per-model stores (default: fresh temp dir)")
    ap.add_argument("--ledger", default=str(DEFAULT_LEDGER), help="run-specific OpenAI ledger path")
    ap.add_argument("--cap-usd", type=float, default=MAX_CAP_USD, help="OpenAI run cap; must be in (0, 45]")
    ap.add_argument("--claude-ledger", default=str(DEFAULT_CLAUDE_LEDGER), help="run-specific Claude ledger path")
    ap.add_argument(
        "--claude-cap-usd",
        type=float,
        default=DEFAULT_CLAUDE_CAP_USD,
        help=f"Claude subscription ledger cap (default: {DEFAULT_CLAUDE_CAP_USD:.0f})",
    )
    ap.add_argument("--anthropic-ledger", default=str(DEFAULT_ANTHROPIC_LEDGER),
                    help="run-specific Anthropic API ledger path")
    ap.add_argument("--anthropic-cap-usd", type=float, default=DEFAULT_ANTHROPIC_CAP_USD,
                    help=f"Anthropic API run cap (default: {DEFAULT_ANTHROPIC_CAP_USD:.0f})")
    ap.add_argument("--early-stop-after-frac", type=float, default=None,
                    help="evaluate the cold-pass safety gate once this fraction of selected tasks has scored")
    ap.add_argument("--early-stop-min-pass-rate", type=float, default=None,
                    help="stop the model run when the one-time cold-pass gate is below this pass rate")
    # Test hooks: production use should leave both unset so the selected suite's registry paths are used.
    ap.add_argument("--suite-dir", default="", help=argparse.SUPPRESS)
    ap.add_argument("--lock-path", default="", help=argparse.SUPPRESS)
    ap.add_argument("--repo-root", default=str(REPO_ROOT), help=argparse.SUPPRESS)
    return ap


def main(argv: list[str] | None = None) -> dict[str, Any]:
    args = parser().parse_args(argv)
    try:
        if args.summarize:
            summary = summarize_results_file(args.summarize, summary_path=args.summary or None,
                                             suite_dir=args.suite_dir, lock_path=args.lock_path, suite=args.suite)
        else:
            summary = run_evaluation(args)
    except (ValueError, RuntimeError) as exc:
        print(f"run_compass_eval: error: {exc}", file=sys.stderr)
        raise SystemExit(2) from exc
    print(json.dumps(json_safe(summary), ensure_ascii=False, indent=2))
    return summary


if __name__ == "__main__":
    main()
