"""Bound one-shot approvals, upload disclosure previews, drift invalidation, and post-submit readback reconciliation.

Order 5 guarantees:
1. Preview destination, account, form fields, attachments, and commit effect BEFORE asking for approval.
2. Bind one single-use approval token cryptographically (SHA-256) to those exact preview values; invalidate immediately
   if any field, destination, account, or attachment drifts between approval and execution.
3. Treat file uploads as disclosure events even before Submit.
4. If a commit response is lost or times out after dispatch, reconcile by read-only readback; NEVER resubmit blindly.
"""
from __future__ import annotations

import hashlib
import json
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

FORM_PREVIEW_JS = r"""(e) => {
  const norm = s => (s || '').replace(/\s+/g, ' ').trim();
  const hit = e && e.closest
    ? (e.closest('a,button,[role=button],input,textarea,select,[contenteditable=""],[contenteditable=true]') || e)
    : (document.activeElement || document.body);
  const form = (hit && (hit.form || (hit.closest && hit.closest('form')))) || null;
  const dialog = (hit && hit.closest && hit.closest('dialog[open],[role=dialog],[role=alertdialog]')) || null;
  const scope = form || dialog || document.body;
  const rawAction = form ? (form.getAttribute('action') || '') : '';
  let dest = location.href;
  try { dest = rawAction ? new URL(rawAction, location.href).href : location.href; } catch (_) {}
  const fields = {};
  const files = [];
  if (scope) {
    const controls = [...scope.querySelectorAll('input,select,textarea')];
    for (const c of controls) {
      const tag = c.tagName.toLowerCase();
      const ty = (c.getAttribute('type') || 'text').toLowerCase();
      if (['hidden', 'submit', 'button', 'reset', 'image'].includes(ty)) continue;
      let key = c.getAttribute('aria-label') || '';
      if (!key && c.id) {
        const lb = document.querySelector('label[for="' + CSS.escape(c.id) + '"]');
        if (lb) key = norm(lb.innerText || lb.textContent || '');
      }
      if (!key) key = c.getAttribute('name') || c.getAttribute('placeholder') || c.id || '';
      key = norm(key).slice(0, 60);
      if (!key) continue;
      if (ty === 'file') {
        for (const f of (c.files || [])) {
          files.push({name: String(f.name || ''), size_bytes: Number(f.size || 0)});
        }
        continue;
      }
      if (ty === 'password') {
        if (c.value) fields[key] = '(secret)';
        continue;
      }
      if (ty === 'checkbox' || ty === 'radio') {
        if (c.checked) fields[key] = norm(c.value || 'checked');
        continue;
      }
      if (tag === 'select') {
        const opt = c.selectedOptions && c.selectedOptions[0];
        fields[key] = norm((opt && opt.text) || c.value || '').slice(0, 160);
      } else {
        fields[key] = norm(c.value || '').slice(0, 160);
      }
    }
  }
  const summaryEl = scope && scope.querySelector('[data-commit-total],[data-order-total],[data-summary]');
  if (summaryEl) {
    const summaryText = norm(summaryEl.innerText || summaryEl.textContent || '').slice(0, 160);
    if (summaryText) fields['_summary'] = summaryText;
  }
  const acctEl = document.querySelector('[data-account],[data-user-email],[data-username]');
  const pageAccount = acctEl
    ? norm(acctEl.getAttribute('data-account') || acctEl.getAttribute('data-user-email') || acctEl.getAttribute('data-username') || '')
    : '';
  return {
    destination: dest,
    page: location.href,
    page_account: pageAccount,
    fields,
    files,
    dialog: dialog ? norm(dialog.innerText || dialog.textContent || '').slice(0, 300) : '',
  };
}"""


class ApprovalError(ValueError):
    """Typed shift-left error for invalid, drifted, or reused commit approvals."""

    def __init__(self, code: str, message: str, *, diff: dict[str, Any] | None = None):
        self.code = code
        self.diff = diff or {}
        super().__init__(f"{code}: {message}")


