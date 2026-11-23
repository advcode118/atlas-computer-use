"""globe: the drift sweep. Replay every saved script with ZERO model calls against the live site and
report pass / healed / broken / drift. A replay that still passes its checks on a changed page counts
as drift: the pass stands and the new fingerprint is saved (the script heals itself for next time).

--heal MODEL: opt-in second pass over the broken rows. Each gets at most ONE PATCHER repair call
(the same one-repair limit as a live solve): patch, guard, re-run, checks, verifier. A verified patch
replaces the saved script and moves the row to "patched". Costs 1-2 model calls per attempted heal.

  python -m eval.globe [--site books.toscrape.com] [--timeout 60] [--heal gpt-6.1-sol] [--json]
"""
import argparse
import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from atlas import drift, store  # noqa: E402
from atlas import scriptgen as sg  # noqa: E402
from eval import bundles  # noqa: E402


def _write_bundles(rep, args, seen, started_at) -> None:
    try:
        def entry_of(site, key):
            return store.indexed_task(site, key)

        by_row = {}
        for row in rep["rows"]:
            e = bundles._try(entry_of, row["site"], row["task_key"]) or {}
            got = seen.get((row["site"], str(e.get("path")),
                            json.dumps(dict(e.get("params") or {}), sort_keys=True, default=str)))
            if got:
                by_row[(row["site"], row["task_key"])] = got
        paths = bundles.globe_rows(rep, args.bundles, args.run_id or bundles.default_run_id(), seen=by_row,
                                   started_at=started_at, finished_at=bundles.utc_now(), entry_of=entry_of,
                                   version_of=store.active_version)
        print(f"[bundles] wrote {len(paths)} failure bundle(s) under {args.bundles}", file=sys.stderr)
    except Exception as e:  # noqa: BLE001 - bundles never break the sweep
        print(f"[bundles] warning: {type(e).__name__}: {e}", file=sys.stderr)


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
    args = ap.parse_args()
    started_at = bundles.utc_now()
    seen = {}  # bundles only: last result per (site, path, params), read after the sweep, never fed back

    def run(path, params, site):
        t_start = time.time()
        res = sg.execute(Path(path), timeout=args.timeout, key=site, params=params)
        res["answer"] = sg.clean_answer(res.get("answer"))
        if args.bundles:
            seen[(site, str(path), json.dumps(params, sort_keys=True, default=str))] = {
                k: res.get(k) for k in ("answer", "error", "traceback", "step", "screenshot", "final_url")} | {
                "_started_at": bundles.iso(t_start), "_finished_at": bundles.utc_now()}
        return res

    def check(res, entry, site):
        return sg.reuse_check(res, site, store.get(site), entry, exact=True)

    t0 = time.perf_counter()
    rep = drift.sweep(run, check, site=args.site)

    spend = {"llm_calls": 0, "usd": 0.0}

    def _spend(r, phase):
        spend["llm_calls"] += 1
        spend["usd"] += r["usd"]

    if args.heal:  # opt-in: each broken script gets at most one PATCHER repair call
        for row in rep["rows"]:
            if row["status"] != "broken":
                continue
            entry = store.indexed_task(row["site"], row["task_key"])
            if not entry or not Path(entry["path"]).exists():
                continue
            res = run(entry["path"], dict(entry["params"]), row["site"])  # fresh failure for the patcher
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
                                  run_fn=lambda p, pa: run(p, pa, row["site"]), errors=errs)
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
