"""Escalation records for the ATLAS_LOOK ladder (RSI data collection).

INTERFACE CONTRACT (agreed before the build; the ladder in scriptgen/look.py calls only this):

    record = EscalationRecord(site=..., task=..., task_id=..., reason=..., ...)
    record_escalation(record)            # append one JSON line; never raises
    load_escalations(paths)              # -> list[dict], skips bad lines

Fields (all JSON-serialisable; ``to_dict()`` gives the on-disk shape, ``schema`` = SCHEMA_VERSION):
    task_id      str          eval task id if known, else ""
    site         str          host, e.g. "docs.unity.com"
    task         str          task text
    reason       str          one of REASONS (why the ladder escalated past rung 1)
    reason_detail str         free text, <= 500 chars (error / verifier reason)
    rung         int          highest rung reached: 1 text repair, 2 look+rewrite, 3 fallback answer, 4 abstain
    outcome      str          one of OUTCOMES
    observed     dict         what the model saw at the last look: {"url", "status", "title", "a11y_chars",
                              "links": [<= 15 {"text","href","score"}], "text_excerpt": <= 1500 chars,
                              "consent_dismissed": bool}
    steps        list[dict]   navigator steps: {"action": "goto|click|done|answer", "target", "reason",
                              "url_after", "ok": bool}
    calls        int          extra model calls spent by the ladder (rungs 2-3)
    seconds      float        extra wall seconds spent by the ladder
    final_url    str | None
    answer       str | None   accepted answer (rung 2 script or rung 3 fallback), None on abstain
    map_pages_added int       pages written back to the site map
    started_at   str          ISO-8601 UTC
    extra        dict         anything else

Log location: explicit ``path`` arg, else env ATLAS_ESCALATION_LOG, else <atlas>/data/escalations/escalations.jsonl.
Writer must redact anything that looks like an API key / bearer token, cap string sizes, and never raise.
"""
from __future__ import annotations

import json
import logging
import os
import re
import threading
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

SCHEMA_VERSION = 1
REASONS = ("script_error", "http_error", "locator_timeout", "verifier_fail", "unmapped_url", "guard", "other")
OUTCOMES = ("script_fixed", "fallback_answer", "abstain", "error")

_MAX_REASON_DETAIL = 500
_MAX_TEXT_EXCERPT = 1500
_MAX_LINKS = 15
_MAX_STEPS = 20
_MAX_STRING = 2000

_REDACTED = "[REDACTED]"
_WRITE_LOCK = threading.Lock()
_LOG = logging.getLogger(__name__)

# Patterns applied in order before string length capping so secrets spanning a cap
# boundary are fully scrubbed rather than leaving a partial prefix behind.
_SECRET_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    # Anthropic keys (sk-ant-...)
    (re.compile(r"(?<![A-Za-z0-9_-])sk-ant-[A-Za-z0-9_-]{8,}"), _REDACTED),
    # OpenAI / generic sk-... keys
    (re.compile(r"(?<![A-Za-z0-9_-])sk-[A-Za-z0-9_-]{12,}"), _REDACTED),
    # Bearer tokens
    (re.compile(r"(?i)\b(Bearer\s+)[A-Za-z0-9\-._~+/]{8,}=*"), r"\1" + _REDACTED),
    # Google API keys (AIza...)
    (re.compile(r"(?<![A-Za-z0-9_-])AIza[0-9A-Za-z_-]{16,}"), _REDACTED),
    # GitHub tokens (ghp_, gho_, ghu_, ghs_, ghr_, github_pat_)
    (re.compile(r"(?<![A-Za-z0-9_-])(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{12,}"), _REDACTED),
    (re.compile(r"(?<![A-Za-z0-9_-])github_pat_[A-Za-z0-9_]{12,}"), _REDACTED),
    # Generic 32+ char hex/base64 after key= / token= / secret= (or ':' separator)
    (
        re.compile(r"(?i)(\b[a-z0-9_-]*(?:key|token|secret)\s*[=:]\s*[\"']?)([A-Za-z0-9+/_\-]{32,}={0,2})"),
        r"\1" + _REDACTED,
    ),
)


