"""Atlas arm of the Atlas vs spider benchmark (see README.md). Run from atlas/ in the repo venv:

    OPENAI_API_KEY=... python -m eval.spider_bench.run_atlas [--model gpt-6.1-sol] [--cap-usd 2.0]

Fresh map store, script cache and ledger under --work. Each task goes to solve_script(reuse=True) in plain English,
in file order; a site with no map is mapped automatically inside the first task that needs it, so that time is
counted in that task (as spider's request_map is). Rows go to results/atlas.jsonl.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path
from urllib.parse import urljoin, urlparse

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path.insert(0, str(HERE))
from grade import matches  # noqa: E402


def correct_for_task(task: dict, answer, result: dict) -> bool:
    """Action tasks score only when a confirmed action actually dispatched the requested mutation."""
    correct = matches(answer, task["truth"])
    if task.get("category", task.get("kind")) == "action":
        actions = [a for a in (result.get("last_run") or {}).get("approved_actions") or [] if isinstance(a, dict)]
        submitted = [a for a in actions if a.get("submitted") is True]
        if "login" in (str(task.get("shape") or "") + " " + str(task.get("id") or "")):
            submitted = [a for a in submitted if a.get("action_kind") == "login"]
        correct = correct and bool(submitted)
    return correct


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--model", default="gpt-6.1-sol")
    ap.add_argument("--cap-usd", type=float, default=2.0)
    ap.add_argument("--work", default="/tmp/atlas-vs-spider-v2/atlas")
    ap.add_argument("--ids", default="")
    ap.add_argument("--tasks", default="tasks.json")
    ap.add_argument("--out", default="results")
    ap.add_argument("--confirm-actions", action="store_true",
                    help="let a human/policy confirm safe login/write actions instead of blocking action tasks")
    ap.add_argument("--confirm-policy", choices=["interactive", "approve-safe"], default="interactive")
    args = ap.parse_args()
    if args.confirm_policy != "interactive" and not args.confirm_actions:
        ap.error("--confirm-policy requires --confirm-actions")
    work = Path(args.work)
    work.mkdir(parents=True, exist_ok=True)
    os.environ.update(ATLAS_DB=str(work / "atlas.db"), ATLAS_LEDGER=str(work / "ledger.json"),
                      ATLAS_CAP_USD=str(args.cap_usd), ATLAS_EXPORT=str(work / "maps"),
                      ATLAS_SCRIPT_CACHE=str(work / "script_cache"))
    sys.path.insert(0, str(ROOT))
    from atlas import approval, llm, rt, store
    from atlas import scriptgen as sg

    def confirmer_for(task, confirmed):
        def confirm(req):
            if args.confirm_policy == "approve-safe":
                allowed_host = rt._host_key(task["site"])

                def host_ok(raw, base=""):
                    text = str(raw or "")
                    if not text:
                        return True
                    resolved = urljoin(str(base or task.get("start_url") or ""), text)
                    return rt._host_key(urlparse(resolved).netloc) == allowed_host

                page_host_ok = host_ok(req.get("url") or "")
                destinations = [req.get("form_action"), req.get("target_href"), req.get("control_href")]
                dest_host_ok = all(host_ok(dest, req.get("url") or "") for dest in destinations if str(dest or "").strip())
                safe_kind = req.get("action_kind") in {"login", "cart_add", "cart_update", "form_submit"}
                label = rt._action_norm(req.get("target_label") or "")
                endpoint_text = " ".join(str(dest or "") for dest in destinations)
                if (not (page_host_ok and dest_host_ok and safe_kind) or rt.COMMIT_ACTION_RX.search(label)
                        or label in rt.COMMIT_EXACT_LABELS or rt.HARD_WRITE_URL_RX.search(endpoint_text)):
                    return None
                result = approval.approve_action(req)
            else:
                result = approval.prompt_stdin(req)
            return result
        return confirm

    llm._key = lambda: os.environ["OPENAI_API_KEY"]  # key from the environment, never written to disk
    sg.OUT = (HERE / args.out / "atlas_scripts") if not args.ids else work / "generated"
    tasks = [t for t in json.loads((HERE / args.tasks).read_text(encoding="utf-8"))
             if not args.ids or t["id"] in args.ids.split(",")]
    rows = []
    for t in tasks:
        if t.get("kind") == "action" and not args.confirm_actions:
            row = {"tool": "atlas", "task_id": t["id"], "shape": t["shape"], "kind": "action", "site": t["site"],
                   "blocked": True, "reason": "needs human confirmation"}
            rows.append(row)
            print(json.dumps(row), flush=True)
            continue
        had_map = bool(store.get(t["site"]))
        confirmed = []
        t0 = time.perf_counter()
        try:
            r = sg.solve_script({k: t[k] for k in ("id", "site", "start_url", "task")}, args.model,
                                reuse=True, legacy=False,
                                confirm_action=confirmer_for(t, confirmed) if args.confirm_actions else None)
        except llm.BudgetExceeded as e:
            print(json.dumps({"stopped": str(e)}), flush=True)
            break
        except Exception as e:  # noqa: BLE001 - a crashed row is recorded, the run goes on
            r = {"errors": [f"{type(e).__name__}: {e}"]}
        wall = time.perf_counter() - t0
        sg.wait_background()  # background saves finish before the next task, outside its clock
        ans = r.get("answer")
        executed_confirmed_actions = (r.get("last_run") or {}).get("approved_actions") or []
        all_confirmed_actions = r.get("all_confirmed_actions") or executed_confirmed_actions
        correct = correct_for_task(t, ans, r)
        row = {"tool": "atlas", "task_id": t["id"], "shape": t["shape"], "site": t["site"], "answer": ans,
               "truth": t["truth"][0], "correct": correct, "kind": t.get("kind"),
               "verified": bool(r.get("verified")), "path": r.get("reuse") or ("write" if r.get("shots") else "none"),
               "wall_s": round(wall, 2), "llm_calls": r.get("llm_calls", 0), "usd": round(r.get("usd", 0.0), 5),
               "mapped": not had_map and bool(store.get(t["site"])), "timing_s": r.get("timing_s"),
               "errors": [str(e)[:400] for e in (r.get("errors") or [])[-3:]],
               **({"confirmed_actions": executed_confirmed_actions} if executed_confirmed_actions else {}),
               **({"all_confirmed_actions": all_confirmed_actions}
                  if all_confirmed_actions and all_confirmed_actions != executed_confirmed_actions else {}),
               **({"needs_approval": True, "pending_approval": r.get("pending_approval")} if r.get("needs_approval") else {})}
        rows.append(row)
        (work / "rows.jsonl").open("a", encoding="utf-8").write(json.dumps(row, ensure_ascii=False) + "\n")
        print(json.dumps(row, ensure_ascii=False), flush=True)
    if not args.ids:
        (HERE / args.out / "atlas.jsonl").write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows),
                                                      encoding="utf-8")
        (HERE / args.out / "atlas_ledger.json").write_text((work / "ledger.json").read_text(encoding="utf-8"),
                                                            encoding="utf-8")
    print(json.dumps(llm.summary()))


if __name__ == "__main__":
    main()
