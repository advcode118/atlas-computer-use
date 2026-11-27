"""Human approval binding for Atlas write/login actions.

Approvals are capabilities for exactly one action on exactly one live page state. They are created only from an
ActionRequest made by the runtime; they are never written into scripts, shapes, task_index or reusable logs.
"""
from __future__ import annotations

import json

REQUIRED = {"nonce", "action_kind", "url", "title", "target_label", "target_selector", "form_action",
            "form_method", "fields", "page_state_sha", "action_sha", "summary", "target_href"}
KINDS = {"login", "cart_add", "cart_update", "form_submit", "write"}


def _passwords_redacted(value) -> bool:
    if isinstance(value, dict):
        if value.get("type") == "password" and isinstance(value.get("value"), str):
            return False
        return all(_passwords_redacted(v) for v in value.values())
    if isinstance(value, list):
        return all(_passwords_redacted(v) for v in value)
    return True


def validate_request(request: dict) -> None:
    if not isinstance(request, dict) or not REQUIRED <= set(request):
        raise ValueError("ActionRequest is malformed")
    if request["action_kind"] not in KINDS:
        raise ValueError(f"unknown action kind: {request['action_kind']!r}")
    if not _passwords_redacted(request.get("fields")):
        raise ValueError("plaintext password in ActionRequest")
    json.dumps(request)  # the request crosses process boundaries and must stay JSON


def approve_action(request: dict) -> dict:
    """Bind a person's yes to this exact request. Runtime re-verifies every field before acting."""
    validate_request(request)
    return {"approved": True, "nonce": request["nonce"], "url": request["url"],
            "page_state_sha": request["page_state_sha"], "action_kind": request["action_kind"],
            "target_label": request["target_label"], "action_sha": request["action_sha"]}


def public_action(request: dict) -> dict:
    """The exact confirmed action in reusable, non-capability form (no nonce and no approval bit)."""
    validate_request(request)
    return {"action_kind": request["action_kind"], "url": request["url"], "title": request["title"],
            "target_label": request["target_label"], "target_selector": request["target_selector"],
            "form_action": request["form_action"], "form_method": request["form_method"],
            "fields": json.loads(json.dumps(request["fields"])), "page_state_sha": request["page_state_sha"],
            "action_sha": request["action_sha"], "control_href": request.get("control_href") or "",
            "target_href": request["target_href"], "summary": request["summary"]}


def describe(request: dict) -> str:
    lines = ["Atlas asks before acting:",
             f"  action: {request.get('action_kind')}",
             f"  page:   {request.get('url')}",
             f"  title:  {request.get('title')}",
             f"  target: {request.get('target_label') or request.get('target_selector')}",
             f"  selector: {request.get('target_selector')}"]
    if request.get("form_action") or request.get("form_method"):
        lines.append(f"  form:   {str(request.get('form_method') or 'GET').upper()} {request.get('form_action')}")
    if request.get("target_href") or request.get("control_href"):
        lines.append(f"  link:   {request.get('target_href') or request.get('control_href')}")
    if request.get("fields"):
        rendered = json.dumps(request["fields"], ensure_ascii=False, sort_keys=True)
        lines.append("  fields: " + rendered[:4000] + ("…" if len(rendered) > 4000 else ""))
    lines.append(f"  summary: {request.get('summary')}")
    return "\n".join(lines)


def prompt_stdin(request: dict, input_func=input, output=print):
    """Interactive human confirmer. Anything except an explicit y/yes is a refusal."""
    output(describe(request))
    answer = input_func("Approve this exact action once? [y/N] ")
    return approve_action(request) if answer.strip().lower() in ("y", "yes") else None
