"""globe: the drift sweep. Replay every saved script with ZERO model calls against the live site and
report pass / healed / broken / drift. A replay that still passes its checks on a changed page counts
as drift: the pass stands and the new fingerprint is saved (the script heals itself for next time).

--heal MODEL: opt-in second pass over the broken rows. Each gets at most ONE PATCHER repair call
(the same one-repair limit as a live solve): patch, guard, re-run, checks, verifier. A verified patch
replaces the saved script and moves the row to "patched". Costs 1-2 model calls per attempted heal.

  python -m eval.globe [--site books.toscrape.com] [--timeout 60] [--heal gpt-6.1-sol] [--json]
  CI (no DB, no keys): python -m eval.replay_lib import --into DB; ATLAS_DB=DB python -m eval.globe --ci --min-scripts 1
"""
import argparse
import hashlib
import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from atlas import drift, store  # noqa: E402
from atlas import scriptgen as sg  # noqa: E402
from eval import bundles  # noqa: E402


def _bundle_task_id(site: str, task_key: str, contract_key: str) -> str:
    """Readable bundle identity whose hash is bound to the exact (site, task, contract) triple."""
    contract_key = contract_key or ""
    identity = json.dumps([site, task_key, contract_key], ensure_ascii=False, separators=(",", ":"))
    digest = hashlib.sha1(identity.encode("utf-8")).hexdigest()[:10]
    return f"{site}__{task_key}__contract:{contract_key}__{digest}"


def _write_bundles(rep, args, seen, started_at) -> None:
    try:
        def entry_of(site, key, contract_key=""):
            kwargs = {"contract_key": contract_key} if contract_key else {}
            return store.indexed_task(site, key, **kwargs)

        by_row = {}
        for row in rep["rows"]:
            contract_key = row.get("contract_key", "") or ""
            got = seen.get((row["site"], row["task_key"], contract_key))
            if got:
                by_row[(row["site"], row["task_key"], contract_key)] = got

        paths = []
        run_id = args.run_id or bundles.default_run_id()
        finished_at = bundles.utc_now()
        for row in rep["rows"]:
            if row.get("status") in bundles.PASS_STATUSES:
                continue
            site, key = row.get("site"), row.get("task_key")
            contract_key = row.get("contract_key", "") or ""
            res = by_row.get((site, key, contract_key)) or {}
            entry = bundles._try(entry_of, site, key, contract_key) or {}
            p = bundles.write_bundle(
                run_id, "globe", _bundle_task_id(site, key, contract_key), out_dir=args.bundles,
                prompt=key, site=site, status=row.get("status"),
                map_version=bundles._try(store.active_version, site), saved_shape=entry.get("key") or key,
                generated_script=bundles.read_script(entry.get("path")), failing_step=res.get("step"),
                error=res.get("error") or row.get("why") or None, traceback=res.get("traceback"),
                screenshot=res.get("screenshot"), final_answer=res.get("answer"),
                verifier={"verdict": "fail", "why": row.get("why") or None, "quote": None},
                started_at=res.get("_started_at") or started_at,
                finished_at=res.get("_finished_at") or finished_at,
                duration_s=row.get("s"), atlas_spend={"llm_calls": 0, "usd": 0.0},
                extra={"drift": row.get("drift"), "final_url": res.get("final_url"),
                       "contract_key": contract_key})
            if p:
                paths.append(p)
        print(f"[bundles] wrote {len(paths)} failure bundle(s) under {args.bundles}", file=sys.stderr)
        bundles.write_index(args.bundles)
    except Exception as e:  # noqa: BLE001 - bundles never break the sweep
        print(f"[bundles] warning: {type(e).__name__}: {e}", file=sys.stderr)


def _sweep_execution_plan(site: str | None) -> list[dict]:
    """The executable sweep rows in drift.sweep order, with the binding fingerprint used to check alignment."""
    plan = []
    for row in store.all_indexed():
        if site and row["site"] != site:
            continue
        contract_key = row.get("contract_key", "") or ""
        entry = store.indexed_task(row["site"], row["task_key"], contract_key=contract_key)
        if not entry or not Path(entry["path"]).exists():
            continue
        plan.append({"key": (row["site"], row["task_key"], contract_key), "path": str(entry["path"]),
                     "params": json.dumps(dict(entry.get("params") or {}), sort_keys=True, default=str)})
    return plan


