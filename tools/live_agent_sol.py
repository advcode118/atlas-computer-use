"""Host-only paid pilot: python -m tools.live_agent_sol --help (Linux, from the repository root)."""
from __future__ import annotations

import argparse
import importlib
import json
import os
import sys
from pathlib import Path
from uuid import uuid4

import httpx

from bench.openai_spend import openai_project_budget_usd, openai_run_budget_usd
from tools import pr_eval


def responses_body(messages, params):
    """Keep the sandbox's chat protocol; Sol requires Responses for function calls."""
    items, instructions, tools = [], [], []
    for message in messages:
        role, text = message["role"], message.get("content")
        if role in ("system", "developer"):
            if items or not isinstance(text, str):
                raise pr_eval.Refused("Unexpected system message")
            instructions.append(text)
        elif role == "tool":
            items.append({"type": "function_call_output", "call_id": message["tool_call_id"], "output": text})
        else:
            if text:
                items.append({"role": role, "content": text})
            for call in message.get("tool_calls") or []:
                function = call["function"]
                items.append({"type": "function_call", "call_id": call["id"], "name": function["name"],
                              "arguments": function["arguments"]})
    for tool in params.get("tools", []):
        function = tool["function"]
        tools.append({"type": "function", "name": function["name"], "description": function.get("description", ""),
                      "parameters": function["parameters"], "strict": False})
    body = {"model": pr_eval.MODEL, "reasoning": {"effort": "medium"}, "store": False,
            "service_tier": "default", "max_output_tokens": pr_eval.MAX_OUTPUT,
            "instructions": "\n\n".join(instructions), "input": items, "tools": tools}
    if params.get("tool_choice"):
        body["tool_choice"] = params["tool_choice"]
    if "response_format" in params:
        body["text"] = {"format": {"type": "json_schema", **params["response_format"]["json_schema"]}}
    return body


def chat_reply(data, usage):
    """Return only message content, function calls and token counts to the worker."""
    calls, text = [], []
    for item in data["output"]:
        if item["type"] == "function_call":
            calls.append({"id": item["call_id"], "type": "function",
                          "function": {"name": item["name"], "arguments": item["arguments"]}})
        elif item["type"] == "message":
            text.extend(p["text"] for p in item["content"] if p["type"] == "output_text")
    reason = "tool_calls" if calls else "stop"
    if data["status"] != "completed":
        reason, calls, text = "length", [], []
    return httpx.Response(200, json={
        "id": data["id"], "model": pr_eval.MODEL, "object": "chat.completion", "created": int(data["created_at"]),
        "choices": [{"index": 0, "finish_reason": reason, "message": {
            "role": "assistant", "content": "".join(text), "tool_calls": calls}}],
        "usage": {"prompt_tokens": usage["input_tokens"], "completion_tokens": usage["output_tokens"],
                  "total_tokens": usage["input_tokens"] + usage["output_tokens"]},
    })


