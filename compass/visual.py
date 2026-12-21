"""Bounded visual/canvas interaction and cold-vs-warm replay evaluation for Compass.

Shift-left principles:
- Coordinate clicks are a last resort for `<canvas>` / non-DOM visual widgets, NEVER blind guesses.
- Every coordinate click requires a live ``VisualLease`` (URL, viewport size, scroll offset, and element
  bounding box) verified immediately before clicking; any layout shift aborts before touching the mouse.
- Every coordinate click must be inside the leased visual region and must produce a verifiable post-action
  change (DOM change or cropped-region pixel hash change), else it fails closed as ``unverified_click``.
- Cold and warm replay evaluations are reported separately with mean/median/p90 latency, wrong-answer count,
  invalid-run count, and net speedup including misses.
"""
from __future__ import annotations

import base64
import contextlib
import hashlib
import math
import re
import statistics
from dataclasses import dataclass, field
from typing import Any

MAX_CROP_BYTES = 180_000
DEFAULT_LEASE_TOL_PX = 2.0

_XY_RE = re.compile(
    r"^\s*(?:x\s*=\s*)?(-?\d+(?:\.\d+)?)\s*[,;\s]\s*(?:y\s*=\s*)?(-?\d+(?:\.\d+)?)\s*$",
    re.I,
)

_LEASE_JS = """(selector) => {
  const vw = window.innerWidth || document.documentElement.clientWidth || 0;
  const vh = window.innerHeight || document.documentElement.clientHeight || 0;
  const sx = window.scrollX || window.pageXOffset || 0;
  const sy = window.scrollY || window.pageYOffset || 0;
  const domCount = document.body ? document.body.getElementsByTagName('*').length : 0;
  let rect = null;
  if (selector) {
    let el = null;
    try { el = document.querySelector(selector); } catch (err) { el = null; }
    if (el) {
      const r = el.getBoundingClientRect();
      if (r.width > 0 && r.height > 0) {
        rect = [r.x, r.y, r.width, r.height];
      }
    }
  }
  return { url: location.href, vw, vh, sx, sy, dom_count: domCount, rect };
}"""


class VisualError(RuntimeError):
    """Structured fail-closed error for visual/canvas capture or coordinate interaction."""

    def __init__(self, code: str, message: str, *, detail: dict[str, Any] | None = None):
        super().__init__(f"{code}: {message}")
        self.code = code
        self.message = message
        self.detail = dict(detail or {})


@dataclass(frozen=True)
class VisualLease:
    """Layout lease captured at observation time and re-verified immediately before coordinate clicking."""

    url: str
    viewport_w: int
    viewport_h: int
    scroll_x: float
    scroll_y: float
    region_rect: tuple[float, float, float, float]  # (x, y, width, height) in viewport px
    selector: str = ""
    dom_count: int = 0
    label: str = ""

    def contains(self, x: float, y: float) -> bool:
        rx, ry, rw, rh = self.region_rect
        return rw > 0 and rh > 0 and (rx <= x <= rx + rw) and (ry <= y <= ry + rh)

    def check_valid(self, live: "VisualLease", *, tol_px: float = DEFAULT_LEASE_TOL_PX) -> str:
        """Return empty string if live layout matches this lease within tolerance, else a concise reason."""
        if (self.url or "") != (live.url or ""):
            return f"page URL changed from {self.url!r} to {live.url!r}"
        if self.viewport_w != live.viewport_w or self.viewport_h != live.viewport_h:
            return (
                f"viewport resized from {self.viewport_w}x{self.viewport_h} "
                f"to {live.viewport_w}x{live.viewport_h}"
            )
        if abs(self.scroll_x - live.scroll_x) > tol_px or abs(self.scroll_y - live.scroll_y) > tol_px:
            return (
                f"scroll offset shifted from ({self.scroll_x:.1f},{self.scroll_y:.1f}) "
                f"to ({live.scroll_x:.1f},{live.scroll_y:.1f})"
            )
        lx, ly, lw, lh = live.region_rect
        if lw <= 0 or lh <= 0:
            return f"visual region {self.selector or self.label!r} is no longer visible"
        rx, ry, rw, rh = self.region_rect
        if (
            abs(rx - lx) > tol_px
            or abs(ry - ly) > tol_px
            or abs(rw - lw) > tol_px
            or abs(rh - lh) > tol_px
        ):
            return (
                f"visual region moved/resized from ({rx:.1f},{ry:.1f},{rw:.1f}x{rh:.1f}) "
                f"to ({lx:.1f},{ly:.1f},{lw:.1f}x{lh:.1f})"
            )
        return ""

    def to_dict(self) -> dict[str, Any]:
        rx, ry, rw, rh = self.region_rect
        return {
            "url": self.url,
            "viewport": [self.viewport_w, self.viewport_h],
            "scroll": [round(self.scroll_x, 1), round(self.scroll_y, 1)],
            "region_rect": [round(rx, 1), round(ry, 1), round(rw, 1), round(rh, 1)],
            "selector": self.selector,
            "label": self.label,
        }


