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

from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

SCHEMA_VERSION = 1
REASONS = ("script_error", "http_error", "locator_timeout", "verifier_fail", "unmapped_url", "guard", "other")
OUTCOMES = ("script_fixed", "fallback_answer", "abstain", "error")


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


def record_escalation(rec: EscalationRecord | dict, path: str | Path | None = None) -> Path | None:
    """STUB: the RSI branch (atlas/look-rsi) replaces this with the real writer. Returns the log path or None."""
    return None


def load_escalations(paths: str | Path | list[str | Path] | None = None) -> list[dict[str, Any]]:
    """STUB: replaced on atlas/look-rsi."""
    return []