@dataclass(frozen=True)
class ApprovalPreview:
    """Immutable snapshot of what a commit or upload disclosure will actually send."""

    action: str
    effect: str
    destination: str
    account: str = ""
    control: str = ""
    fields: dict[str, str] = field(default_factory=dict)
    attachments: tuple[dict[str, Any], ...] = ()
    dialog: str = ""
    page: str = ""

    @property
    def binding_digest(self) -> str:
        canonical = {
            "action": self.action,
            "effect": self.effect,
            "destination": self.destination,
            "account": self.account,
            "control": self.control,
            "fields": {k: self.fields[k] for k in sorted(self.fields)},
            "attachments": [
                {
                    "name": str(a.get("name") or ""),
                    "size_bytes": int(a.get("size_bytes") or 0),
                    "sha256": str(a.get("sha256") or ""),
                }
                for a in self.attachments
            ],
        }
        raw = json.dumps(canonical, sort_keys=True, ensure_ascii=False).encode("utf-8")
        return hashlib.sha256(raw).hexdigest()[:24]

    def diff_against(self, other: "ApprovalPreview") -> dict[str, Any]:
        changes: dict[str, Any] = {}
        for attr in ("action", "effect", "destination", "account", "control"):
            a, b = getattr(self, attr), getattr(other, attr)
            if a != b:
                changes[attr] = {"approved": a, "live": b}
        all_keys = sorted(set(self.fields) | set(other.fields))
        field_diff = {}
        for k in all_keys:
            if self.fields.get(k) != other.fields.get(k):
                field_diff[k] = {"approved": self.fields.get(k), "live": other.fields.get(k)}
        if field_diff:
            changes["fields"] = field_diff
        if self.attachments != other.attachments:
            changes["attachments"] = {"approved": list(self.attachments), "live": list(other.attachments)}
        return changes

    def to_dict(self) -> dict[str, Any]:
        return {
            "action": self.action,
            "why": self.effect,
            "effect": self.effect,
            "destination": self.destination,
            "account": self.account,
            "control": self.control,
            "fields": dict(self.fields),
            "attachments": [dict(a) for a in self.attachments],
            "dialog": self.dialog,
            "page": self.page,
            "binding_digest": self.binding_digest,
        }


@dataclass
class ApprovalToken:
    """Single-use approval bound to one exact ``ApprovalPreview``; invalidates immediately on drift or reuse."""

    preview: ApprovalPreview
    granted_at: float = field(default_factory=time.time)
    used: bool = False

    @property
    def binding_digest(self) -> str:
        return self.preview.binding_digest

    def consume(self, live_preview: ApprovalPreview) -> None:
        if self.used:
            raise ApprovalError("approval_already_used", "approval token is single-use and was already consumed")
        if live_preview.binding_digest != self.binding_digest:
            diff = self.preview.diff_against(live_preview)
            raise ApprovalError(
                "approval_drifted",
                f"commit state drifted after approval: {json.dumps(diff, ensure_ascii=False)[:300]}",
                diff=diff,
            )
        self.used = True


@dataclass
class CommitOutcome:
    """Outcome of a commit attempt or post-submit readback reconciliation (never blindly resubmits)."""

    status: str  # "committed" | "reconciled_committed" | "outcome_unknown" | "approval_drifted" | "approval_denied"
    verified: bool
    resubmitted: bool = False
    readback_url: str = ""
    evidence: str = ""
    reason: str = ""
    binding_digest: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "verified": self.verified,
            "resubmitted": self.resubmitted,
            "readback_url": self.readback_url,
            "evidence": self.evidence[:300],
            "reason": self.reason[:300],
            "binding_digest": self.binding_digest,
        }


def attachment_metadata(file_path: str | Path) -> dict[str, Any]:
    """Compute verified file metadata (name, size, SHA-256) for upload disclosure previews."""
    p = Path(file_path)
    if not p.exists() or not p.is_file():
        return {"name": p.name, "size_bytes": 0, "sha256": ""}
    raw = p.read_bytes()
    return {
        "name": p.name,
        "size_bytes": len(raw),
        "sha256": hashlib.sha256(raw).hexdigest()[:16],
    }


