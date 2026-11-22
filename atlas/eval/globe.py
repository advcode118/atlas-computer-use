"""globe: the drift sweep. Replay every saved script with ZERO model calls against the live site and
report pass / healed / broken / drift. A replay that still passes its checks on a changed page counts
as drift: the pass stands and the new fingerprint is saved (the script heals itself for next time).

  python -m eval.globe [--site books.toscrape.com] [--timeout 60] [--json]
"""
import argparse
import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from atlas import drift, store  # noqa: E402
from atlas import scriptgen as sg  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--site", help="sweep only this site's scripts")
    ap.add_argument("--timeout", type=int, default=90, help="per-script browser timeout, seconds")
    ap.add_argument("--json", action="store_true", help="print the full row list as JSON")
    args = ap.parse_args()

    def run(path, params, site):
        res = sg.execute(Path(path), timeout=args.timeout, key=site, params=params)
        res["answer"] = sg.clean_answer(res.get("answer"))
        return res

    def check(res, entry, site):
        return sg.reuse_check(res, site, store.get(site), entry, exact=True)

    t0 = time.perf_counter()
    rep = drift.sweep(run, check, site=args.site)
    rep["wall_s"] = round(time.perf_counter() - t0, 1)
    if args.json:
        print(json.dumps(rep, indent=2))
    else:
        for r in rep["rows"]:
            line = f"{r['status']:>6}  {r['site']}  {r['task_key'][:80]}  ({r['s']}s)"
            print(line + (f"  {r['why']}" if r["why"] else ""))
        print(f"\npass={rep['counts']['pass']} drift={rep['counts']['drift']} "
              f"healed={rep['counts']['healed']} broken={rep['counts']['broken']} "
              f"of {rep['total']} scripts, {rep['wall_s']}s, 0 model calls")
    return 0


if __name__ == "__main__":
    sys.exit(main())
