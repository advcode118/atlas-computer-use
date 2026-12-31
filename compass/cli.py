"""Compass v1 command-line interface (`compass run`, `act`, `watch`, `login`, `logout`, `sessions`, `stats`, `skills`, `forget`)."""
from __future__ import annotations

import argparse
import contextlib
import json
import sys
import time

import compass
from compass import watching
from compass.browser_flags import add_browser_flags, browser_from
from compass.spend import AuthenticationError, BudgetExceeded
from compass.store import CompassStore


def _sessions(args: argparse.Namespace) -> None:
    from compass import sessions
    from compass.actions import site_of

    if args.cmd == "sessions":
        rows = sessions.saved()
        for row in rows:
            acct = f"  account={row['account']}" if row.get("account") else ""
            print(f"{row['site']}  {row['name']}{acct}  {(time.time() - row['saved_at']) / 86400:.1f} days old")
        if not rows:
            print(f"No saved sessions in {sessions.folder()}")
        return
    url = args.url if "://" in args.url else "https://" + args.url
    try:
        if args.cmd == "logout":
            gone = sessions.forget(site_of(url), args.name)
            print("Deleted. The site itself may still count you as signed in elsewhere." if gone else "There is no such session.")
            return
        if not sys.stdin.isatty():
            raise sessions.SessionError("run `compass login` yourself in a terminal: it waits for you to sign in")
        path = sessions.sign_in(
            url,
            args.name,
            wait=lambda: input("Sign in in the window that opens, then press Enter here... "),
            account=getattr(args, "account", ""),
        )
    except sessions.SessionError as exc:
        print(exc, file=sys.stderr)
        sys.exit(1)
    print(f"Kept as {args.name!r} for {site_of(url)} in {path}. Anyone who can read that file can use the account.")