@dataclass(frozen=True)
class VisualCrop:
    """Bounded cropped PNG of a visual region paired with its layout lease."""

    png_bytes: bytes
    sha256: str
    width: int
    height: int
    clip: dict[str, float]
    lease: VisualLease

    @property
    def data_url(self) -> str:
        return "data:image/png;base64," + base64.b64encode(self.png_bytes).decode("ascii")

    def to_dict(self) -> dict[str, Any]:
        return {
            "sha256": self.sha256,
            "bytes": len(self.png_bytes),
            "width": self.width,
            "height": self.height,
            "clip": {k: round(float(v), 1) for k, v in self.clip.items()},
            "lease": self.lease.to_dict(),
        }


@dataclass(frozen=True)
class VisualClickResult:
    """Outcome of a lease-verified coordinate click."""

    ok: bool
    x: float
    y: float
    verified_change: bool
    change_kind: str  # dom | pixels | dom+pixels | none
    before_sha256: str
    after_sha256: str
    before_url: str
    after_url: str
    lease: VisualLease
    error_code: str = ""
    error: str = ""


def parse_xy(value: str) -> tuple[float, float]:
    """Parse ``'x,y'`` (or ``'x=..., y=...'``) coordinate pairs cleanly."""
    m = _XY_RE.match(str(value or ""))
    if not m:
        raise VisualError("invalid_coords", f"click_at expects 'x,y' viewport coordinates, got {value!r}")
    x, y = float(m.group(1)), float(m.group(2))
    if not (math.isfinite(x) and math.isfinite(y)) or x < 0 or y < 0:
        raise VisualError("invalid_coords", f"coordinates must be finite and non-negative, got ({x}, {y})")
    return x, y


def capture_visual_lease(
    tab: Any,
    *,
    selector: str = "",
    region_rect: tuple[float, float, float, float] | None = None,
    label: str = "",
) -> VisualLease:
    """Capture a live layout lease from ``tab`` for ``selector`` (or explicit ``region_rect``)."""
    raw = tab.on(lambda page: page.evaluate(_LEASE_JS, selector or ""))
    rect = raw.get("rect")
    if rect is not None:
        r_tuple = (float(rect[0]), float(rect[1]), float(rect[2]), float(rect[3]))
    elif region_rect is not None and not selector:
        r_tuple = tuple(float(v) for v in region_rect)  # type: ignore[assignment]
    else:
        r_tuple = (0.0, 0.0, 0.0, 0.0)
    return VisualLease(
        url=str(raw.get("url") or ""),
        viewport_w=int(raw.get("vw") or 0),
        viewport_h=int(raw.get("vh") or 0),
        scroll_x=float(raw.get("sx") or 0.0),
        scroll_y=float(raw.get("sy") or 0.0),
        region_rect=r_tuple,
        selector=selector,
        dom_count=int(raw.get("dom_count") or 0),
        label=label,
    )


