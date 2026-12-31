"""An agent with a browser MCP server: python benchmarks/agent_v1/run.py <label> --server compass|playwright --tasks <file>

This is how most people use Compass: their own agent (here an OpenAI model in a plain tool loop) connects to the server over
stdio and is asked for things. Every task is a new conversation, as in a new chat. The tasks of one family run in order against
one server that keeps its files, so Compass can use what it saved. Counted for each task: model turns, tool calls, tokens in
(all, and from the cache), tokens out, cost and time. ``--cap`` stops starting new tasks past that spend.
"""
from __future__ import annotations

import argparse
import json
import os
import queue
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT), str(ROOT / "atlas")]

from benchmarks.actions_v1.run import LEDGER, LEDGER_CAP, NEBIUS_CAP_USD, NEBIUS_LEDGER, grade  # noqa: E402
from compass.spend import SpendLedger, _worst_case_usd, extract_usage, is_nebius, price_usd, resolve_key, responses_url  # noqa: E402

PLAYWRIGHT = "@playwright/mcp@0.0.84"
SYSTEM = ("You are a helpful assistant. You can use the browser tools of the connected MCP server to do what the user asks. "
          "The user has approved ordinary sends such as signing in to a demo site, searching or adding to a cart. "
          "When you have the answer, reply with only the answer, in a few words.")
LOCK = threading.Lock()
SPENT = [0.0]


class Server:
    """One MCP server on stdio, spoken to in plain JSON-RPC (the same few lines for every server)."""

    def __init__(self, cmd: list[str], env: dict[str, str], cwd: str):
        self.p = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, env=env, cwd=cwd,
                                  encoding="utf-8", errors="replace", bufsize=1)
        self.q: queue.Queue = queue.Queue()
        threading.Thread(target=self._read, daemon=True).start()
        self.n = 0
        got = self.ask("initialize", {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "agent-bench", "version": "1"}}, 90)
        self.instructions = got.get("instructions") or ""
        self._send({"jsonrpc": "2.0", "method": "notifications/initialized"})
        self.tools = self.ask("tools/list", {}, 60)["tools"]

    def _read(self):
        for line in self.p.stdout:
            try:
                self.q.put(json.loads(line))
            except ValueError:
                pass
        self.q.put(None)

    def _send(self, msg: dict):
        self.p.stdin.write(json.dumps(msg) + "\n")
        self.p.stdin.flush()

    def ask(self, method: str, params: dict, timeout: float = 120) -> dict:
        self.n += 1
        self._send({"jsonrpc": "2.0", "id": self.n, "method": method, "params": params})
        end = time.time() + timeout
        while True:
            msg = self.q.get(timeout=max(0.1, end - time.time()))
            if msg is None:
                raise RuntimeError("the server ended")
            if msg.get("id") == self.n and "method" not in msg:
                if "error" in msg:
                    return {"content": [{"type": "text", "text": json.dumps(msg["error"])}], "isError": True}
                return msg["result"]
            if "method" in msg and "id" in msg:  # the server asks the client something: this client offers nothing
                self._send({"jsonrpc": "2.0", "id": msg["id"], "error": {"code": -32601, "message": "not supported"}})

    def call(self, name: str, args: dict) -> str:
        got = self.ask("tools/call", {"name": name, "arguments": args})
        return "\n".join(c.get("text") or f"[{c.get('type')}]" for c in got.get("content") or [])

    def close(self):
        try:
            self.p.stdin.close()
            self.p.wait(15)
        except Exception:  # noqa: BLE001
            subprocess.run(["taskkill", "/T", "/F", "/PID", str(self.p.pid)], capture_output=True) if os.name == "nt" else self.p.kill()


def server(kind: str, home: str, traces: str = "", code: str = "") -> Server:
    env = {**os.environ, "PYTHONUTF8": "1"}
    if kind == "compass":
        at = Path(code) if code else ROOT  # another checkout, to compare two versions of Compass
        env["PYTHONPATH"] = os.pathsep.join([str(at), str(at / "atlas")])
        env.pop("OPENAI_API_KEY", None)
        env["COMPASS_TRACE_DIR"] = traces
        return Server([sys.executable, "-m", "compass.mcp_server", "--db", str(Path(home) / "c.db"), "--downloads", home], env, home)
    return Server([shutil.which("npx") or "npx", "-y", PLAYWRIGHT, "--headless", "--isolated"], env, home)


