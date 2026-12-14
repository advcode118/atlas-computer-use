"""Restricted subprocess worker for isolated Compass native_lookup evaluation.

Installs a startup `sys.meta_path` import blocker BEFORE importing candidate code,
verifies zero provider API credentials exist in the worker environment, receives ONLY
a single task goal per JSON request on stdin (never the manifest or expected answers),
and returns the serialized result + exact captured document bytes on stdout.
"""
from __future__ import annotations

import base64
import dataclasses
import json
import os
import sys
from typing import Any

_FORBIDDEN_MODULES = frozenset({
    "openai",
    "anthropic",
    "browser_use",
    "litellm",
    "langchain",
    "langchain_core",
    "langchain_openai",
    "langchain_anthropic",
})
_FORBIDDEN_ENV_KEYS = frozenset({
    "OPENAI_API_KEY",
    "ANTHROPIC_API_KEY",
    "GEMINI_API_KEY",
    "GOOGLE_API_KEY",
    "AZURE_OPENAI_API_KEY",
    "OPENROUTER_API_KEY",
})


class _StartupImportBlocker:
    def find_spec(self, fullname: str, path=None, target=None):
        top = fullname.split(".", 1)[0]
        if top in _FORBIDDEN_MODULES:
            raise RuntimeError(f"forbidden_llm_or_fallback_import:{fullname}")
        return None


def _install_guards() -> None:
    leaked_env = [k for k in _FORBIDDEN_ENV_KEYS if os.environ.get(k)]
    if leaked_env:
        raise RuntimeError(f"forbidden_credentials_in_worker_env:{sorted(leaked_env)}")
    already = [m for m in _FORBIDDEN_MODULES if m in sys.modules]
    if already:
        raise RuntimeError(f"forbidden_modules_preloaded:{sorted(already)}")
    sys.meta_path.insert(0, _StartupImportBlocker())


def main() -> None:
    _install_guards()
    # Candidate is imported ONLY AFTER startup import blocker and credential checks pass!
    from atlas.compass.native_lookup import native_lookup

    for raw_line in sys.stdin:
        line = raw_line.strip()
        if not line:
            continue
        req = json.loads(line)
        captured_list: list[dict[str, Any]] = []
        res = native_lookup(
            str(req["goal"]),
            timeout_s=float(req.get("timeout_s", 15.0)),
            allow_local=bool(req.get("allow_local", False)),
            allow_volatile_one_shot=bool(req.get("allow_volatile_one_shot", False)),
            document_observer=captured_list.append,
        )
        loaded_after = [m for m in _FORBIDDEN_MODULES if m in sys.modules]
        if loaded_after:
            raise RuntimeError(f"forbidden_modules_loaded_during_execution:{sorted(loaded_after)}")

        cap = captured_list[0] if captured_list else None
        cap_out = None
        if cap is not None:
            body_bytes = cap.get("body") or b""
            cap_out = {
                "url": cap.get("url"),
                "response_url": cap.get("response_url"),
                "final_url": cap.get("final_url"),
                "http_status": cap.get("http_status"),
                "mime": cap.get("mime"),
                "redirected": cap.get("redirected"),
                "headers": cap.get("headers"),
                "stylesheets": cap.get("stylesheets"),
                "body_b64": base64.b64encode(body_bytes).decode("ascii") if body_bytes else "",
            }

        out = {
            "status": res.status,
            "answer": res.answer,
            "reason": res.reason,
            "binding_type": type(res.binding).__name__ if res.binding is not None else None,
            "binding": dataclasses.asdict(res.binding) if res.binding is not None else None,
            "trace": dataclasses.asdict(res.trace),
            "captured": cap_out,
            "worker_guards": {
                "credentials_stripped": True,
                "pre_import_blocker_active": True,
                "forbidden_modules_loaded": loaded_after,
            },
        }
        sys.stdout.write(json.dumps(out) + "\n")
        sys.stdout.flush()


if __name__ == "__main__":
    main()
