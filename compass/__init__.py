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

from collections.abc import Iterator
from importlib import import_module
import os
from typing import TYPE_CHECKING, Any, Callable

if TYPE_CHECKING:
    from atlas.compass.pageweb import BrowserChoice
    from compass.act_runner import LiveActionSession
    from compass.approvals import (
        ApprovalError,
        ApprovalPreview,
        ApprovalToken,
        CommitOutcome,
        attachment_metadata,
        capture_commit_preview,
        reconcile_by_readback,
    )
    from compass.browser_use import Agent, CompassAgent, CompassHistory, HandoffContext, validate_fallback_outcome
    from compass.engine import Compass, CompassResult, start
    from compass.evidence import (
        ComparisonResult,
        DatasetEvidence,
        EvidenceRecord,
        MoneyValue,
        ProvenanceRef,
        RefusalError,
        compare_datasets,
        compute_delivered_total,
        deduplicate_records,
        load_csv_evidence,
        load_html_table_evidence,
        load_json_evidence,
        parse_money,
    )
    from compass.store import CompassStore, default_db_path
    from compass.verify import PageEvidence
    from compass.visual import (
        ArmSummary,
        ReplayComparison,
        VisualClickResult,
        VisualCrop,
        VisualError,
        VisualLease,
        capture_visual_crop,
        capture_visual_lease,
        click_at_with_lease,
        compare_cold_warm,
        summarize_arm,
    )

# Loaded on first use so importing ``compass.mcp_server`` or ``compass.told`` does not drag in BeautifulSoup, engine, or visual code.
_WHERE: dict[str, str] = {
    "BrowserChoice": "atlas.compass.pageweb",
    "LiveActionSession": "compass.act_runner",
    **dict.fromkeys(("ApprovalError", "ApprovalPreview", "ApprovalToken", "CommitOutcome", "attachment_metadata", "capture_commit_preview", "reconcile_by_readback"), "compass.approvals"),
    **dict.fromkeys(("Agent", "CompassAgent", "CompassHistory", "HandoffContext", "validate_fallback_outcome"), "compass.browser_use"),
    **dict.fromkeys(("Compass", "CompassResult", "start"), "compass.engine"),
    **dict.fromkeys(("ComparisonResult", "DatasetEvidence", "EvidenceRecord", "MoneyValue", "ProvenanceRef", "RefusalError", "compare_datasets", "compute_delivered_total", "deduplicate_records", "load_csv_evidence", "load_html_table_evidence", "load_json_evidence", "parse_money"), "compass.evidence"),
    **dict.fromkeys(("CompassStore", "default_db_path"), "compass.store"),
    "PageEvidence": "compass.verify",
    **dict.fromkeys(("ArmSummary", "ReplayComparison", "VisualClickResult", "VisualCrop", "VisualError", "VisualLease", "capture_visual_crop", "capture_visual_lease", "click_at_with_lease", "compare_cold_warm", "summarize_arm"), "compass.visual"),
}


def __getattr__(name: str) -> Any:
    mod = _WHERE.get(name)
    if mod is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    globals()[name] = value = getattr(import_module(mod), name)
    return value


def __dir__() -> list[str]:
    return sorted(set(globals()) | set(__all__))

__version__ = "1.2.0"

__all__ = [
    "Agent",
    "ApprovalError",
    "ApprovalPreview",
    "ApprovalToken",
    "ArmSummary",
    "BrowserChoice",
    "CommitOutcome",
    "act",
    "act_each",
    "watch",
    "attachment_metadata",
    "capture_commit_preview",
    "capture_visual_crop",
    "capture_visual_lease",
    "click_at_with_lease",
    "Compass",
    "CompassAgent",
    "CompassHistory",
    "CompassResult",
    "CompassStore",
    "ComparisonResult",
    "DatasetEvidence",
    "EvidenceRecord",
    "HandoffContext",
    "LiveActionSession",
    "MoneyValue",
    "PageEvidence",
    "ProvenanceRef",
    "RefusalError",
    "ReplayComparison",
    "VisualClickResult",
    "VisualCrop",
    "VisualError",
    "VisualLease",
    "__version__",
    "compare_cold_warm",
    "compare_datasets",
    "compute_delivered_total",
    "deduplicate_records",
    "default_db_path",
    "format_stats",
    "load_csv_evidence",
    "load_html_table_evidence",
    "load_json_evidence",
    "parse_money",
    "reconcile_by_readback",
    "reset_stats",
    "run",
    "session",
    "start",
    "stats",
    "summarize_arm",
    "validate_fallback_outcome",
]

def run(
    task: str,
    start_url: str = "",
    *,
    db_path: str | os.PathLike | None = None,
    model: str = "gpt-6.2-sol",
    effort: str = "medium",
    fallback: bool = True,
    learn: bool = True,
    commit_approved: bool = False,
    max_time_s: float = 150.0,
    api_key: str | None = None,
    headless: bool = True,
    browser: str | BrowserChoice = "",
) -> CompassResult:
    """Run a web task with Compass v1.

    Returns a verified answer read fresh from the live page with evidence, or falls
    back automatically to stock Browser Use (and learns a reusable skill for next time).
    """
    from compass.engine import Compass

    eng = Compass(db_path=db_path, model=model, effort=effort, api_key=api_key, headless=headless, browser=browser)
    try:
        return eng.run(
            task,
            start_url,
            fallback=fallback,
            learn=learn,
            commit_approved=commit_approved,
            max_time_s=max_time_s,
        )
    finally:
        eng.close()


