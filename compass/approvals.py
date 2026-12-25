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
import re
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from .guards import ACTIVE_JS, DEEP_JS

FORM_PREVIEW_JS = "(e) => {" + DEEP_JS + r"""
  const norm = s => (s || '').replace(/\s+/g, ' ').trim();
  // where a control stands: the heading over its row or card and the words of that, and which one it is of those with its name
  const itemOf = (hit, form) => {
    const boxed = x => x.isContentEditable || /^(INPUT|SELECT|TEXTAREA)$/.test(x.tagName) && !/^(submit|button|image)$/i.test(x.type);
    if (boxed(hit)) hit = goOf(form) || form || hit;  // Enter in a box sends its form
    const said = (x, n) => norm(textDeep(x)).slice(0, n), up = x => x.parentElement || hostOf(x), holds = new Map(), mine = stakeName(hit), size = hit.textContent.length + 200;
    // of the same name; a form or a box to type in stands among all others of its kind, since what a box holds is no name
    const alike = boxed(hit) ? boxed : hit.tagName === 'FORM' ? x => x.tagName === 'FORM' : x => !boxed(x) && x.textContent.length < size && stakeName(x) === mine;
    const twins = allDeep(document, 'a,button,[role=button],[role=menuitem],input,textarea,select,[contenteditable=""],[contenteditable=true],' + CSS.escape(hit.tagName))
      .filter(x => x === hit || !x.contains(hit) && !hit.contains(x) && alike(x)).filter((x, i, all) => x === hit || !(all[i + 1] && x.contains(all[i + 1])));
    for (const t of twins) for (let x = t; x; x = up(x)) holds.set(x, (holds.get(x) || 0) + 1);
    const heads = allDeep(document, 'h1,h2,h3,h4,h5,h6,[role=heading],legend,caption').reverse().filter(h => h.compareDocumentPosition(hit) & 4);
    if (twins.length < 2) {  // the only one: the words around it may count down or change by themselves, so they stand in only for a missing heading
      if (heads[0]) return said(heads[0], 80);
      while (up(hit) && said(up(hit), 300) === mine) hit = up(hit);
      return said(up(hit) || hit, 300);
    }
    const boxes = twins.map(t => { while (up(t) && holds.get(up(t)) === 1) t = up(t); return t; }), at = twins.indexOf(hit);
    const over = heads.find(h => !boxes.some(b => b.contains(h)));
    return (over ? said(over, 80) + ': ' : '') + said(boxes[at], 300) + ` (number ${at + 1} of ${twins.length})`;
  };
  const hit = e && e.closest
    ? (closestDeep(e, 'a,button,[role=button],[role=menuitem],input,textarea,select,[contenteditable=""],[contenteditable=true]') || e)
    : (document.activeElement || document.body);
  const form = (hit && (hit.form || closestDeep(hit, 'form'))) || null;
  const dialog = (hit && closestDeep(hit, 'dialog[open],[role=dialog],[role=alertdialog]')) || null;
  const scope = form || dialog || document.body;
  const put = (key, value) => { let k = key; for (let n = 2; k in fields; n++) k = key + ' (' + n + ')'; fields[k] = value; };
  const said = v => { const t = norm(v); return t.length > 20000 ? t.slice(0, 20000) + ' (' + t.length + ' characters)' : t; };
  const rawAction = form ? (form.getAttribute('action') || '') : '';
  let dest = location.href;
  try { dest = rawAction ? new URL(rawAction, location.href).href : location.href; } catch (_) {}
  const fields = {};
  const files = [];
  if (scope) {
    const controls = allDeep(scope, 'input,select,textarea');
    for (const c of controls) {
      const tag = c.tagName.toLowerCase();
      const ty = (c.getAttribute('type') || 'text').toLowerCase();
      if (['hidden', 'submit', 'button', 'reset', 'image'].includes(ty)) continue;
      let key = c.getAttribute('aria-label') || '';
      if (!key) {
        const lb = c.labels && c.labels[0];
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
        if (c.value) put(key, '(secret)');
        continue;
      }
      const about = [c.getAttribute('autocomplete'), c.getAttribute('name'), c.id, key].join(' ');
      if (/cc-csc|\bcvv|\bcvc|security.?code/i.test(about)) { if (c.value) put(key, '(secret)'); continue; }
      if (/cc-number|card.?number/i.test(about)) { if (c.value) put(key, '(card ending ' + c.value.replace(/\D/g, '').slice(-4) + ')'); continue; }
      if (ty === 'checkbox' || ty === 'radio') {
        if (c.checked) put(key, norm(c.value || 'checked'));
        continue;
      }
      if (tag === 'select') {
        const opt = c.selectedOptions && c.selectedOptions[0];
        put(key, said((opt && opt.text) || c.value || ''));
      } else {
        put(key, said(c.value || ''));
      }
    }
    // a message is often written in a box that is no form field
    for (const c of allDeep(scope, '[contenteditable=""],[contenteditable=true]')) {
      if (c.parentElement && c.parentElement.isContentEditable) continue;
      const text = said(c.innerText || '');
      if (text) put(norm(c.getAttribute('aria-label') || c.getAttribute('data-placeholder') || 'Text').slice(0, 60), text);
    }
  }
  const summaryEl = scope && allDeep(scope, '[data-commit-total],[data-order-total],[data-summary]')[0];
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
    dialog: dialog ? norm(textDeep(dialog)).slice(0, 300) : '',
    item: hit && hit !== document.body ? itemOf(hit, form) : '',
  };
}"""


