"""Live drift check: seed saved scripts on real read-only sites, replay them free, rerun them with
small rewordings and new values, then sweep. Paid model calls only for the seed writes/verifies and any
intent verifies; the sweep and exact replays are zero model calls.

Spend is hard-capped by ATLAS_LEDGER / ATLAS_CAP_USD; the key is read from ATLAS_OPENAI_KEY_FILE
(names only — never print or commit it).

  ATLAS_LEDGER=.../live.json ATLAS_CAP_USD=5 python -m eval.live_drift [--model gpt-6.1-sol] [--json]
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from atlas import drift, llm, store  # noqa: E402
from atlas import scriptgen as sg  # noqa: E402
from atlas.sites import site_key  # noqa: E402
from eval import bundles  # noqa: E402

# 14 candidate real read-only sites (dev3_shape set); the run seeds all of them and reports what verified.
SEED_IDS = [
    "dev3_nav_ffmpeg_ffprobe__rw", "dev3_nav_mit_hamlet__rw", "dev3_nav_fish_tutorial__rw",
    "dev3_nav_godot_gdscript__rw", "dev3_nav_mysql_json__rw", "dev3_nav_commonmark_030__rw",
    "dev3_nav_freedesktop_desktop_entry__rw", "dev3_nav_erlang_getting_started__rw",
    "dev3_nav_express_middleware__rw", "dev3_value_exif_gpsaltref__rw",
    "dev3_value_crummy_bs3__rw", "dev3_search_metacpan_moose__rw",
    "dev3_value_fileformat_snowman__rw", "dev3_value_colorhexa_websafe__rw",
]

# Small rewordings of the seeded tasks: same items, different verbs/phrasing (the seeded tasks are
# themselves "reworded" variants, so these are a second-step rewording).
REWORD = {
    "dev3_nav_ffmpeg_ffprobe__rw": "From FFmpeg's documentation index, open the documentation page for "
                                   "the FFmpeg program that analyses multimedia streams and prints their details.",
    "dev3_nav_mit_hamlet__rw": "On MIT's Shakespeare site, open the full text of the tragedy of Hamlet.",
    "dev3_nav_fish_tutorial__rw": "From the fish shell home page, open the beginner's tutorial in the "
                                  "current documentation.",
    "dev3_nav_godot_gdscript__rw": "From the Godot docs home, open the main GDScript reference page.",
    "dev3_nav_mysql_json__rw": "In the MySQL 8.4 Reference Manual, open the section about the data type "
                               "for storing JSON documents.",
    "dev3_nav_commonmark_030__rw": "From the CommonMark home page, open the spec version that came out "
                                   "in June 2021.",
    "dev3_nav_freedesktop_desktop_entry__rw": "From the freedesktop.org specs index, open the current "
                                              "version of the desktop entry specification.",
    "dev3_nav_erlang_getting_started__rw": "In the Erlang/OTP documentation, open the first page of the "
                                           "Getting Started With Erlang guide.",
    "dev3_nav_express_middleware__rw": "From the Express.js home page, open the middleware guide.",
    "dev3_value_exif_gpsaltref__rw": "In ExifTool's tag documentation, open the GPS tags table and give "
                                     "the hex tag ID for GPSAltitudeRef.",
    "dev3_value_crummy_bs3__rw": "From crummy.com, open the Beautiful Soup page and report the version "
                                 "number it shows.",
    "dev3_search_metacpan_moose__rw": "On MetaCPAN, use the search box for the Moose object system and "
                                      "open its documentation page.",
    "dev3_value_fileformat_snowman__rw": "On FileFormat.Info, open the page for Unicode SNOWMAN U+2603 "
                                         "and report its UTF-8 byte sequence.",
    "dev3_value_colorhexa_websafe__rw": "On ColorHexa, check hex color ff7f50 and report the nearest web "
                                        "safe color shown, with its hex code.",
}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--model", default="gpt-6.1-sol")
    ap.add_argument("--ids", help="comma-separated seed ids; default all")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--bundles", nargs="?", const=str(bundles.DEFAULT_DIR), default=None, metavar="DIR",
                    help="write a failure bundle per unverified run / broken sweep row (default off)")
    ap.add_argument("--run-id", default=None, help="bundle run id (default UTC timestamp)")
    args = ap.parse_args()
    run_id = args.run_id or bundles.default_run_id()
    ids = set(args.ids.split(",")) if args.ids else set(SEED_IDS)

    rows = json.loads((Path(__file__).parent / "tasks" / "dev3_shape.json").read_text(encoding="utf-8"))
    by_id = {r["id"]: r for r in rows}
    seeds = [by_id[i] for i in SEED_IDS if i in ids and i in by_id]
    report = {"model": args.model, "phases": [], "runs": []}
    t_all = time.perf_counter()

    def run_phase(name, task, reuse=True):
        t0, started = time.perf_counter(), time.time()
        out = sg.solve_script(task, args.model, reuse=reuse, legacy=False)
        if args.bundles and not out.get("verified"):  # observe only
            bundles.solve_bundle(args.bundles, run_id, "live_drift", {**task, "id": f"{name}_{task['id']}"}, out,
                                 bundles.solve_status(out, None if not out.get("answer") else False),
                                 started_at=bundles.iso(started), finished_at=bundles.utc_now(),
                                 duration_s=round(time.perf_counter() - t0, 2), phase=name)
        r = {"phase": name, "id": task["id"], "site": task["site"],
             "verified": out["verified"], "reuse": out.get("reuse"), "answer": out.get("answer"),
             "drift": out.get("drift"), "patched": out.get("patched"),
             "llm_calls": out["llm_calls"], "usd": round(out["usd"], 4),
             "latency_s": out["latency_s"], "errors": out["errors"][-2:],
             "expected": task.get("expected_answer"), "wall_s": round(time.perf_counter() - t0, 1)}
        report["runs"].append(r)
        print(json.dumps({k: r[k] for k in ("phase", "id", "verified", "reuse", "llm_calls", "usd")}),
              flush=True)
        return out

    # Phase 1 - seed: map + write + verify each site (this is the only phase that pays for writes).
    seeded = []
    for row in seeds:
        task = {"id": row["id"], "site": site_key(row["start_url"]), "start_url": row["start_url"],
                "task": row["description"]}
        out = run_phase("seed", task)
        if out["verified"]:
            row["__seeded_task"] = task
            seeded.append(row)

    # Phase 2 - exact rerun: the same task again should be a zero-call replay.
    for row in seeded:
        run_phase("exact", row["__seeded_task"])

    # Phase 3 - small rewording: intent lookup + preflight + verify (no match call on a hit).
    for row in seeded:
        base = row["__seeded_task"]
        rw = REWORD.get(row["id"])
        if rw:
            run_phase("reword", {**base, "id": base["id"] + "_r2", "task": rw})

    # Phase 4 - new-value sibling: a different item on the same kind of page (dev3 __nv variant).
    for row in seeded:
        nv = next((r for r in rows if r["base_id"] == row["base_id"] and r["variant"] == "new_value"), None)
        if nv:
            run_phase("new_value", {"id": nv["id"], "site": site_key(nv["start_url"]),
                                    "start_url": nv["start_url"], "task": nv["description"]})

    # Phase 5 - globe sweep: every saved script replayed with zero model calls.
    t0 = time.perf_counter()

    def run(path, params, site):
        res = sg.execute(Path(path), timeout=90, key=site, params=params)
        res["answer"] = sg.clean_answer(res.get("answer"))
        return res

    def check(res, entry, site):
        return sg.reuse_check(res, site, store.get(site), entry, exact=True)

    rep = drift.sweep(run, check)
    rep["wall_s"] = round(time.perf_counter() - t0, 1)
    if args.bundles:
        bundles.globe_rows(rep, args.bundles, run_id, eval_name="live_drift_sweep",
                           entry_of=store.indexed_task, version_of=store.active_version)
    report["sweep"] = rep
    print("sweep:", json.dumps(rep["counts"]), flush=True)

    report["totals"] = {
        "sites_seeded": len(seeded),
        "free_replays": sum(1 for r in report["runs"] if r["phase"] in ("exact",)
                          and r["verified"] and r["llm_calls"] == 0),
        "intent_replays": sum(1 for r in report["runs"]
                            if r["reuse"] in ("intent", "intent_host") and r["verified"]),
        "healed": sum(1 for r in report["runs"] if r.get("patched")) + rep["counts"]["healed"],
        "fell_through": sum(1 for r in report["runs"]
                          if r["phase"] in ("reword", "new_value") and r["reuse"] in (None, "shape")),
        "llm_calls": sum(r["llm_calls"] for r in report["runs"]),
        "usd": round(sum(r["usd"] for r in report["runs"]), 4),
        "wall_s": round(time.perf_counter() - t_all, 1),
        "ledger_spent": round(llm.spent(), 4),
    }
    print("TOTALS:", json.dumps(report["totals"], indent=1), flush=True)
    if args.json:
        Path("eval/results").mkdir(exist_ok=True)
        out = Path("eval/results") / f"live_drift_{int(time.time())}.json"
        out.write_text(json.dumps(report, indent=2))
        print("wrote", out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
