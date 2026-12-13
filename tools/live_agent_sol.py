"""Host-only paid pilot: python -m tools.live_agent_sol --help (Linux, from the repository root)."""
from __future__ import annotations

import argparse
import importlib
import os
import sys
from pathlib import Path
from uuid import uuid4

import httpx

from bench.openai_spend import openai_project_budget_usd, openai_run_budget_usd
from tools import pr_eval

def chat_usage(raw):
    """Map text-only Chat Completions accounting to the existing strict ledger parser."""
    required = {"prompt_tokens", "completion_tokens", "total_tokens"}
    if not required <= raw.keys() or raw.keys() - required - {"prompt_tokens_details", "completion_tokens_details"}:
        raise pr_eval.Refused("Unknown or incomplete usage")
    inputs = dict(raw.get("prompt_tokens_details") or {})
    outputs = dict(raw.get("completion_tokens_details") or {})
    for details, field in ((inputs, "audio_tokens"), (outputs, "audio_tokens"),
                           (outputs, "accepted_prediction_tokens"), (outputs, "rejected_prediction_tokens")):
        if details.pop(field, 0) != 0:
            raise pr_eval.Refused("Unexpected non-text billing")
    return pr_eval.strict_usage({
        "input_tokens": raw["prompt_tokens"], "output_tokens": raw["completion_tokens"],
        "total_tokens": raw["total_tokens"], "input_tokens_details": inputs, "output_tokens_details": outputs,
    })


class SolRun(pr_eval.Budget):
    task_prefix = "live_agent"
    max_tokens = 4096  # Includes hidden reasoning.
    client: httpx.Client
    stop_reason = None

    def evaluation_ceiling(self):
        # This project has prior spend, even if a replacement file claims zero.
        if self.opening < pr_eval.money("8.583958"):  # docs/results/extdev_gpt62_20261117/ledger_summary.json
            raise pr_eval.Refused("Ledger below the documented November 17 balance; reconcile before running")
        # Unlike the historical PR experiment, this is one paired invocation.
        # The ledger's own project and per-run ceilings still apply in hold().
        return min(pr_eval.money(openai_project_budget_usd()), self.opening + pr_eval.money(openai_run_budget_usd()),
                   self.opening + self.cap)

    def complete(self, messages, params):
        if not self.held or self.halted:
            raise pr_eval.Refused("Inactive spend guard")
        tools = params.get("tools", [])
        if (not messages or not isinstance(messages, list) or not isinstance(tools, list)
                or params.get("tool_choice") not in (None, "auto", "required", "none")
                or any(tool.get("type") != "function" for tool in tools)
                or any(m.keys() - {"role", "content", "tool_calls", "tool_call_id", "name"}
                       or m.get("role") not in {"system", "developer", "user", "assistant", "tool"}
                       or not isinstance(m.get("content", ""), (str, type(None))) for m in messages)):
            raise pr_eval.Refused("Only text and function tools are approved")
        body = {"model": pr_eval.MODEL, "reasoning_effort": "medium", "store": False,
                "service_tier": "default", "max_completion_tokens": self.max_tokens, "messages": messages,
                **{k: params[k] for k in ("tools", "tool_choice", "response_format") if k in params}}
        bound = pr_eval.text_request_bound(body, len(messages) + len(tools), self.max_tokens)
        if self.total + pr_eval.money(bound["usd"]) > self.ceiling:
            self.stop_reason = "insufficient_remaining_budget"
        call = self.reserve(bound, pr_eval.MODEL)
        try:
            response = self.client.post("https://api.openai.com/v1/chat/completions", json=body)
            data = response.raise_for_status().json()
            if data.get("model") != pr_eval.MODEL or data.get("service_tier", "default") != "default":
                raise pr_eval.Refused("Unexpected billed model or tier")
            usage = chat_usage(data["usage"])
            self.settle(call, usage)
        except Exception:
            self.stop_reason = "provider_or_accounting_failure"
            if call["status"] == "reserved" and not self.halted:
                self.unresolved(call)
            raise pr_eval.Refused("Paid request failed; review ledger before retrying") from None
        return response, call["actual_usd"]

    def summary(self):
        return {"opening_usd": float(self.opening), "ceiling_usd": float(self.ceiling),
                "settled_usd": round(sum(c.get("actual_usd", 0) for c in self.calls), 6),
                "reserved_usd": round(sum(c["reserved_usd"] for c in self.calls
                                          if c["status"] in ("reserved", "unresolved")), 6),
                "requests": len(self.calls), "stop_reason": self.stop_reason}


def main():
    parser = argparse.ArgumentParser(description="One paid Sol comparison on the 12 live development tasks")
    parser.add_argument("--live", action="store_true", required=True)
    parser.add_argument("--provider-resolution-confirmed", action="store_true", required=True,
                        help="Only after verifying the Nov 16 reservation against the provider dashboard")
    parser.add_argument("--output", type=Path, required=True)
    parser.set_defaults(expanded=True, ultrafast=True, vision=False, planner=True)
    args = parser.parse_args()
    if sys.platform != "linux" or sys.prefix == sys.base_prefix or args.output.exists() or not args.output.parent.is_dir():
        parser.error("Use a Linux venv and a new report path in an existing directory")
    ledger = pr_eval.canonical_ledger()
    guard = SolRun(ledger, "live-sol-" + uuid4().hex, evaluation_cap=pr_eval.RUN_CAP)
    with guard.hold():
        # Keep optional browser dependencies out of the offline accounting checks.
        sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "atlas"))
        pilot = importlib.import_module("eval.live_agent_bench")
        key = os.environ.get("OPENAI_API_KEY", "").strip()
        if not key:
            key = (ledger.parent / "openai.key").read_text(encoding="utf8").strip()
        if not key:
            raise pr_eval.Refused("No project key configured")
        with httpx.Client(headers={"Authorization": f"Bearer {key}"}, timeout=65,
                          follow_redirects=False, trust_env=False) as client:
            guard.client = client
            pilot.run(args, pr_eval.MODEL, paid=guard)


if __name__ == "__main__":
    main()