# A clock in a row ("running 1m 2s", "0:42 left", "3 minutes ago") is no part of what is said yes to. "09:00" is: it may be the slot to book.
_RUNS = re.compile(r"(?i)\b(?:(?:\d+ ?(?:d|h|hrs?|hours?|m|mins?|minutes?),? )*\d+ ?(?:s|secs?|seconds?)|(?:\d+|an?|one) ?[a-z]+(?= (?:ago|left|remaining)\b)|\d+:\d\d:\d\d|0?0:\d\d|\d+:\d\d(?= (?:ago|left|remaining|elapsed)))\b")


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
    item: str = ""  # the heading over it and the row or card it stands in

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
            "dialog": self.dialog,
            "page": self.page,
            "item": self.item,
        }
        raw = json.dumps(canonical, sort_keys=True, ensure_ascii=False).encode("utf-8")
        return hashlib.sha256(raw).hexdigest()[:24]

    def diff_against(self, other: "ApprovalPreview") -> dict[str, Any]:
        changes: dict[str, Any] = {}
        for attr in ("action", "effect", "destination", "account", "control", "dialog", "page", "item"):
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
            "item": self.item,
            "binding_digest": self.binding_digest,
        }


def binding(about: dict[str, Any]) -> str:
    """What a yes to ``about`` is a yes to. A yes counts for a step only if this is still the same."""
    if about.get("binding_digest"):
        return str(about["binding_digest"])
    said = {k: about.get(k) or "" for k in ("action", "why", "control", "page", "dialog", "steps", "task")}
    return hashlib.sha256(json.dumps(said, sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()[:24]


class Yes:
    """The user's yes to one commit at a time, for an MCP client. Every commit asks here.

    ``ask`` puts the question to the user while the step waits. Where that cannot be done the step stops, the question is
    shown some other way, and ``approved`` (the ``binding`` of what was shown) lets that one commit through, once.
    """

    def __init__(self) -> None:
        self.ask: Callable[[dict[str, Any]], bool] | None = None
        self.approved = ""
        self.shown = ""
        self.declined = False

    def turn(self, ask: Callable[[dict[str, Any]], bool] | None = None, *, confirmed: bool = False, approved: str = "") -> None:
        """Start a call. ``confirmed``: the client says the user agreed to what the last call showed."""
        self.ask, self.approved = ask, approved or (self.shown if confirmed else "")
        self.shown, self.declined = "", False

    def __call__(self, about: dict[str, Any]) -> bool:
        if self.approved and self.approved == binding(about):
            self.approved = ""
            return True
        if self.ask is None:
            return False
        ok = self.ask(about) is True
        self.declined = not ok
        return ok


def question(about: dict[str, Any], task: str = "") -> str:
    """What the user is asked, in plain words, from what the page would really send."""
    cut = lambda s, n: s if len(s) <= n else f"{s[:n]}... ({len(s) - n} more characters)"  # noqa: E731
    out = [f"Let Compass do this? {about.get('why') or 'commit to something'}", f"Page: {cut(str(about.get('page') or ''), 300)}"]
    if about.get("control"):
        out.append(f"Button: {about['control']}")
    if about.get("item"):
        out.append(f"Beside it: {cut(str(about['item']), 300)}")
    out += [f"Step: {cut(str(s), 400)}" for s in about.get("steps") or []]
    if about.get("destination") and about["destination"] != about.get("page"):
        out.append(f"Sends to: {cut(str(about['destination']), 300)}")
    if about.get("account"):
        out.append(f"Account: {about['account']}")
    out += [f"{k}: {cut(str(v), 1500)}" for k, v in (about.get("fields") or {}).items() if v]
    out += [f"File: {a.get('name')} ({a.get('size_bytes', 0)} bytes)" for a in about.get("attachments") or []]
    if about.get("dialog"):
        out.append(f"The page says: {about['dialog']}")
    if about.get("drifted"):
        out.append("This changed since you were last asked.")
    if task or about.get("task"):
        out.append(f"Task the agent gave Compass: {cut(str(task or about['task']), 400)}")
    return "\n".join(out)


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
    # An error here stops the step: nobody can say yes to what could not be read.
    if sel:
        raw = tab.on(lambda t: tab._of(tab._in(t, sel).locator(sel).first, FORM_PREVIEW_JS)) or {}
    else:
        raw = tab.on(lambda t: t.evaluate(f"() => ({FORM_PREVIEW_JS})({ACTIVE_JS})")) or {}
    cur_url = str(raw.get("page") or "")
    if not cur_url:
        try:
            cur_url = tab.on(lambda t: t.url)
        except Exception:  # noqa: BLE001
            cur_url = ""
    dest = str(raw.get("destination") or cur_url)
    shown = str(raw.get("page_account") or "").strip()
    acct = (account or shown).strip()
    if shown and shown.casefold() != acct.casefold():
        acct = f"{acct} (the page says {shown})"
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
        item=_RUNS.sub("\u2026", str(raw.get("item") or "")),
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
