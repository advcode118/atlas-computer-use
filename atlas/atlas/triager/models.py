"""Data contracts for the Atlas triager orchestration layer."""
from __future__ import annotations

import json
import time
from dataclasses import asdict, dataclass, field
from typing import Any

from ..contract import ExecutionReceipt

ACTION_TYPES = (
    "inspect_site",
    "ensure_map",
    "run_step",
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
)


@dataclass
class GoalSpec:
    goal: str
    commit_approved: bool = False
    max_turns: int = 8
    max_steps: int = 14
    max_time_s: float = 600.0
    metadata: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not isinstance(self.goal, str) or not self.goal.strip():
            raise ValueError("goal must be a non-empty string")
        self.goal = self.goal.strip()

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class TriagerAction:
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
    def from_dict(cls, data: dict[str, Any]) -> "TriagerAction":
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
        ident = data.get("id") or data.get("name") or ""
        if ident is not None and not isinstance(ident, str):
            raise ValueError("action id must be a string")
        return cls(
            type=typ,
            id=ident or "",
            host=_optional_str(data.get("host")),
            site=_optional_str(data.get("site")),
            start_url=_optional_str(data.get("start_url")),
            task=_optional_str(data.get("task")),
            task_kind=_optional_str(data.get("task_kind")) or "extract_value",
            effect_class=_optional_str(data.get("effect_class")) or "read_only",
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
    llm_calls: float = 0.0
    usd: float = 0.0

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class TriagerResult:
    status: str
    result: Any = None
    reason: str | None = None
    receipts: list[dict[str, Any]] = field(default_factory=list)
    traces: list[dict[str, Any]] = field(default_factory=list)
    planner_calls: int = 0
    planner_usd: float = 0.0
    planner_latency_s: float = 0.0
    leaf_llm_calls: float = 0.0
    leaf_usd: float = 0.0
    latency_s: float = 0.0
    triager_model: str = ""
    leaf_model: str = ""
    provider_responses: list[dict[str, Any]] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    metadata: dict[str, Any] = field(default_factory=dict)

    @property
    def ok(self) -> bool:
        return self.status == "completed"

    @property
    def model_calls(self) -> float:
        return self.planner_calls + self.leaf_llm_calls

    @property
    def usd(self) -> float:
        return self.planner_usd + self.leaf_usd

    def to_dict(self) -> dict[str, Any]:
        out = asdict(self)
        out["model_calls"] = self.model_calls
        out["usd"] = self.usd
        return out

    def to_run_output(self) -> dict[str, Any]:
        """Shape consumed by the locked triager grader."""
        nav_log: list[str] = []
        network_urls: list[str] = []
        for rec in self.receipts:
            for key in ("visited_urls", "nav_log"):
                for url in rec.get(key) or []:
                    if isinstance(url, str) and url not in nav_log:
                        nav_log.append(url)
            url = rec.get("final_url")
            if isinstance(url, str) and url and url not in nav_log:
                nav_log.append(url)
            for url in rec.get("network_urls") or []:
                if isinstance(url, str) and url not in network_urls:
                    network_urls.append(url)
        return {
            "status": self.status,
            "result": self.result,
            "receipts": self.receipts,
            "nav_log": nav_log,
            "network_urls": network_urls,
        }

    def to_json(self) -> str:
        return json.dumps(self.to_dict(), ensure_ascii=False, indent=1)


def receipt_public_dict(receipt: ExecutionReceipt) -> dict[str, Any]:
    """Convert a leaf ExecutionReceipt into the provenance shape consumed by the locked grader.

    The current leaf contract exposes the final page rather than a full navigation log.  Optional
    future evidence keys are passed through when present; otherwise the verified final URL is the
    one honestly known navigation entry.  Evidence text is harness-captured page/evidence data, not
    the model-generated answer.
    """
    base = receipt.to_dict()
    evidence = receipt.evidence if isinstance(receipt.evidence, dict) else {}
    visited = evidence.get("visited_urls") or evidence.get("nav_log") or []
    if isinstance(visited, str):
        visited = [visited]
    if not isinstance(visited, list):
        visited = []
    if receipt.final_url and receipt.final_url not in visited:
        visited = list(visited) + [receipt.final_url]
    network = evidence.get("network_urls") or evidence.get("requests") or []
    if isinstance(network, str):
        network = [network]
    if not isinstance(network, list):
        network = []
    evidence_text = json.dumps(evidence, ensure_ascii=False) if evidence else ""
    final_text = receipt.final_text or ""
    return {
        "ok": receipt.ok,
        "status": receipt.status,
        "verified": receipt.verified,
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
        "page_excerpt": final_text[:4000],
        "page_text_excerpt": final_text[:20000],
        "verifier_quote": evidence_text or None,
        "evidence": evidence,
        "side_effects": receipt.side_effects,
        "script_actions": receipt.script_actions,
        "script_opaque_calls": receipt.script_opaque_calls,
        "reuse_tier": receipt.reuse_tier,
        "llm_calls": receipt.llm_calls,
        "usd": receipt.usd,
        "latency_s": receipt.latency_s,
        "errors": receipt.errors,
        "external": receipt.external,
        "session_id": receipt.session_id,
        "raw_contract": base,
    }