def chat(srv: Server, task: str, model: str, effort: str, ledger: SpendLedger, http: httpx.Client, max_turns: int, log: list) -> dict:
    tools = [{"type": "function", "name": t["name"], "description": t.get("description") or "", "parameters": t["inputSchema"], "strict": False}
             for t in srv.tools]
    head = SYSTEM + (f"\n\n# The browser server says\n{srv.instructions}" if srv.instructions else "")
    items: list[dict] = [{"role": "user", "content": task}]
    out = {"answer": None, "turns": 0, "tool_calls": 0, "in": 0, "cached": 0, "out": 0, "usd": 0.0, "model_s": 0.0, "tool_s": 0.0, "tools": [], "each_turn": []}
    key = resolve_key(model)
    began = time.time()
    while out["turns"] < max_turns and time.time() - began < 300:
        body = {"model": model, "instructions": head, "input": items, "tools": tools, "max_output_tokens": 8000, "store": False,
                "reasoning": {"effort": effort}, "include": ["reasoning.encrypted_content"], "prompt_cache_key": "agent_v1"}
        raw = json.dumps(body).encode()
        token = ledger.reserve(_worst_case_usd(model, len(raw), 8000))
        t0 = time.time()
        try:
            for attempt in range(3):
                r = http.post(responses_url(model), content=raw, headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"}, timeout=120)
                if r.status_code not in (429, 500, 502, 503, 504):
                    break
                time.sleep(2 * (attempt + 1))
            if r.status_code >= 400:
                raise RuntimeError(f"HTTP {r.status_code}: {r.text[:300]}")
            data = r.json()
            n_in, cached, n_out, written = extract_usage(data)
            usd = price_usd(model, n_in, n_out, cached, written)
            ledger.settle(token, model=model, tag="agent_v1", input_tokens=n_in, cached_tokens=cached, output_tokens=n_out, usd=usd)
            token = ""
        finally:
            if token:
                ledger.release(token)
        out["model_s"] += time.time() - t0
        out["turns"] += 1
        for k, v in (("in", n_in), ("cached", cached), ("out", n_out), ("usd", usd)):
            out[k] += v
        out["each_turn"].append([n_in, cached, written, n_out])
        items += data["output"]
        calls = [o for o in data["output"] if o["type"] == "function_call"]
        said = "".join(c.get("text") or "" for o in data["output"] if o["type"] == "message" for c in o["content"])
        if not calls:
            out["answer"] = said.strip()
            break
        for c in calls:
            t0 = time.time()
            try:
                args = json.loads(c["arguments"] or "{}")
                text = srv.call(c["name"], args)
            except Exception as exc:  # noqa: BLE001
                args, text = c["arguments"], f"error: {type(exc).__name__}: {exc}"
            took = time.time() - t0
            out["tool_s"] += took
            out["tool_calls"] += 1
            out["tools"].append(c["name"])
            log.append({"tool": c["name"], "args": args, "s": round(took, 2), "chars": len(text), "text": text})
            items.append({"type": "function_call_output", "call_id": c["call_id"], "output": text})
    out["s"] = round(time.time() - began, 2)
    for k in ("usd", "model_s", "tool_s"):
        out[k] = round(out[k], 5)
    return out


def says_it(answer: str | None, value: str) -> bool:
    rest = (answer or "").replace(",", "").casefold()
    return bool(re.search(rf"(?<![\w.]){re.escape(value.casefold())}(?![\w]|\.\d)", rest))


def family_run(tasks: list[dict], a, outdir: Path, ledger: SpendLedger) -> list[dict]:
    rows: list[dict] = []
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as home, httpx.Client() as http:
        if a.seed:
            shutil.copy(a.seed, Path(home) / "c.db")
        srv = server(a.server, home, str(outdir / "traces"), a.code)
        try:
            for t in tasks:
                with LOCK:
                    if SPENT[0] >= a.cap:
                        print(f"cap ${a.cap} reached; skipping {t['id']}", flush=True)
                        break
                if a.fresh and rows:  # a new conversation connects anew
                    srv.close()
                    srv = server(a.server, home, str(outdir / "traces"), a.code)
                log: list = []
                try:
                    got = chat(srv, t["task"], a.model, a.effort, ledger, http, a.max_turns, log)
                except Exception as exc:  # noqa: BLE001
                    got = {"answer": None, "error": f"{type(exc).__name__}: {exc}", "s": 0.0, "usd": 0.0}
                row = {"id": t["id"], "family": t["family"], "role": t["role"], "server": a.server, "expected": t["expected"], **got}
                if isinstance(t["expected"], list):  # one task for several things: right when each value is in the answer
                    row["found"] = sum(says_it(row["answer"], x) for x in t["expected"])
                    row["grade"] = "correct" if row["found"] == len(t["expected"]) else "wrong" if row["answer"] else "none"
                else:
                    row["grade"] = grade(row["answer"], t["expected"], "")
                rows.append(row)
                (outdir / "logs" / f"{t['id']}.json").write_text(json.dumps(log, ensure_ascii=False, indent=1), encoding="utf-8")
                with LOCK:
                    SPENT[0] += row["usd"]
                    with (outdir / "rows.jsonl").open("a", encoding="utf-8") as fh:
                        fh.write(json.dumps(row, ensure_ascii=False) + "\n")
                    print(f"{row['id']:26s} {row['role']:8s} {row['grade']:7s} {row['s']:6.1f}s ${row['usd']:.4f} turns={row.get('turns')} "
                          f"in={row.get('in')} {row.get('tools')} {str(row['answer'])[:50]!r} {row.get('error', '')}", flush=True)
        finally:
            srv.close()
    return rows


def report(rows: list[dict]) -> str:
    out = []
    for name, xs in (("all", rows), ("first", [x for x in rows if x["role"] == "learn"]), ("repeats", [x for x in rows if x["role"] != "learn"])):
        done = [x for x in xs if "error" not in x]
        if done:
            n = len(done)
            out.append(f"{name:8s} n={len(xs)} right={sum(x['grade'] == 'correct' for x in xs)} wrong={sum(x['grade'] == 'wrong' for x in xs)} "
                       + " ".join(f"{k}={sum(x[k] for x in done) / n:.4g}" for k in ("s", "model_s", "tool_s", "turns", "tool_calls", "in", "cached", "out", "usd")))
    return "\n".join(out)


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("label")
    ap.add_argument("--server", choices=["compass", "playwright"], default="compass")
    ap.add_argument("--tasks", required=True)
    ap.add_argument("--families", default="")
    ap.add_argument("--code", default="", help="checkout whose Compass to serve; this one by default")
    ap.add_argument("--fresh", action="store_true", help="start the server anew for every task, as most apps do for a conversation")
    ap.add_argument("--seed", default="", help="a Compass database to begin with, so there are saved routes of other sites")
    ap.add_argument("--roles", default="", help="e.g. learn,sibling,reworded")
    ap.add_argument("--model", default="gpt-6.2-sol")
    ap.add_argument("--effort", default="low")
    ap.add_argument("--workers", type=int, default=3)
    ap.add_argument("--max-turns", type=int, default=25)
    ap.add_argument("--cap", type=float, default=1.0)
    a = ap.parse_args()
    ledger_path, ledger_cap = (NEBIUS_LEDGER, NEBIUS_CAP_USD) if is_nebius(a.model) else (LEDGER, LEDGER_CAP)
    by: dict[str, list[dict]] = {}
    for t in json.loads(Path(a.tasks).read_text(encoding="utf-8"))["blind"]:
        if (not a.families or t["family"] in a.families.split(",")) and (not a.roles or t["role"] in a.roles.split(",")):
            by.setdefault(t["family"], []).append(t)
    outdir = ROOT / "benchmarks" / "agent_v1" / "results" / f"{a.label}_{a.server}_{time.strftime('%m%d_%H%M%S')}"
    (outdir / "logs").mkdir(parents=True)
    from benchmarks.integrity import preflight_check
    from benchmarks.reproducibility import collect_reproducibility_metadata, hash_evidence_files, write_run_metadata

    preflight_check(
        tasks_path=a.tasks,
        outdir=outdir,
        ledger_path=ledger_path,
        cap_usd=ledger_cap,
        model=a.model,
        require_api_key=True,
        require_packages=("httpx",),
        strict=True,
    )
    repro = collect_reproducibility_metadata(
        repo_root=ROOT,
        benchmark="agent_v1",
        model=a.model,
        effort=a.effort,
        workload_path=a.tasks,
        grader_paths=(__file__, str(ROOT / "benchmarks" / "actions_v1" / "run.py")),
        configuration={"label": a.label, "server": a.server, "code": subprocess.run(["git", "-C", a.code or str(ROOT), "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip(), "families": a.families, "roles": a.roles, "workers": a.workers, "fresh": a.fresh, "seed": Path(a.seed).name},
        execution_budgets={"cap_usd": a.cap, "max_turns": a.max_turns},
        evidence_dir=outdir / "logs",
        detect_browser=True,
    )
    repro["expected_task_count"] = sum(len(ts) for ts in by.values())
    write_run_metadata(outdir / "metadata.json", repro)
    ledger = SpendLedger(ledger_path, cap_usd=ledger_cap)
    with ThreadPoolExecutor(a.workers) as ex:
        rows = [r for rs in ex.map(lambda ts: family_run(ts, a, outdir, ledger), by.values()) for r in rs]
    repro["evidence_hashes"] = hash_evidence_files(
        outdir / "logs", extra_files=[outdir / "rows.jsonl"], base_dir=outdir
    )
    repro["completed_rows"] = len(rows)
    repro["spent_usd"] = round(SPENT[0], 6)
    write_run_metadata(outdir / "metadata.json", repro)
    text = report(rows)
    (outdir / "report.txt").write_text(text + "\n", encoding="utf-8")
    print(text, f"\nspent this run: ${SPENT[0]:.4f}; results in {outdir}", sep="")
