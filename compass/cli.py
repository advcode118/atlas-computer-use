"""Compass v1 command-line interface (`compass run`, `compass stats`, `compass skills`)."""
from __future__ import annotations

import argparse
import json
import sys

import compass
from compass.store import CompassStore


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="compass", description="Compass v1 — fast, verified web skill reuse.")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_run = sub.add_parser("run", help="Run a web task with verified live extraction and automatic Browser Use fallback")
    p_run.add_argument("task", help="Task / question to answer")
    p_run.add_argument("--url", "-u", default="", help="Starting URL")
    p_run.add_argument("--db", default=None, help="Path to local SQLite DB")
    p_run.add_argument("--model", default="gpt-6.1-sol", help="OpenAI model (default: gpt-6.1-sol)")
    p_run.add_argument("--no-fallback", action="store_true", help="Return 'unsure' instead of falling back to Browser Use")
    p_run.add_argument("--no-learn", action="store_true", help="Do not save learned skills")
    p_run.add_argument("--json", action="store_true", dest="as_json", help="Print full JSON result")

    p_stats = sub.add_parser("stats", help="Show reuse hits, learned skills, and estimated time & cost saved")
    p_stats.add_argument("--db", default=None, help="Path to local SQLite DB")
    p_stats.add_argument("--json", action="store_true", dest="as_json", help="Print stats as JSON")
    p_stats.add_argument("--reset", action="store_true", help="Reset run telemetry counters (keeps learned skills)")

    p_skills = sub.add_parser("skills", help="List learned parameterised site skills in local SQLite")
    p_skills.add_argument("--db", default=None, help="Path to local SQLite DB")

    args = parser.parse_args(argv)

    if args.cmd == "run":
        res = compass.run(
            args.task,
            args.url,
            db_path=args.db,
            model=args.model,
            fallback=not args.no_fallback,
            learn=not args.no_learn,
        )
        if args.as_json:
            print(json.dumps(res.to_dict(), indent=2, ensure_ascii=False))
        else:
            if res.ok:
                print(res.answer, flush=True)  # the skill is still being written; do not make the reader wait for it
                ev_url = res.evidence[0].url if res.evidence else ""
                print(
                    f"\n[{res.source}] {res.elapsed_s:.2f}s | {res.model_calls} call(s) | "
                    f"${res.usd:.5f} | evidence: {ev_url}",
                    file=sys.stderr,
                )
            else:
                print(f"{res.status}: {res.reason or 'unsure'}", file=sys.stderr)
                sys.exit(1)
        return

    if args.cmd == "stats":
        if args.reset:
            compass.reset_stats(args.db)
        data = compass.stats(args.db)
        if args.as_json:
            print(json.dumps(data, indent=2))
        else:
            print(compass.format_stats(data))
        return

    if args.cmd == "skills":
        store = CompassStore(args.db)
        try:
            skills = store.all_skills()
            if not skills:
                print(f"No learned skills yet in {store.path}")
                return
            for sk in skills:
                params = ", ".join(sk["example_params"].keys()) or "(none)"
                print(
                    f"- {sk['skill_id']}  [{sk['primary_site']}]  uses={sk['uses']} failures={sk['failures']}  "
                    f"params=({params})\n    {sk['summary']}"
                )
        finally:
            store.close()


if __name__ == "__main__":
    main()