def act(
    task: str,
    start_url: str = "",
    *,
    db_path: str | os.PathLike | None = None,
    model: str = "gpt-6.2-sol",
    commit_approved: bool = False,
    fallback: bool = True,
    learn: bool = True,
    max_time_s: float = 180.0,
    api_key: str | None = None,
    headless: bool = True,
    browser: str | BrowserChoice = "",
    session: str = "",
    confirm: Callable[[dict[str, Any]], bool] | None = None,
    enable_vision: bool = False,
    download_dir: str | os.PathLike | None = None,
    picture: str | os.PathLike | None = None,
) -> CompassResult:
    """Do a task on a site: click, type, choose. Repeats replay the saved steps with no model call.

    Anything that sends data (submitting a form, adding to a server-side cart) needs ``commit_approved=True``.
    ``session`` names a sign-in saved with ``compass login``: the run starts signed in to the site.
    ``confirm`` is called before each step that buys, pays, posts, sends, deletes or books; only ``True`` lets it go on.
    ``headless=False`` shows the browser while it works. ``browser`` is "chrome", "msedge", the address of a running browser, or a
    ``BrowserChoice``, which also sets the language, time zone and location that pages see.
    ``download_dir``: keep downloaded files there (their paths are in ``metadata["downloads"]``); else they are read and deleted.
    ``picture``: save the page that shows the answer to this file (.png, .jpg or .pdf).
    """
    from compass.engine import Compass

    eng = Compass(db_path=db_path, model=model, api_key=api_key, headless=headless, browser=browser)
    try:
        return eng.act(task, start_url, commit_approved=commit_approved, fallback=fallback, learn=learn, max_time_s=max_time_s,
                       session=session, confirm=confirm, enable_vision=enable_vision, download_dir=download_dir, picture=picture)
    finally:
        eng.close()


def act_each(
    task: str,
    things: Any,
    start_url: str = "",
    *,
    db_path: str | os.PathLike | None = None,
    model: str = "gpt-6.2-sol",
    api_key: str | None = None,
    headless: bool = True,
    browser: str | BrowserChoice = "",
    **how: Any,
) -> list[CompassResult]:
    """The same reading task for many things, a few at a time: ``act_each("... the price of {product}", ["Kettle", "Toaster"], url)``.

    See ``Compass.act_each``."""
    from compass.engine import Compass

    eng = Compass(db_path=db_path, model=model, api_key=api_key, headless=headless, browser=browser)
    try:
        return eng.act_each(task, things, start_url, **how)
    finally:
        eng.close()


def watch(
    task: str,
    start_url: str = "",
    *,
    db_path: str | os.PathLike | None = None,
    model: str = "gpt-6.2-sol",
    api_key: str | None = None,
    headless: bool = True,
    browser: str | BrowserChoice = "",
    **how: Any,
) -> Iterator[CompassResult]:
    """Look again every so often and give each new answer: ``for r in watch("the price of the kettle", url, every_s=3600): ...``.

    See ``compass.watching.watch``."""
    from compass import watching
    from compass.engine import Compass

    eng = Compass(db_path=db_path, model=model, api_key=api_key, headless=headless, browser=browser)
    try:
        yield from watching.watch(eng, task, start_url, **how)
    finally:
        eng.close()


def session(
    start_url: str,
    *,
    db_path: str | os.PathLike | None = None,
    model: str = "gpt-6.2-sol",
    commit_approved: bool = False,
    max_time_s: float = 600.0,
    api_key: str | None = None,
    headless: bool = True,
    browser: str | BrowserChoice = "",
    session_name: str = "",
    expected_account: str = "",
    confirm: Callable[[dict[str, Any]], bool] | None = None,
    download_dir: str | os.PathLike | None = None,
    enable_vision: bool = False,
) -> LiveActionSession:
    """Open a stateful multi-turn browser session (use as a context manager: ``with compass.session(url) as s:``)."""
    from compass.act_runner import LiveActionSession
    from compass.engine import Compass

    eng = Compass(db_path=db_path, model=model, api_key=api_key, headless=headless, browser=browser)
    try:
        return LiveActionSession(
            eng,
            start_url,
            commit_approved=commit_approved,
            session=session_name,
            expected_account=expected_account,
            confirm=confirm,
            max_time_s=max_time_s,
            download_dir=download_dir,
            enable_vision=enable_vision,
            owns_engine=True,
        )
    except Exception:
        eng.close()
        raise


def stats(db_path: str | os.PathLike | None = None) -> dict[str, Any]:
    """Return local reuse hit count, learned skills, and estimated time & cost saved."""
    from compass.store import CompassStore

    store = CompassStore(db_path)
    try:
        return store.stats()
    finally:
        store.close()


def reset_stats(db_path: str | os.PathLike | None = None) -> None:
    """Clear run telemetry counters (keeps learned skills intact)."""
    from compass.store import CompassStore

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