def _ask(about: dict) -> bool:
    """Ask in the terminal. With nobody there to answer, the answer is no."""
    what = "\n".join(f"  {s}" for s in about.get("steps") or []) or f"  {about['action']} {about.get('control') or about.get('dialog') or ''}"
    print(f"\nThis would {about['why']} on {about['page']}:\n{what}", file=sys.stderr)
    if about.get("item"):
        print(f"  beside it: {about['item']}", file=sys.stderr)
    if about.get("account"):
        print(f"  account: {about['account']}", file=sys.stderr)
    if about.get("fields"):
        pairs = ", ".join(f"{k}={v!r}" for k, v in list(about["fields"].items())[:8])
        print(f"  fields: {pairs}", file=sys.stderr)
    if about.get("attachments"):
        files = ", ".join(f"{a.get('name')} ({a.get('size_bytes', 0)}B)" for a in about["attachments"][:5])
        print(f"  attachments: {files}", file=sys.stderr)
    if about.get("drifted"):
        print(f"  DRIFTED since approval: {about['drifted']}", file=sys.stderr)
    if not sys.stdin.isatty():
        print("Not done: nobody is here to ask. Run it in a terminal, or add --yes.", file=sys.stderr)
        return False
    return input("Go ahead? [y/N] ").strip().lower() in ("y", "yes")


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="compass", description="Compass v1 — fast, verified web skill reuse.")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_run = sub.add_parser("run", help="Run a web task with verified live extraction and automatic Browser Use fallback")
    p_run.add_argument("task", help="Task / question to answer")
    p_run.add_argument("--url", "-u", default="", help="Starting URL")
    p_run.add_argument("--db", default=None, help="Path to local SQLite DB")
    p_run.add_argument("--model", default="gpt-6.2-sol", help="OpenAI model, or maker/model for an open one on Nebius (needs NEBIUS_API_KEY; default: gpt-6.2-sol)")
    p_run.add_argument("--no-fallback", action="store_true", help="Return 'unsure' instead of falling back to Browser Use")
    p_run.add_argument("--no-learn", action="store_true", help="Do not save learned skills")
    p_run.add_argument("--json", action="store_true", dest="as_json", help="Print full JSON result")

    p_stats = sub.add_parser("stats", help="Show reuse hits, learned skills, and estimated time & cost saved")
    p_stats.add_argument("--db", default=None, help="Path to local SQLite DB")
    p_stats.add_argument("--json", action="store_true", dest="as_json", help="Print stats as JSON")
    p_stats.add_argument("--reset", action="store_true", help="Reset run telemetry counters (keeps learned skills)")

    p_skills = sub.add_parser("skills", help="List what is saved: lookups from `run` and routes from `act`")
    p_skills.add_argument("--db", default=None, help="Path to local SQLite DB")

    p_forget = sub.add_parser("forget", help="Delete a saved skill or route, or all of one site")
    p_forget.add_argument("skill_id", nargs="?", default="", help="Its id, from `compass skills`")
    p_forget.add_argument("--site", default="", help="Delete everything saved for this site instead")
    p_forget.add_argument("--db", default=None, help="Path to local SQLite DB")

    p_act = sub.add_parser("act", help="Do a task on a site: click, type, choose. Repeats replay the saved steps")
    p_act.add_argument("task", help="What to do, with every value it needs")
    p_act.add_argument("--url", "-u", default="", help="Starting URL")
    p_act.add_argument("--session", default="", metavar="NAME", help="Start signed in with a session saved by `compass login`")
    p_act.add_argument("--allow-sends", action="store_true", help="Let steps send data (sign in, submit a form, add to a cart). "
                       "You are asked before each step that buys, pays, posts, sends, deletes or books")
    p_act.add_argument("--yes", action="store_true", help="With --allow-sends: approve those too, without being asked")
    p_act.add_argument("--downloads", default=None, metavar="DIR", help="Keep the files the task downloads in this folder (else they are read, then deleted)")
    for p in (p_run, p_act):
        add_browser_flags(p)
    p_act.add_argument("--each", action="append", default=[], metavar="THING", help="Do the task for each of these (give it several times): the task "
                       "has the thing as a gap, e.g. \"the price of {product}\". Only for tasks that read")
    p_act.add_argument("--db", default=None, help="Path to local SQLite DB")
    p_act.add_argument("--model", default="gpt-6.2-sol", help="OpenAI model, or maker/model for an open one on Nebius (needs NEBIUS_API_KEY; default: gpt-6.2-sol)")
    p_act.add_argument("--no-fallback", action="store_true", help="Return 'unsure' instead of falling back to Browser Use")
    p_act.add_argument("--no-learn", action="store_true", help="Do not save the route")
    p_act.add_argument("--picture", default=None, metavar="FILE", help="Save the page that shows the answer to this .png, .jpg or .pdf file")
    p_act.add_argument("--vision", action="store_true", help="Attach bounded cropped images when pages expose <canvas>/visual regions")
    p_act.add_argument("--json", action="store_true", dest="as_json", help="Print full JSON result")

    p_watch = sub.add_parser("watch", help="Look again every so often and say when the answer changes. Never sends a form")
    p_watch.add_argument("task", help="What to look up, with every value it needs")
    p_watch.add_argument("--url", "-u", default="", help="Starting URL")
    p_watch.add_argument("--every", default="30m", metavar="TIME", help="Time between two looks, such as 10m, 2h, 1d or 1w (default: 30m, at least 1m)")
    p_watch.add_argument("--until-change", action="store_true", help="Stop at the first change")
    p_watch.add_argument("--max-usd", type=float, default=0.25, help="Stop once the looks have cost this much (default: 0.25); the look under way is finished first. They cost nothing while the saved steps work")
    p_watch.add_argument("--session", default="", metavar="NAME", help="Look signed in with a session saved by `compass login`")
    p_watch.add_argument("--db", default=None, help="Path to local SQLite DB")
    p_watch.add_argument("--model", default="gpt-6.2-sol", help="OpenAI model, or maker/model for an open one on Nebius (needs NEBIUS_API_KEY; default: gpt-6.2-sol)")
    p_watch.add_argument("--json", action="store_true", dest="as_json", help="Print each answer as one line of JSON")
    add_browser_flags(p_watch)

    p_login = sub.add_parser("login", help="Sign in to a site yourself in a browser window, and keep the session for later runs")
    p_login.add_argument("url", help="Address to sign in at")
    p_login.add_argument("--as", default="default", dest="name", help="Name for the session (default: default)")
    p_login.add_argument("--account", default="", help="Optional expected account identifier/email to bind to this session")

    p_logout = sub.add_parser("logout", help="Delete a saved session from this machine")
    p_logout.add_argument("url", help="Address of the site")
    p_logout.add_argument("--as", default="default", dest="name", help="Name of the session (default: default)")

    sub.add_parser("sessions", help="List saved sessions (site, name, age)")

    args = parser.parse_args(argv)

    if args.cmd in ("login", "logout", "sessions"):
        _sessions(args)
        return

    if args.cmd == "act" and args.each:
        if args.allow_sends or args.downloads or args.picture or args.vision:
            parser.error("--each only reads: not with --allow-sends, --downloads, --picture or --vision")
        try:
            rows = compass.act_each(args.task, args.each, args.url, db_path=args.db, model=args.model, browser=browser_from(parser, args),
                                    session=args.session, learn=not args.no_learn)
        except ValueError as exc:
            parser.error(str(exc))
        if args.as_json:
            print(json.dumps([r.to_dict() for r in rows], indent=2, ensure_ascii=False))
        else:
            for r in rows:
                print(f"{r.metadata['thing']}\t{str(r.answer).replace(chr(10), '; ') if r.ok else f'({r.status}: {r.reason})'}")
        print(f"\n{sum(r.ok for r in rows)} of {len(rows)} | {sum(r.model_calls for r in rows)} call(s) | ${sum(r.usd for r in rows):.5f}", file=sys.stderr)
        sys.exit(0 if all(r.ok for r in rows) else 1)

    if args.cmd == "watch":
        try:
            every = watching.seconds(args.every)
            if every < watching.LEAST_S:
                raise ValueError("--every: at least 1m")
            if not 0 <= args.max_usd < float("inf"):
                raise ValueError("--max-usd: 0 or more")
        except ValueError as exc:
            parser.error(str(exc))
        changes = 0
        with contextlib.suppress(KeyboardInterrupt):
            for r in compass.watch(args.task, args.url, every_s=every, most_usd=args.max_usd, session=args.session, db_path=args.db,
                                   model=args.model, browser=browser_from(parser, args)):
                now, was = time.strftime("%Y-%m-%d %H:%M"), r.metadata.get("was")
                if args.as_json:
                    print(json.dumps({"at": now, "status": r.status, "answer": r.answer, "was": was, "reason": r.reason}, ensure_ascii=False), flush=True)
                elif r.ok:
                    print(f"{now}  {f'{was} -> ' if was is not None else ''}{r.answer}", flush=True)
                else:
                    print(f"{now}  {r.reason}", file=sys.stderr, flush=True)
                if not r.ok:
                    sys.exit(1)
                changes += was is not None
                if changes and args.until_change:
                    break
        return

    if args.cmd in ("run", "act"):
        more = {"commit_approved": args.allow_sends and args.yes, "confirm": _ask if args.allow_sends and not args.yes else None,
                "session": args.session, "enable_vision": args.vision, "download_dir": args.downloads, "picture": args.picture} if args.cmd == "act" else {}
        try:
            res = getattr(compass, args.cmd)(
                args.task,
                args.url,
                db_path=args.db,
                model=args.model,
                fallback=not args.no_fallback,
                learn=not args.no_learn,
                browser=browser_from(parser, args),
                **more,
            )
        except (AuthenticationError, BudgetExceeded) as exc:
            print(f"error: {exc}", file=sys.stderr)
            sys.exit(1)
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
            skills, routes = store.all_skills(), store.all_action_skills()
            if not skills and not routes:
                print(f"No learned skills yet in {store.path}")
                return
            for sk in skills:
                params = ", ".join(sk["example_params"].keys()) or "(none)"
                print(
                    f"- {sk['skill_id']}  [{sk['primary_site']}]  uses={sk['uses']} failures={sk['failures']}  "
                    f"params=({params})\n    {sk['summary']}"
                )
            for r in routes:
                print(f"- {r['skill_id']}  [{r['site']}]  uses={r['uses']} failures={r['failures']}  "
                      f"params=({', '.join(r.get('params') or []) or '(none)'}) steps={len(r['steps'])}\n    {r['summary']}")
        finally:
            store.close()
        return

    if args.cmd == "forget":
        if bool(args.skill_id) == bool(args.site):
            parser.error("forget: give one id (see `compass skills`), or --site")
        store = CompassStore(args.db)
        try:
            gone = store.forget(args.skill_id, args.site)
        finally:
            store.close()
        print(f"forgot {gone}" if gone else "nothing saved under that name")
        if not gone:
            sys.exit(1)


if __name__ == "__main__":
    main()