def _clamped_clip(rect: tuple[float, float, float, float], vw: int, vh: int) -> dict[str, float]:
    rx, ry, rw, rh = rect
    x0 = max(0.0, rx)
    y0 = max(0.0, ry)
    x1 = min(float(vw), rx + rw) if vw > 0 else rx + rw
    y1 = min(float(vh), ry + rh) if vh > 0 else ry + rh
    w = max(0.0, x1 - x0)
    h = max(0.0, y1 - y0)
    return {"x": x0, "y": y0, "width": w, "height": h}


def capture_visual_crop(
    tab: Any,
    *,
    selector: str = "",
    clip: dict[str, float] | None = None,
    label: str = "",
    max_bytes: int = MAX_CROP_BYTES,
) -> VisualCrop:
    """Capture a bounded cropped PNG of a visual/canvas region along with its live ``VisualLease``."""
    region_rect = (
        (float(clip["x"]), float(clip["y"]), float(clip["width"]), float(clip["height"]))
        if clip is not None
        else None
    )
    lease = capture_visual_lease(tab, selector=selector, region_rect=region_rect, label=label)
    box = _clamped_clip(lease.region_rect, lease.viewport_w, lease.viewport_h)
    if box["width"] < 2 or box["height"] < 2:
        raise VisualError(
            "capture_failed",
            f"visual region {selector or label!r} has empty visible clip {box}",
            detail={"lease": lease.to_dict()},
        )
    try:
        png = tab.on(lambda page: page.screenshot(type="png", clip=box, animations="disabled"))
    except Exception as exc:  # noqa: BLE001
        raise VisualError("capture_failed", f"screenshot failed: {exc}", detail={"clip": box}) from exc
    if not isinstance(png, (bytes, bytearray)) or not png:
        raise VisualError("capture_failed", "empty screenshot returned")
    raw_bytes = bytes(png)
    if len(raw_bytes) > max_bytes:
        raise VisualError(
            "capture_failed",
            f"cropped PNG ({len(raw_bytes)} bytes) exceeds max_bytes={max_bytes}",
            detail={"bytes": len(raw_bytes), "max_bytes": max_bytes, "clip": box},
        )
    digest = hashlib.sha256(raw_bytes).hexdigest()[:16]
    return VisualCrop(
        png_bytes=raw_bytes,
        sha256=digest,
        width=int(round(box["width"])),
        height=int(round(box["height"])),
        clip=box,
        lease=lease,
    )


def click_at_with_lease(
    tab: Any,
    x: float,
    y: float,
    *,
    lease: VisualLease,
    tol_px: float = DEFAULT_LEASE_TOL_PX,
    require_change: bool = True,
    settle_ms: int = 200,
) -> VisualClickResult:
    """Verify a visual layout lease, enforce region bounds, click ``(x, y)``, and require verifiable change.

    Raises ``VisualError`` with code:
    - ``layout_shifted``: URL, viewport, scroll, or element rect shifted since observation (aborts before click).
    - ``out_of_bounds``: ``(x, y)`` is outside the live leased region (aborts before click).
    - ``unverified_click``: click produced neither DOM change nor cropped pixel change (when ``require_change``).
    """
    live = capture_visual_lease(
        tab,
        selector=lease.selector,
        region_rect=None if lease.selector else lease.region_rect,
        label=lease.label,
    )
    drift = lease.check_valid(live, tol_px=tol_px)
    if drift:
        raise VisualError(
            "layout_shifted",
            f"refusing coordinate click because layout shifted: {drift}",
            detail={"expected": lease.to_dict(), "live": live.to_dict()},
        )
    if not live.contains(x, y):
        raise VisualError(
            "out_of_bounds",
            f"coordinate ({x:.1f}, {y:.1f}) is outside visual region {live.region_rect}",
            detail={"x": x, "y": y, "region_rect": list(live.region_rect)},
        )

    before_url, before_text = tab.state()
    before_clip = _clamped_clip(live.region_rect, live.viewport_w, live.viewport_h)
    before_crop = capture_visual_crop(
        tab,
        selector=live.selector,
        clip=None if live.selector else before_clip,
        label=live.label,
    )

    tab.on(lambda page: page.mouse.click(float(x), float(y)))
    tab.settle(quiet_ms=settle_ms)

    after_url, after_text = tab.state()
    dom_changed = (after_url != before_url) or (after_text != before_text)

    after_sha = before_crop.sha256
    pixels_changed = False
    if after_url == before_url:
        with contextlib.suppress(VisualError, Exception):
            after_crop = capture_visual_crop(
                tab,
                selector=live.selector,
                clip=None if live.selector else before_clip,
                label=live.label,
            )
            after_sha = after_crop.sha256
            pixels_changed = after_sha != before_crop.sha256

    if dom_changed and pixels_changed:
        change_kind = "dom+pixels"
    elif dom_changed:
        change_kind = "dom"
    elif pixels_changed:
        change_kind = "pixels"
    else:
        change_kind = "none"

    verified = dom_changed or pixels_changed
    if require_change and not verified:
        raise VisualError(
            "unverified_click",
            f"click_at({x:.1f}, {y:.1f}) produced neither DOM nor visual pixel change",
            detail={"x": x, "y": y, "before_sha256": before_crop.sha256, "after_sha256": after_sha},
        )
    return VisualClickResult(
        ok=True,
        x=float(x),
        y=float(y),
        verified_change=verified,
        change_kind=change_kind,
        before_sha256=before_crop.sha256,
        after_sha256=after_sha,
        before_url=before_url,
        after_url=after_url,
        lease=live,
    )


