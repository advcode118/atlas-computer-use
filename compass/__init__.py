"""Compass v1 — make browser agents faster and cheaper on sites they've seen before,
without adding wrong answers.

Quickstart:
    import compass
    res = compass.run("What is the latest version of rails?", "https://rubygems.org/")
    print(res.answer, res.source, res.elapsed_s)
    print(compass.format_stats())

Drop-in Browser Use wrapper:
    from compass import CompassAgent as Agent
"""
from __future__ import annotations

import os
from typing import Any

from compass.browser_use import Agent, CompassAgent, CompassHistory
from compass.engine import Compass, CompassResult, start
from compass.store import CompassStore, default_db_path
from compass.verify import PageEvidence

__version__ = "1.0.0"

__all__ = [
    "Agent",
    "Compass",
    "CompassAgent",
    "CompassHistory",
    "CompassResult",
    "CompassStore",
    "PageEvidence",
    "__version__",
    "default_db_path",
    "format_stats",
    "reset_stats",
    "run",
    "start",
    "stats",
]

_DEFAULT_ENGINES: dict[tuple[str, str, str], Compass] = {}


def _engine_for(db_path: str | os.PathLike | None, model: str, effort: str, api_key: str | None) -> Compass:
    resolved = str(db_path) if db_path is not None else str(default_db_path())
    key = (resolved, model, effort)
    if api_key:
        return Compass(db_path=resolved, model=model, effort=effort, api_key=api_key)
    eng = _DEFAULT_ENGINES.get(key)
    if eng is None:
        eng = Compass(db_path=resolved, model=model, effort=effort)
        _DEFAULT_ENGINES[key] = eng
    return eng


def run(
    task: str,
    start_url: str = "",
    *,
    db_path: str | os.PathLike | None = None,
    model: str = "gpt-6.1-sol",
    effort: str = "medium",
    fallback: bool = True,
    learn: bool = True,
    commit_approved: bool = False,
    max_time_s: float = 150.0,
    api_key: str | None = None,
    headless: bool = True,
) -> CompassResult:
    """Run a web task with Compass v1.

    Returns a verified answer read fresh from the live page with evidence, or falls
    back automatically to stock Browser Use (and learns a reusable skill for next time).
    """
    eng = _engine_for(db_path, model, effort, api_key)
    eng.headless = headless
    return eng.run(
        task,
        start_url,
        fallback=fallback,
        learn=learn,
        commit_approved=commit_approved,
        max_time_s=max_time_s,
    )


def stats(db_path: str | os.PathLike | None = None) -> dict[str, Any]:
    """Return local reuse hit count, learned skills, and estimated time & cost saved."""
    store = CompassStore(db_path)
    try:
        return store.stats()
    finally:
        store.close()


def reset_stats(db_path: str | os.PathLike | None = None) -> None:
    """Clear run telemetry counters (keeps learned skills intact)."""
    store = CompassStore(db_path)
    try:
        store.reset_stats()
    finally:
        store.close()


def format_stats(data: dict[str, Any] | None = None, *, db_path: str | os.PathLike | None = None) -> str:
    """Render a compact human-readable stats summary."""
    s = data if data is not None else stats(db_path)
    rate_pct = s["reuse_rate"] * 100.0
    lines = [
        f"Compass stats ({s['db_path']})",
        f"  Skills learned : {s['skills_learned']} across {s['sites_known']} site(s)",
        f"  Runs           : {s['total_runs']} total | {s['reuse_hits']} reuse hits ({rate_pct:.1f}%) | {s['fallback_runs']} fallbacks",
        f"  Speed          : reuse avg {s['avg_reuse_s']:.2f}s vs cold avg {s['avg_cold_s']:.2f}s",
        f"  Est. saved     : {s['est_time_saved_s']:.1f}s wall time | ${s['est_usd_saved']:.4f} USD (total spent: ${s['total_usd']:.4f})",
    ]
    return "\n".join(lines)