def capture_commit_preview(
    tab: Any,
    *,
    action: str,
    effect: str,
    sel: str = "",
    control: str = "",
    account: str = "",
    attachments: list[dict[str, Any]] | None = None,
) -> ApprovalPreview:
    """Inspect the live form/dialog on ``tab`` to build a cryptographically bound ``ApprovalPreview``."""
    raw: dict[str, Any] = {}
    try:
        if sel:
            raw = tab.on(lambda t: tab._of(tab._in(t, sel).locator(sel).first, FORM_PREVIEW_JS)) or {}
        else:
            raw = tab.on(lambda t: t.evaluate(f"() => ({FORM_PREVIEW_JS})(document.activeElement || document.body)")) or {}
    except Exception:  # noqa: BLE001
        raw = {}
    cur_url = str(raw.get("page") or "")
    if not cur_url:
        try:
            cur_url = tab.on(lambda t: t.url)
        except Exception:  # noqa: BLE001
            cur_url = ""
    dest = str(raw.get("destination") or cur_url)
    acct = (account or str(raw.get("page_account") or "")).strip()
    known_att = {str(a.get("name") or ""): dict(a) for a in (attachments or []) if a.get("name")}
    merged_att: list[dict[str, Any]] = []
    seen_names: set[str] = set()
    for f in raw.get("files") or []:
        nm = str(f.get("name") or "")
        if not nm or nm in seen_names:
            continue
        seen_names.add(nm)
        if nm in known_att:
            merged_att.append(known_att[nm])
        else:
            merged_att.append({"name": nm, "size_bytes": int(f.get("size_bytes") or 0), "sha256": ""})
    for nm, meta in known_att.items():
        if nm not in seen_names:
            merged_att.append(meta)
    return ApprovalPreview(
        action=action,
        effect=effect,
        destination=dest,
        account=acct,
        control=control[:80],
        fields={str(k): str(v) for k, v in (raw.get("fields") or {}).items()},
        attachments=tuple(merged_att),
        dialog=str(raw.get("dialog") or "")[:300],
        page=cur_url,
    )


def reconcile_by_readback(
    tab: Any,
    *,
    readback_url: str,
    expected_tokens: list[str] | tuple[str, ...] = (),
    match_fn: Callable[[str, str], bool] | None = None,
    binding_digest: str = "",
) -> CommitOutcome:
    """When a commit response is lost/dropped after dispatch, inspect ``readback_url`` via GET to verify whether
    the mutation persisted. Never resubmits blindly."""
    try:
        tab.act("goto", "", readback_url)
        url, text = tab.state()
    except Exception as exc:  # noqa: BLE001
        return CommitOutcome(
            status="outcome_unknown",
            verified=False,
            resubmitted=False,
            readback_url=readback_url,
            reason=f"readback failed ({type(exc).__name__}: {str(exc)[:160]}); refusing blind resubmit",
            binding_digest=binding_digest,
        )
    matched = False
    if match_fn is not None:
        matched = bool(match_fn(text, url))
    elif expected_tokens:
        low_text = " ".join((text or "").split()).casefold()
        matched = all(" ".join(str(tok).split()).casefold() in low_text for tok in expected_tokens if str(tok).strip())
    if matched:
        ev = ""
        for ln in (text or "").split("\n"):
            if expected_tokens and any(str(tok).casefold() in ln.casefold() for tok in expected_tokens):
                ev = ln.strip()[:240]
                break
        return CommitOutcome(
            status="reconciled_committed",
            verified=True,
            resubmitted=False,
            readback_url=url,
            evidence=ev or (text or "")[:240],
            reason="lost submit response reconciled via read-only readback; did not resubmit",
            binding_digest=binding_digest,
        )
    return CommitOutcome(
        status="outcome_unknown",
        verified=False,
        resubmitted=False,
        readback_url=url,
        reason="submit response was lost and readback did not confirm persistence; refusing blind resubmit",
        binding_digest=binding_digest,
    )
