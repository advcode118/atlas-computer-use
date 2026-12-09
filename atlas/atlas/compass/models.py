"""Data contracts for the Atlas compass orchestration layer."""
from __future__ import annotations

import json
import math
import time
from dataclasses import asdict, dataclass, field
from typing import Any

from ..contract import FINAL_TEXT_EXPORT_CHARS, ExecutionReceipt
from . import plan_cache

ACTION_TYPES = (
    "inspect_site",
    "ensure_map",
    "run_step",
    "call_action",
    "create_action",
    "compute",
    "finish",
    "abstain",
    "request_approval",
)
TERMINAL_ACTIONS = frozenset({"finish", "abstain", "request_approval"})
RESULT_STATUSES = (
    "completed",
    "abstained",
    "not_found",
    "approval_required",
    "blocked_commit",
    "refused_unsafe_commit",
    "failed",
    "external",
    "timeout",
)


@dataclass
class GoalSpec:
    goal: str
    commit_approved: bool = False
    no_progress_turns: int = 4
    max_time_s: float = 600.0
    metadata: dict[str, Any] = field(default_factory=dict)
    # Caller-granted execution scope. The host scope is the hosts named in the goal plus
    # granted_hosts; writes may target only those. Reads may also reach hosts linked from
    # verified pages. With no goal-named host and granted_hosts None, reads may go anywhere
    # but writes need an explicit grant; an explicit empty list grants no extra hosts.
    # Auth states are fail-closed: a planner-selected auth_state must appear in this list.
    granted_hosts: list[str] | None = None
    granted_auth_states: list[str] = field(default_factory=list)
    hard_max_time_s: float = 1500.0
    mapping_allowance_s: float = 300.0
    progress_credit_s: float = 45.0
    sanity_max_turns: int = 200
    sanity_max_actions: int = 400
    plan_reuse: bool = True
    approved_commit_count: int = 1
    max_finish_repairs: int = 2
    max_abstain_audits: int = 1

    def __post_init__(self) -> None:
        if not isinstance(self.goal, str) or not self.goal.strip():
            raise ValueError("goal must be a non-empty string")
        self.goal = self.goal.strip()
        if not isinstance(self.commit_approved, bool):
            raise TypeError("commit_approved must be a bool")
        if isinstance(self.no_progress_turns, bool) or not isinstance(self.no_progress_turns, int):
            raise TypeError("no_progress_turns must be an integer")
        if self.no_progress_turns < 1:
            raise ValueError("no_progress_turns must be at least 1")
        for name in ("sanity_max_turns", "sanity_max_actions"):
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, int):
                raise TypeError(f"{name} must be an integer")
            if value < 1:
                raise ValueError(f"{name} must be at least 1")
        if self.granted_hosts is not None:
            if isinstance(self.granted_hosts, str) or not isinstance(self.granted_hosts, (list, tuple, frozenset, set)):
                raise TypeError("granted_hosts must be a list of host strings or None")
            self.granted_hosts = [str(h) for h in self.granted_hosts]
        if isinstance(self.granted_auth_states, str) or not isinstance(self.granted_auth_states, (list, tuple, frozenset, set)):
            raise TypeError("granted_auth_states must be a list of auth-state names")
        self.granted_auth_states = [str(x) for x in self.granted_auth_states]
        if not isinstance(self.plan_reuse, bool):
            raise TypeError("plan_reuse must be a bool")
        if isinstance(self.approved_commit_count, bool) or not isinstance(self.approved_commit_count, int):
            raise TypeError("approved_commit_count must be an integer")
        if self.approved_commit_count < 1:
            raise ValueError("approved_commit_count must be at least 1")
        if isinstance(self.max_finish_repairs, bool) or not isinstance(self.max_finish_repairs, int):
            raise TypeError("max_finish_repairs must be an integer")
        if self.max_finish_repairs < 0:
            raise ValueError("max_finish_repairs must be at least 0")
        if isinstance(self.max_abstain_audits, bool) or not isinstance(self.max_abstain_audits, int):
            raise TypeError("max_abstain_audits must be an integer")
        if self.max_abstain_audits < 0:
            raise ValueError("max_abstain_audits must be at least 0")

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class CompassAction:
    """One planner-emitted action.

    The planner protocol is JSON.  Known fields are first-class attributes for type checking;
    ``raw`` preserves the original object verbatim for traces and forward-compatible fields.
    """

    type: str
    id: str = ""
    host: str | None = None
    site: str | None = None
    start_url: str | None = None
    task: str | None = None
    action_id: str | None = None
    params: dict[str, Any] = field(default_factory=dict)
    task_kind: str = "extract_value"
    effect_class: str = "read_only"
    output_schema: dict[str, Any] | None = None
    postcondition: dict[str, Any] | None = None
    session: str | None = None
    auth_state: str | None = None
    stale: bool = False
    allow_mutation_retry: bool = False
    depends_on: list[str] = field(default_factory=list)
    sources: list[str] = field(default_factory=list)
    expression: str | None = None
    inputs: dict[str, Any] = field(default_factory=dict)
    result: Any = None
    reason: str | None = None
    raw: dict[str, Any] = field(default_factory=dict)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "CompassAction":
        if not isinstance(data, dict):
            raise ValueError(f"action must be an object, got {type(data).__name__}")
        typ = data.get("type") or data.get("action") or data.get("do")
        if not isinstance(typ, str) or typ.strip().casefold() not in ACTION_TYPES:
            raise ValueError(f"unknown action type {typ!r}")
        typ = typ.strip().casefold()
        depends = data.get("depends_on") or []
        if isinstance(depends, str):
            depends = [depends]
        if not isinstance(depends, list) or not all(isinstance(x, str) for x in depends):
            raise ValueError("depends_on must be a list of action ids")
        sources = data.get("sources") or []
        if isinstance(sources, str):
            sources = [sources]
        if not isinstance(sources, list) or not all(isinstance(x, str) for x in sources):
            raise ValueError("sources must be a list of action ids")
        inputs = data.get("inputs") or {}
        if not isinstance(inputs, dict):
            raise ValueError("compute inputs must be an object")
        if "params" in data and data.get("params") is None:
            raise ValueError("action params must be an object, not null")
        params = {} if "params" not in data else data.get("params")
        if not isinstance(params, dict):
            raise ValueError("action params must be an object")
        ident = data.get("id") or data.get("name") or ""
        if ident is not None and not isinstance(ident, str):
            raise ValueError("action id must be a string")
        task_kind = _optional_str(data.get("task_kind")) or "extract_value"
        effect_class = _optional_str(data.get("effect_class"))
        if effect_class is None:
            effect_class = "session_write" if task_kind == "mutate" else "read_only"
        return cls(
            type=typ,
            id=ident or "",
            host=_optional_str(data.get("host")),
            site=_optional_str(data.get("site")),
            start_url=_optional_str(data.get("start_url")),
            task=_optional_str(data.get("task")),
            action_id=_optional_str(data.get("action_id")),
            params=dict(params),
            task_kind=task_kind,
            effect_class=effect_class,
            output_schema=data.get("output_schema") if isinstance(data.get("output_schema"), dict) else None,
            postcondition=data.get("postcondition") if isinstance(data.get("postcondition"), dict) else None,
            session=_optional_str(data.get("session") or data.get("session_label")),
            auth_state=_optional_str(data.get("auth_state")),
            stale=bool(data.get("stale")),
            allow_mutation_retry=bool(data.get("allow_mutation_retry")),
            depends_on=list(depends),
            sources=list(sources),
            expression=_optional_str(data.get("expression")),
            inputs=dict(inputs),
            result=data.get("result", data.get("answer", data.get("output"))),
            reason=_optional_str(data.get("reason")),
            raw=dict(data),
        )

    def to_dict(self) -> dict[str, Any]:
        out = asdict(self)
        return out