def _library_too_small(n: int, site: str | None) -> str | None:
    """None if at least n tasks are indexed (in site, if given), else a message naming the library it read."""
    if store.use_pg():
        where = "Postgres at ATLAS_DB_URL"
    else:
        where = f"SQLite file {store.DB} (set by ATLAS_DB; default atlas/data/atlas.db, git-ignored)"
        if not Path(store.DB).exists():  # do not create an empty DB just to count it
            return (f"globe: no script library: {where} does not exist. Build one with "
                    f"`python -m eval.replay_lib import --into PATH` and set ATLAS_DB=PATH.")
    got = sum(1 for r in store.all_indexed() if not site or r["site"] == site)
    if got >= n:
        return None
    return (f"globe: library too small: {got} indexed task(s){f' on {site}' if site else ''} in {where}, "
            f"need --min-scripts {n}. The library or ATLAS_DB is missing or wrong.")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--site", help="sweep only this site's scripts")
    ap.add_argument("--timeout", type=int, default=90, help="per-script browser timeout, seconds")
    ap.add_argument("--heal", metavar="MODEL", help="after the sweep, try ONE patch repair per broken script")
    ap.add_argument("--json", action="store_true", help="print the full row list as JSON")
    ap.add_argument("--bundles", nargs="?", const=str(bundles.DEFAULT_DIR), default=None, metavar="DIR",
                    help="write a failure bundle per non-passing row under DIR/<run-id>/ "
                         "(bare flag: atlas/eval/bundles; default off)")
    ap.add_argument("--run-id", default=None, help="bundle run id (default UTC timestamp, e.g. 20261123T020000Z)")
    ap.add_argument("--min-scripts", type=int, default=0, metavar="N",
                    help="exit 2 if fewer than N tasks are indexed (in the --site, if given): a missing library "
                         "must not pass as 0 of 0")
    ap.add_argument("--ci", action="store_true",
                    help="CI mode: refuse every model-call path (--heal) and block llm calls in this process")
    args = ap.parse_args()
    if args.ci and args.heal:
        print("globe: --ci refuses --heal (it makes model calls); CI replays with zero model calls", file=sys.stderr)
        return 2
    if args.ci:
        from atlas import llm

        def _blocked(*a, **k):
            raise RuntimeError("globe --ci: model call blocked")
        llm.call = _blocked
    if args.min_scripts > 0:
        why = _library_too_small(args.min_scripts, args.site)
        if why:
            print(why, file=sys.stderr)
            return 2
    started_at = bundles.utc_now()
    seen = {}  # bundles only: last result per (site, task_key, contract_key), read after the sweep
    sweep_execution = {"active": False, "plan": iter(_sweep_execution_plan(args.site)) if args.bundles else iter(())}

    def run(path, params, site, task_key=None, contract_key=""):
        execution_key = None
        if args.bundles:
            if task_key is not None:
                execution_key = (site, task_key, contract_key or "")
            elif sweep_execution["active"]:
                planned = next(sweep_execution["plan"], None)
                params_json = json.dumps(dict(params or {}), sort_keys=True, default=str)
                if planned and planned["path"] == str(path) and planned["params"] == params_json:
                    execution_key = planned["key"]
        t_start = time.time()
        res = sg.execute(Path(path), timeout=args.timeout, key=site, params=params)
        res["answer"] = sg.clean_answer(res.get("answer"))
        if execution_key is not None:
            seen[execution_key] = {
                k: res.get(k) for k in ("answer", "error", "traceback", "step", "screenshot", "final_url")} | {
                "_started_at": bundles.iso(t_start), "_finished_at": bundles.utc_now()}
        return res

    def check(res, entry, site):
        return sg.reuse_check(res, site, store.get(site), entry, exact=True)

    t0 = time.perf_counter()
    sweep_execution["active"] = bool(args.bundles)
    try:
        rep = drift.sweep(run, check, site=args.site)
    finally:
        sweep_execution["active"] = False

    spend = {"llm_calls": 0, "usd": 0.0}

    def _spend(r, phase):
        spend["llm_calls"] += 1
        spend["usd"] += r["usd"]

    if args.heal:  # opt-in: each broken script gets at most one PATCHER repair call
        for row in rep["rows"]:
            if row["status"] != "broken":
                continue
            entry = store.indexed_task(row["site"], row["task_key"], contract_key=row.get("contract_key", ""))
            if not entry or not Path(entry["path"]).exists():
                continue
            contract_key = row.get("contract_key", "") or ""
            res = run(entry["path"], dict(entry["params"]), row["site"],
                      task_key=row["task_key"], contract_key=contract_key)  # fresh failure for the patcher
            why = check(res, entry, row["site"])
            if why is None:  # flaky script: the re-run passed, nothing to heal
                row.update(status="pass", why="", drift=res.get("drift"))
                rep["counts"]["broken"] -= 1
                rep["counts"]["pass"] += 1
                continue
            task = {"id": "globe", "site": row["site"], "task": row["task_key"]}
            errs = []
            got = sg.patch_repair(task, row["site"], store.get(row["site"]), entry, entry["params"],
                                  res, why, args.heal, args.heal, _spend,
                                  run_fn=lambda p, pa: run(p, pa, row["site"], task_key=row["task_key"],
                                                           contract_key=contract_key), errors=errs)
            if got:
                path, res2 = got
                row.update(status="patched", why="", answer=res2.get("answer"), drift=res2.get("drift"))
                rep["counts"]["broken"] -= 1
                rep["counts"]["patched"] = rep["counts"].get("patched", 0) + 1
            else:
                row["why"] = f"{row['why']}; heal: {errs[-1] if errs else 'no patch'}"
        rep["heal"] = {"llm_calls": spend["llm_calls"], "usd": round(spend["usd"], 4)}

    rep["wall_s"] = round(time.perf_counter() - t0, 1)
    if args.bundles:  # observe only: reads rep after every decision is made
        _write_bundles(rep, args, seen, started_at)
    if args.json:
        print(json.dumps(rep, indent=2))
    else:
        for r in rep["rows"]:
            line = f"{r['status']:>7}  {r['site']}  {r['task_key'][:80]}  ({r['s']}s)"
            print(line + (f"  {r['why']}" if r["why"] else ""))
        c = rep["counts"]
        print(f"\npass={c['pass']} drift={c['drift']} healed={c['healed']} "
              f"patched={c.get('patched', 0)} broken={c['broken']} of {rep['total']} scripts, "
              f"{rep['wall_s']}s" + ("" if not args.heal else
              f", heal pass: {spend['llm_calls']} calls ${spend['usd']:.4f}"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