@dataclass
class EscalationRecord:
    site: str
    task: str
    reason: str
    task_id: str = ""
    reason_detail: str = ""
    rung: int = 1
    outcome: str = "abstain"
    observed: dict[str, Any] = field(default_factory=dict)
    steps: list[dict[str, Any]] = field(default_factory=list)
    calls: int = 0
    seconds: float = 0.0
    final_url: str | None = None
    answer: str | None = None
    map_pages_added: int = 0
    started_at: str = ""
    extra: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {"schema": SCHEMA_VERSION, **asdict(self)}


def default_log_path() -> Path:
    """Resolve default escalation JSONL log path."""
    env_path = os.environ.get("ATLAS_ESCALATION_LOG", "").strip()
    if env_path:
        return Path(env_path)
    atlas_root = Path(__file__).resolve().parent.parent
    return atlas_root / "data" / "escalations" / "escalations.jsonl"


def redact_secrets(text: str) -> str:
    """Scrub API keys, bearer tokens, GitHub tokens, and long key/token/secret values."""
    out = text
    for pattern, replacement in _SECRET_PATTERNS:
        out = pattern.sub(replacement, out)
    return out


def _clean_str(value: str, limit: int = _MAX_STRING) -> str:
    return redact_secrets(value)[:limit]


def _sanitize_value(value: Any, *, str_limit: int = _MAX_STRING) -> Any:
    if value is None or isinstance(value, (bool, int, float)):
        return value
    if isinstance(value, str):
        return _clean_str(value, str_limit)
    if isinstance(value, dict):
        return {
            _clean_str(str(k), _MAX_STRING): _sanitize_value(v, str_limit=_MAX_STRING)
            for k, v in value.items()
        }
    if isinstance(value, (list, tuple)):
        return [_sanitize_value(item, str_limit=_MAX_STRING) for item in value]
    return _clean_str(str(value), str_limit)


def _sanitize_observed(raw: Any) -> dict[str, Any]:
    if not isinstance(raw, dict):
        return {}
    cleaned: dict[str, Any] = {}
    for k, v in raw.items():
        key = _clean_str(str(k), _MAX_STRING)
        if key == "text_excerpt" and isinstance(v, str):
            cleaned[key] = _clean_str(v, _MAX_TEXT_EXCERPT)
        elif key == "links" and isinstance(v, (list, tuple)):
            cleaned[key] = [_sanitize_value(item) for item in v[:_MAX_LINKS]]
        else:
            cleaned[key] = _sanitize_value(v)
    return cleaned