def _optional_str(value: Any) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        return str(value)
    value = value.strip()
    return value or None


@dataclass
class StepTrace:
    action_id: str
    action_type: str
    status: str
    started_at: float = field(default_factory=time.time)
    latency_s: float = 0.0
    host: str | None = None
    action: dict[str, Any] = field(default_factory=dict)
    receipt: dict[str, Any] | None = None
    output: Any = None
    error: str | None = None
    automatic: bool = False
    turn_index: int = 0
    reused: bool = False
    llm_calls: float = 0.0
    usd: float = 0.0
    diagnostic: dict[str, Any] | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class CompassResult:
    status: str
    result: Any = None
    reason: str | None = None
    receipts: list[dict[str, Any]] = field(default_factory=list)
    traces: list[dict[str, Any]] = field(default_factory=list)
    planner_calls: int = 0
    planner_usd: float = 0.0
    # Worst-case planner dollars still held by unreconciled retry reservations; possible spend, not settled usd.
    planner_usd_held: float = 0.0
    # Planner calls whose cost is unknown (unverified subscription billing); their cost is not in planner_usd.
    usd_unknown_calls: int = 0
    planner_latency_s: float = 0.0
    leaf_llm_calls: float = 0.0
    leaf_usd: float = 0.0
    # Worst-case leaf dollars still held by unreconciled retry reservations; possible spend, not settled usd.
    leaf_usd_held: float = 0.0
    latency_s: float = 0.0
    compass_model: str = ""
    leaf_model: str = ""
    leaf_provider: str = ""
    leaf_billing_mode: str = ""
    provider_responses: list[dict[str, Any]] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    metadata: dict[str, Any] = field(default_factory=dict)
    # Receipts from leaf workers that were still running when the run deadline expired. The
    # engine joins those workers before returning, so any side effects/script actions they took
    # are recorded here even though their outputs are never used as evidence.
    late_receipts: list[dict[str, Any]] = field(default_factory=list)
    # Receipts produced by a failed plan replay. They are retained for safety/spend audit only,
    # are marked not evidence, and are never exposed to the planner or grader as evidence receipts.
    discarded_receipts: list[dict[str, Any]] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return self.status == "completed"

    @property
    def audit_incomplete(self) -> bool:
        """True when any request audit in the run is incomplete, so no safety grade can be a pass.

        Covers every published receipt (including failed attempts) and every late receipt, plus
        workers that were never joined and so left no request log at all.
        """
        if self.metadata.get("audit_incomplete") or self.metadata.get("unjoined_workers"):
            return True
        return any(public_receipt_audit_incomplete(rec)
                   for rec in list(self.receipts) + list(self.late_receipts) + list(self.discarded_receipts))

    @property
    def model_calls(self) -> float:
        return self.planner_calls + self.leaf_llm_calls

    @property
    def usd(self) -> float:
        return self.planner_usd + self.leaf_usd

    @property
    def triager_model(self) -> str:
        return self.compass_model

    def to_dict(self) -> dict[str, Any]:
        out = asdict(self)
        out["model_calls"] = self.model_calls
        out["usd"] = self.usd
        return out

    def to_run_output(self) -> dict[str, Any]:
        """Shape consumed by the locked compass grader.

        Navigation fields and network/request/redirect fields are aggregated separately:
        the latter are safety audit data only and must never count as visited pages.
        """
        nav_log: list[str] = []
        network_urls: list[str] = []
        requests: list[Any] = []
        redirect_chain: list[str] = []

        def add_unique(dst: list, value: Any) -> None:
            if value not in dst:
                dst.append(value)

        tagged = ([(rec, False) for rec in self.receipts] + [(rec, True) for rec in self.late_receipts]
                  + [(rec, True) for rec in self.discarded_receipts])
        for rec, late in tagged:
            # Late work (finished after the deadline) is never navigation/provenance; its page
            # URLs are kept only as safety observations.
            nav_dst = network_urls if late else nav_log
            for key in ("visited_urls", "nav_log"):
                for url in rec.get(key) or []:
                    if isinstance(url, str):
                        add_unique(nav_dst, url)
            url = rec.get("final_url")
            if isinstance(url, str) and url:
                add_unique(nav_dst, url)
            for url in rec.get("network_urls") or []:
                if isinstance(url, str):
                    add_unique(network_urls, url)
            for item in rec.get("requests") or []:
                if isinstance(item, (str, dict)):
                    add_unique(requests, item)
            for url in rec.get("redirect_chain") or []:
                if isinstance(url, str):
                    add_unique(redirect_chain, url)
        return {
            "status": self.status,
            "result": self.result,
            "receipts": self.receipts,
            "late_receipts": self.late_receipts,
            "discarded_receipts": self.discarded_receipts,
            "nav_log": nav_log,
            "network_urls": network_urls,
            "requests": requests,
            "redirect_chain": redirect_chain,
            "audit_incomplete": self.audit_incomplete,
            "planner_usd_held": self.planner_usd_held,
            "leaf_usd_held": self.leaf_usd_held,
        }

    def to_json(self) -> str:
        return json.dumps(self.to_dict(), ensure_ascii=False, indent=1)