# ---- Cold vs. Warm Replay Evaluation Discipline --------------------------------------------------------------------

@dataclass(frozen=True)
class ArmSummary:
    """Separated summary metrics for one benchmark arm (cold or warm)."""

    label: str
    total: int
    verified: int
    wrong: int
    abstained: int
    invalid_runs: int
    reused_hits: int
    pass_rate: float
    mean_s: float
    median_s: float
    p90_s: float
    total_s: float
    model_calls: int
    total_usd: float

    def to_dict(self) -> dict[str, Any]:
        return {
            "label": self.label,
            "total": self.total,
            "verified": self.verified,
            "wrong": self.wrong,
            "abstained": self.abstained,
            "invalid_runs": self.invalid_runs,
            "reused_hits": self.reused_hits,
            "pass_rate": round(self.pass_rate, 4),
            "mean_s": round(self.mean_s, 3),
            "median_s": round(self.median_s, 3),
            "p90_s": round(self.p90_s, 3),
            "total_s": round(self.total_s, 3),
            "model_calls": self.model_calls,
            "total_usd": round(self.total_usd, 6),
        }


@dataclass(frozen=True)
class ReplayComparison:
    """Cold vs. warm comparison enforcing the Compass keep-shortcut gate (including misses)."""

    cold: ArmSummary
    warm: ArmSummary
    net_speedup_mean: float
    net_speedup_p90: float
    cost_savings_pct: float
    keep_shortcut: bool
    reasons: tuple[str, ...] = field(default_factory=tuple)

    def to_dict(self) -> dict[str, Any]:
        return {
            "cold": self.cold.to_dict(),
            "warm": self.warm.to_dict(),
            "net_speedup_mean": round(self.net_speedup_mean, 3),
            "net_speedup_p90": round(self.net_speedup_p90, 3),
            "cost_savings_pct": round(self.cost_savings_pct, 2),
            "keep_shortcut": self.keep_shortcut,
            "reasons": list(self.reasons),
        }


def _field(row: Any, name: str, default: Any = None) -> Any:
    if isinstance(row, dict):
        return row.get(name, default)
    return getattr(row, name, default)


def _p90(values: list[float]) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    idx = min(len(ordered) - 1, max(0, math.ceil(0.9 * len(ordered)) - 1))
    return ordered[idx]


