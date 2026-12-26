"""Suite-wide isolation. The shared spend ledger is never the developer's file."""

from __future__ import annotations

import os
import zlib

import pytest

from bench.budget import SpendLedger


@pytest.fixture(autouse=True)
def isolated_spend_ledger(tmp_path, monkeypatch):
    path = tmp_path / "cu-spend.json"
    ledger = SpendLedger.seed(path)
    ledger.save()
    monkeypatch.setenv("CU_SPEND_LEDGER", str(path))
    return path


@pytest.fixture(autouse=True)
def isolated_openai_spend_ledger(tmp_path, monkeypatch):
    path = tmp_path / "openai-spend-20261117.json"
    monkeypatch.setenv("CU_OPENAI_SPEND_LEDGER", str(path))
    return path


@pytest.hookimpl(trylast=True)
def pytest_collection_modifyitems(config, items):
    """CI runs the suite in parts: TEST_SHARD="2/5" keeps the tests of part 2.

    The part follows from the test's own name, so each test is in exactly one part whatever order it is collected in.
    """
    shard = os.environ.get("TEST_SHARD")
    if not shard:
        return
    part, parts = map(int, shard.split("/"))
    if not 1 <= part <= parts:
        raise pytest.UsageError(f"TEST_SHARD={shard}: the part must be between 1 and {parts}")
    mine, others = [], []
    for item in items:
        (mine if zlib.crc32(item.nodeid.encode()) % parts == part - 1 else others).append(item)
    config.hook.pytest_deselected(items=others)
    items[:] = mine