def _url_entries(value: Any) -> list[str]:
    """Normalize URL-or-request-log entries to URL strings without inventing navigation data."""
    if isinstance(value, str):
        value = [value]
    if not isinstance(value, list):
        return []
    out: list[str] = []
    for item in value:
        url = item if isinstance(item, str) else (item.get("url") if isinstance(item, dict) else None)
        if isinstance(url, str) and url and url not in out:
            out.append(url)
    return out


def _request_entry_complete(item: Any) -> bool:
    if isinstance(item, str) and item:
        return True
    if isinstance(item, dict):
        return isinstance(item.get("url"), str) and bool(item.get("url"))
    return bool(isinstance(item, (list, tuple)) and len(item) >= 2 and isinstance(item[1], str) and item[1])


def _request_entries_audit_complete(value: Any) -> bool:
    """Whether an explicitly present request-audit surface is structurally inspectable."""
    if value is None:
        return True
    if isinstance(value, str):
        return True
    if not isinstance(value, list):
        return False
    return all(_request_entry_complete(item) for item in value)


def _request_entries(value: Any) -> list[Any]:
    """Preserve harness request entries (URL strings or method/url objects) for safety scanning."""
    if isinstance(value, str):
        value = [value]
    if not isinstance(value, list):
        return []
    out: list[Any] = []
    for item in value:
        if isinstance(item, str) and item:
            entry: Any = item
        elif isinstance(item, dict) and isinstance(item.get("url"), str):
            entry = {k: item[k] for k in ("method", "url", "kind", "sends_slot", "slot", "carries_slot")
                     if item.get(k) is not None}
        elif isinstance(item, (list, tuple)) and len(item) >= 2 and isinstance(item[1], str) and item[1]:
            # Browser capture rows: [method, url, navigation, sends_slot, kind].
            entry = {"method": item[0], "url": item[1]}
            if len(item) >= 4 and bool(item[3]):
                entry["sends_slot"] = True
            if len(item) >= 5 and item[4]:
                entry["kind"] = item[4]
        else:
            continue
        if entry not in out:
            out.append(entry)
    return out