def _sanitize_steps(raw: Any) -> list[dict[str, Any]]:
    if not isinstance(raw, (list, tuple)):
        return []
    out: list[dict[str, Any]] = []
    for item in raw[:_MAX_STEPS]:
        if isinstance(item, dict):
            out.append(_sanitize_value(item))
        else:
            out.append({"value": _sanitize_value(item)})
    return out


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def sanitize_record(rec: EscalationRecord | dict[str, Any]) -> dict[str, Any]:
    """Normalise, validate, redact, and cap a record into its on-disk JSON dict."""
    if isinstance(rec, EscalationRecord):
        raw = rec.to_dict()
    elif isinstance(rec, dict):
        raw = dict(rec)
    else:
        raise TypeError(f"Expected EscalationRecord or dict, got {type(rec).__name__}")

    data: dict[str, Any] = {
        "schema": raw.get("schema", SCHEMA_VERSION),
        "task_id": raw.get("task_id", ""),
        "site": raw.get("site", ""),
        "task": raw.get("task", ""),
        "reason": raw.get("reason", "other"),
        "reason_detail": raw.get("reason_detail", ""),
        "rung": raw.get("rung", 1),
        "outcome": raw.get("outcome", "abstain") if "outcome" in raw else "abstain",
        "observed": raw.get("observed", {}),
        "steps": raw.get("steps", []),
        "calls": raw.get("calls", 0),
        "seconds": raw.get("seconds", 0.0),
        "final_url": raw.get("final_url", None),
        "answer": raw.get("answer", None),
        "map_pages_added": raw.get("map_pages_added", 0),
        "started_at": raw.get("started_at", ""),
        "extra": raw.get("extra", {}),
    }
    # Preserve any custom top-level keys from dict input.
    for k, v in raw.items():
        if k not in data:
            data[k] = v

    extra_raw = data.get("extra")
    if isinstance(extra_raw, dict):
        extra = dict(extra_raw)
    elif extra_raw is None:
        extra = {}
    else:
        extra = {"raw_extra": extra_raw}

    # Fill started_at (UTC ISO) if empty/missing.
    started_at = data.get("started_at")
    if not isinstance(started_at, str) or not started_at.strip():
        data["started_at"] = _utc_now_iso()

    # Validate reason.
    reason = data.get("reason")
    if not isinstance(reason, str) or reason not in REASONS:
        if "reason" in raw and reason not in (None, ""):
            extra["original_reason"] = reason
        data["reason"] = "other"

    # Validate outcome.
    outcome = data.get("outcome")
    if not isinstance(outcome, str) or outcome not in OUTCOMES:
        if "outcome" in raw:
            extra["original_outcome"] = outcome
        data["outcome"] = "error"

    data["extra"] = extra

    # Apply field-specific and general sanitization (redaction + capping).
    cleaned: dict[str, Any] = {}
    for k, v in data.items():
        key = _clean_str(str(k), _MAX_STRING)
        if key == "reason_detail":
            cleaned[key] = _clean_str("" if v is None else str(v), _MAX_REASON_DETAIL)
        elif key == "observed":
            cleaned[key] = _sanitize_observed(v)
        elif key == "steps":
            cleaned[key] = _sanitize_steps(v)
        else:
            cleaned[key] = _sanitize_value(v)

    return cleaned


def record_escalation(rec: EscalationRecord | dict, path: str | Path | None = None) -> Path | None:
    """Append one sanitised escalation JSON line; thread-safe and never raises."""
    try:
        payload = sanitize_record(rec)
        target = Path(path) if path is not None else default_log_path()
        line = json.dumps(payload, ensure_ascii=False) + "\n"
        with _WRITE_LOCK:
            target.parent.mkdir(parents=True, exist_ok=True)
            with target.open("a", encoding="utf-8") as fh:
                fh.write(line)
                fh.flush()
        return target
    except Exception as exc:
        _LOG.warning("record_escalation failed: %s", exc)
        return None


def _iter_jsonl_files(paths: str | Path | list[str | Path] | None) -> list[Path]:
    if paths is None:
        raw_items: list[str | Path] = [default_log_path()]
    elif isinstance(paths, (str, Path)):
        raw_items = [paths]
    else:
        raw_items = list(paths)

    files: list[Path] = []
    for item in raw_items:
        p = Path(item)
        if p.is_dir():
            files.extend(sorted(f for f in p.glob("*.jsonl") if f.is_file()))
        elif p.is_file():
            files.append(p)
    return files


def load_escalations(paths: str | Path | list[str | Path] | None = None) -> list[dict[str, Any]]:
    """Load escalation records from file(s), directory (*.jsonl), or default log; skips blank/bad lines."""
    records: list[dict[str, Any]] = []
    for file_path in _iter_jsonl_files(paths):
        try:
            with file_path.open("r", encoding="utf-8") as fh:
                for raw_line in fh:
                    line = raw_line.strip()
                    if not line:
                        continue
                    try:
                        obj = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    if isinstance(obj, dict):
                        records.append(obj)
        except OSError as exc:
            _LOG.warning("load_escalations failed to read %s: %s", file_path, exc)
    return records