def summarize_arm(label: str, rows: list[Any]) -> ArmSummary:
    """Summarize a list of CompassResult or dict records with mean, median, and p90 wall time."""
    total = len(rows)
    if total == 0:
        return ArmSummary(
            label=label, total=0, verified=0, wrong=0, abstained=0, invalid_runs=0, reused_hits=0,
            pass_rate=0.0, mean_s=0.0, median_s=0.0, p90_s=0.0, total_s=0.0, model_calls=0, total_usd=0.0,
        )
    verified = 0
    wrong = 0
    abstained = 0
    invalid_runs = 0
    reused_hits = 0
    times: list[float] = []
    calls = 0
    usd = 0.0
    for r in rows:
        status = str(_field(r, "status", "") or "").lower()
        correct = _field(r, "correct", None)
        if status == "invalid_run":
            invalid_runs += 1
        elif correct is False:
            wrong += 1
        elif correct is True or status in ("verified", "fallback"):
            verified += 1
        else:
            abstained += 1
        if bool(_field(r, "reused", False)):
            reused_hits += 1
        times.append(max(0.0, float(_field(r, "elapsed_s", 0.0) or 0.0)))
        calls += int(_field(r, "model_calls", 0) or 0)
        usd += float(_field(r, "usd", 0.0) or 0.0)
    return ArmSummary(
        label=label,
        total=total,
        verified=verified,
        wrong=wrong,
        abstained=abstained,
        invalid_runs=invalid_runs,
        reused_hits=reused_hits,
        pass_rate=verified / total,
        mean_s=statistics.mean(times),
        median_s=statistics.median(times),
        p90_s=_p90(times),
        total_s=sum(times),
        model_calls=calls,
        total_usd=usd,
    )


def compare_cold_warm(cold_results: list[Any], warm_results: list[Any]) -> ReplayComparison:
    """Compare cold vs. warm runs separately and enforce the roadmap keep-shortcut discipline.

    A shortcut is kept ONLY if it:
    1. Produces zero invalid runs,
    2. Does not lose verified completions (``warm.verified >= cold.verified``),
    3. Does not increase wrong answers (``warm.wrong <= cold.wrong``), and
    4. Achieves a net wall-time reduction on mean latency INCLUDING misses (``warm.mean_s < cold.mean_s``).
    """
    cold = summarize_arm("cold", list(cold_results))
    warm = summarize_arm("warm", list(warm_results))
    reasons: list[str] = []
    if cold.total == 0 or warm.total == 0:
        reasons.append("missing cold or warm records")
    if cold.total != warm.total:
        reasons.append(f"unpaired task counts: cold={cold.total} vs warm={warm.total}")
    if warm.invalid_runs > 0:
        reasons.append(f"warm arm recorded {warm.invalid_runs} invalid_run(s)")
    if warm.verified < cold.verified:
        reasons.append(f"warm arm lost verified completions ({warm.verified}/{warm.total} < {cold.verified}/{cold.total})")
    if warm.wrong > cold.wrong:
        reasons.append(f"warm arm increased wrong answers ({warm.wrong} > {cold.wrong})")
    speedup_mean = (cold.mean_s / warm.mean_s) if warm.mean_s > 0 else (float("inf") if cold.mean_s > 0 else 1.0)
    speedup_p90 = (cold.p90_s / warm.p90_s) if warm.p90_s > 0 else (float("inf") if cold.p90_s > 0 else 1.0)
    if cold.mean_s > 0 and warm.mean_s >= cold.mean_s:
        reasons.append(f"no net mean speedup including misses (cold={cold.mean_s:.3f}s, warm={warm.mean_s:.3f}s)")
    cost_savings_pct = ((cold.total_usd - warm.total_usd) / cold.total_usd * 100.0) if cold.total_usd > 0 else 0.0
    return ReplayComparison(
        cold=cold,
        warm=warm,
        net_speedup_mean=speedup_mean,
        net_speedup_p90=speedup_p90,
        cost_savings_pct=cost_savings_pct,
        keep_shortcut=not reasons,
        reasons=tuple(reasons),
    )


__all__ = [
    "ArmSummary",
    "DEFAULT_LEASE_TOL_PX",
    "MAX_CROP_BYTES",
    "ReplayComparison",
    "VisualClickResult",
    "VisualCrop",
    "VisualError",
    "VisualLease",
    "capture_visual_crop",
    "capture_visual_lease",
    "click_at_with_lease",
    "compare_cold_warm",
    "parse_xy",
    "summarize_arm",
]