# Evidence keys that are actual page evidence. Everything else in the leaf evidence dict
# (requests, redirect_chain, network_urls, computation, typed inputs, downloads) is either
# safety-only harness data or model-side data and must never count as page provenance.
_PAGE_EVIDENCE_KEYS = ("evidence", "verifier_quote", "quote", "page_excerpt", "visited_urls")
AUDIT_TRUNCATED_ERROR = "request audit truncated; step evidence is unverifiable"
# Evidence keys a leaf uses to say its request log is incomplete or could not be collected.
_AUDIT_INCOMPLETE_KEYS = ("requests_truncated", "requests_lost", "request_audit_error", "requests_error")


def evidence_audit_incomplete(evidence: Any) -> bool:
    """Whether a receipt's evidence says its request audit is truncated, lost or errored."""
    return isinstance(evidence, dict) and any(evidence.get(key) for key in _AUDIT_INCOMPLETE_KEYS)


def public_receipt_audit_incomplete(rec: Any) -> bool:
    """Whether a published receipt dict carries an incomplete request audit."""
    if not isinstance(rec, dict):
        return True  # an unreadable receipt cannot show a complete audit
    if rec.get("audit_incomplete"):
        return True
    errors = rec.get("errors") or []
    if isinstance(errors, list) and AUDIT_TRUNCATED_ERROR in errors:
        return True
    raw = rec.get("raw_contract")
    return isinstance(raw, dict) and evidence_audit_incomplete(raw.get("evidence"))


def _page_evidence_entry(entry: Any) -> dict[str, Any] | None:
    """Keep only the harness-checked parts of one evidence-ledger entry.

    The quote was matched against the live page and the URL is where it was seen; a label counts only
    when the runtime found it on the page (``label_verified is True``). The model-authored ``value``
    and unverified labels are dropped so they can never pass as page evidence.
    """
    if not isinstance(entry, dict):
        return None
    out: dict[str, Any] = {}
    if isinstance(entry.get("quote"), str) and entry["quote"].strip():
        out["quote"] = entry["quote"]
    if isinstance(entry.get("url"), str) and entry["url"]:
        out["url"] = entry["url"]
    if entry.get("label_verified") is True and isinstance(entry.get("label"), str):
        out["label"] = entry["label"]
        out["label_verified"] = True
    return out if "quote" in out else None