class SolRun(pr_eval.Budget):
    task_prefix = "live_agent"
    max_tokens = pr_eval.MAX_OUTPUT  # Includes hidden reasoning.
    client: httpx.Client
    stop_reason = None

    def check_origin(self):
        # This project has prior spend, even if a replacement file claims zero.
        if self.opening < pr_eval.money("8.583958"):  # docs/results/extdev_gpt62_20261117/ledger_summary.json
            raise pr_eval.Refused("Ledger below the documented November 17 balance; reconcile before running")

    def evaluation_ceiling(self):
        self.check_origin()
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
        body = responses_body(messages, params)
        if any(not isinstance(v, str) for item in body["input"] for v in item.values()):
            raise pr_eval.Refused("Expected text-only input")
        bound = pr_eval.text_request_bound(body, len(body["input"]) + len(tools), self.max_tokens)
        if self.total + pr_eval.money(bound["usd"]) > self.ceiling:
            self.stop_reason = "insufficient_remaining_budget"
        call = self.reserve(bound, pr_eval.MODEL)
        try:
            response = self.client.post("https://api.openai.com/v1/responses", json=body)
            if not response.is_success:
                self.stop_reason = f"provider_http_{response.status_code}"
            data = response.raise_for_status().json()
            if data.get("model") != pr_eval.MODEL or data.get("service_tier", "default") != "default":
                raise pr_eval.Refused("Unexpected billed model or tier")
            usage = pr_eval.strict_usage(data["usage"])
            self.settle(call, usage)
        except Exception:
            self.stop_reason = self.stop_reason or "provider_or_accounting_failure"
            if call["status"] == "reserved" and not self.halted:
                self.unresolved(call)
            raise pr_eval.Refused("Paid request failed; review ledger before retrying") from None
        return chat_reply(data, usage), call["actual_usd"]

    def summary(self):
        return {"opening_usd": float(self.opening), "ceiling_usd": float(self.ceiling),
                "settled_usd": round(sum(c.get("actual_usd", 0) for c in self.calls), 6),
                "reserved_usd": round(sum(c["reserved_usd"] for c in self.calls
                                          if c["status"] in ("reserved", "unresolved")), 6),
                "requests": len(self.calls), "stop_reason": self.stop_reason}


class IndependentSolRun(SolRun):
    """One separately authorized pilot, never a reset of the historical project ledger."""

    scope = "compass-sol-independent-20261213"

    @classmethod
    def ledger_path(cls):
        return pr_eval.canonical_ledger().with_name(f"openai-spend-{cls.scope}.json")

    @classmethod
    def initialize(cls):
        path = cls.ledger_path()
        data = pr_eval.OpenAISpendLedger(path).to_dict()
        data.update(scope=cls.scope, project_budget_usd=15, per_run_budget_usd=5)
        # Exclusive creation also refuses concurrent launches and accidental reruns.
        with path.open("x", encoding="utf8") as handle:
            json.dump(data, handle)
            handle.flush()
            os.fsync(handle.fileno())

    def check_origin(self):
        if self.data.get("scope") != self.scope:
            raise pr_eval.Refused("Independent benchmark ledger identity mismatch")

    def start_repeat(self):
        """Consume one follow-up authorization under the original writer lock and balance."""
        if not self.held or not self.data.get("pr_eval_calls") or self.data.get("repeat_run_id"):
            raise pr_eval.Refused("Expected the settled original pilot without a previous repeat")
        self.data["repeat_run_id"] = self.run_id
        self.save()


def main():
    parser = argparse.ArgumentParser(description="One paid Sol comparison on the 12 live development tasks")
    parser.add_argument("--live", action="store_true", required=True)
    funding = parser.add_mutually_exclusive_group(required=True)
    funding.add_argument("--provider-resolution-confirmed", action="store_true",
                         help="Only after verifying the Nov 16 reservation against the provider dashboard")
    funding.add_argument("--independent-20261213", action="store_true",
                         help="Start the separately approved Dec 13 pilot once, with its own ledger")
    funding.add_argument("--repeat-20261213", dest="repeat", action="store_true",
                         help="Run the approved cold/repeat follow-up once using the existing independent balance")
    parser.add_argument("--output", type=Path, required=True)
    parser.set_defaults(expanded=True, ultrafast=True, vision=False, planner=True)
    args = parser.parse_args()
    if sys.platform != "linux" or sys.prefix == sys.base_prefix or args.output.exists() or not args.output.parent.is_dir():
        parser.error("Use a Linux venv and a new report path in an existing directory")
    runner = IndependentSolRun if args.independent_20261213 or args.repeat else SolRun
    ledger = runner.ledger_path()
    if args.independent_20261213:
        IndependentSolRun.initialize()
    guard = runner(ledger, "live-sol-" + uuid4().hex, evaluation_cap=pr_eval.RUN_CAP)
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
            if args.repeat:
                guard.start_repeat()
            pilot.run(args, pr_eval.MODEL, paid=guard)


if __name__ == "__main__":
    main()