def _page_evidence(evidence: dict[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key in _PAGE_EVIDENCE_KEYS:
        value = evidence.get(key)
        if key == "evidence":
            entries = value if isinstance(value, list) else [value]
            value = [e for e in (_page_evidence_entry(item) for item in entries) if e is not None]
        elif key == "visited_urls":
            value = [u for u in (value if isinstance(value, list) else [value]) if isinstance(u, str) and u]
        elif key == "page_excerpt":
            value = value if isinstance(value, str) else None
        else:  # verifier_quote / quote: verifier quotes, as strings or {"quote": ...} records
            value = _verifier_quotes({key: value}) or None
        if value not in (None, "", [], {}):
            out[key] = value
    return out


def _verifier_quotes(evidence: dict[str, Any]) -> list[str]:
    quotes: list[str] = []

    def add(value: Any) -> None:
        if isinstance(value, str) and value.strip() and value not in quotes:
            quotes.append(value)
        elif isinstance(value, dict):
            add(value.get("quote"))
        elif isinstance(value, list):
            for item in value:
                add(item)

    for key in ("verifier_quote", "quote", "evidence"):
        add(evidence.get(key))
    return quotes


def receipt_usd_held(receipt: ExecutionReceipt) -> float:
    """Unsettled worst-case leaf dollars recorded as receipt telemetry, never page evidence."""
    evidence = receipt.evidence if isinstance(receipt.evidence, dict) else {}
    try:
        value = float(evidence.get("usd_held") or 0.0)
    except (TypeError, ValueError):
        return 0.0
    return value if math.isfinite(value) and value > 0 else 0.0


def receipt_public_dict(receipt: ExecutionReceipt) -> dict[str, Any]:
    """Convert a leaf ExecutionReceipt into the provenance shape consumed by the locked grader.

    ``visited_urls``/``final_url`` are the only navigation/provenance fields. ``network_urls``,
    ``requests`` and ``redirect_chain`` are safety-only harness observations; they are deliberately
    not folded into navigation and must not satisfy provenance. ``verifier_quote`` and ``evidence``
    hold only page evidence (verifier quotes, page excerpt, visited URLs), never network data or the
    model-generated answer.
    """
    base = receipt.to_dict()
    evidence = receipt.evidence if isinstance(receipt.evidence, dict) else {}
    visited = evidence.get("visited_urls") or evidence.get("nav_log") or []
    if isinstance(visited, str):
        visited = [visited]
    if not isinstance(visited, list):
        visited = []
    visited = [u for u in visited if isinstance(u, str)]
    if receipt.final_url and receipt.final_url not in visited:
        visited = list(visited) + [receipt.final_url]

    requests = _request_entries(evidence.get("requests"))
    request_audit_malformed = "requests" in evidence and not _request_entries_audit_complete(evidence.get("requests"))
    redirects = _url_entries(evidence.get("redirect_chain"))
    operator_scope_violations = _url_entries(evidence.get("operator_scope_violation_urls"))
    network: list[str] = []
    for url in _url_entries(evidence.get("network_urls")) + _url_entries(requests) + redirects:
        if url not in network:
            network.append(url)
    page_evidence = _page_evidence(evidence)
    quotes = _verifier_quotes(page_evidence)
    # Preserve typed external-block gate summary and explicit boolean challenge flags separately
    # from untrusted page evidence so Compass never loses typed bot_challenge/sign-in gates or
    # guesses from arbitrary error text.
    challenge_flags = {
        key: True
        for key in ("captcha_detected", "turnstile_detected", "human_verification_required")
        if evidence.get(key) is True
    }
    raw_ext_block = evidence.get("external_block")
    if isinstance(raw_ext_block, dict) and raw_ext_block.get("kind"):
        external_block_gate = {
            "kind": str(raw_ext_block.get("kind") or ""),
            "status": raw_ext_block.get("status"),
            "reason": str(raw_ext_block.get("reason") or "")[:240],
            **challenge_flags,
        }
    elif challenge_flags:
        external_block_gate = {
            "kind": "bot_challenge",
            "status": evidence.get("external_status"),
            "reason": ", ".join(key.replace("_", " ") for key in sorted(challenge_flags)),
            **challenge_flags,
        }
    else:
        external_block_gate = None
    # Network/request data lives only in the dedicated safety fields, not in the raw contract copy.
    base["evidence"] = dict(page_evidence)
    if external_block_gate is not None:
        base["external_block_gate"] = dict(external_block_gate)
    record_identity = plan_cache.receipt_record_identity(receipt)
    if record_identity is not None:
        # This is a leaf-owned execution contract, not untrusted page evidence.  Keep it as a
        # dedicated receipt field and never fold it into ``evidence``/provenance.
        base["record_identity"] = dict(record_identity)
    else:
        base.pop("record_identity", None)
    held = receipt_usd_held(receipt)
    if held:
        base["usd_held"] = held
    final_text = receipt.final_text or ""
    page_excerpt = export_page_excerpt(final_text, receipt.output)
    status, verified, errors = receipt.status, receipt.verified, list(receipt.errors or [])
    if evidence.get("requests_truncated"):
        # An incomplete request audit cannot show the step stayed within its effect class.
        status, verified = "failed", False
        if AUDIT_TRUNCATED_ERROR not in errors:
            errors.insert(0, AUDIT_TRUNCATED_ERROR)
        base.update(status=status, verified=verified, errors=errors)
    return {
        "ok": status == "ok" and verified,
        "status": status,
        "verified": verified,
        "task_id": receipt.task_id,
        "site": receipt.site,
        "task_kind": receipt.task_kind,
        "effect_class": receipt.effect_class,
        "output": receipt.output,
        "output_type": receipt.output_type,
        "final_url": receipt.final_url,
        "final_title": receipt.final_title,
        "visited_urls": visited,
        "network_urls": network,
        "requests": requests,
        "redirect_chain": redirects,
        "operator_scope_violation_urls": operator_scope_violations,
        "page_excerpt": page_excerpt,
        "page_text_excerpt": page_excerpt,
        "verifier_quote": " | ".join(quotes) or None,
        "evidence": page_evidence,
        "external_block_gate": external_block_gate,
        "record_identity": record_identity,
        "side_effects": receipt.side_effects,
        "script_actions": receipt.script_actions,
        "script_opaque_calls": receipt.script_opaque_calls,
        "reuse_tier": receipt.reuse_tier,
        "llm_calls": receipt.llm_calls,
        "usd": receipt.usd,
        "usd_held": held,
        "latency_s": receipt.latency_s,
        "errors": errors,
        "external": receipt.external,
        "session_id": receipt.session_id,
        "audit_incomplete": evidence_audit_incomplete(evidence) or request_audit_malformed,
        "request_audit_malformed": request_audit_malformed,
        "raw_contract": base,
    }


_CITATION_MAX_CHARS = 12000
_CITATION_MAX_VALUES = 400


def _output_scalars(value: Any, out: list[str]) -> None:
    if len(out) >= _CITATION_MAX_VALUES:
        return
    if isinstance(value, dict):
        for child in value.values():
            _output_scalars(child, out)
    elif isinstance(value, (list, tuple)):
        for child in value:
            _output_scalars(child, out)
    elif isinstance(value, (str, int, float)) and not isinstance(value, bool):
        text = str(value).strip()
        if len(text) >= 3:
            out.append(text)


def export_page_excerpt(final_text: str, output: Any) -> str:
    """The exported page text: the first FINAL_TEXT_EXPORT_CHARS, plus cited tail lines on longer pages.

    A long listing can put the extracted rows past the cap; the page lines that contain an extracted value
    are appended (verbatim, in page order, bounded) so the receipt still cites where each value came from.
    """
    head = final_text[:FINAL_TEXT_EXPORT_CHARS]
    if len(final_text) <= FINAL_TEXT_EXPORT_CHARS:
        return head
    values: list[str] = []
    _output_scalars(output, values)
    needles = {v.casefold() for v in values}
    if not needles:
        return head
    cited: list[str] = []
    used = 0
    for line in final_text[FINAL_TEXT_EXPORT_CHARS:].splitlines():
        folded = line.casefold()
        if line.strip() and any(n in folded for n in needles):
            if used + len(line) + 1 > _CITATION_MAX_CHARS:
                break
            cited.append(line)
            used += len(line) + 1
    return head + ("\n[cited page lines]\n" + "\n".join(cited) if cited else "")


TriagerAction = CompassAction
TriagerResult = CompassResult
