"""python -m atlas <command> ...   (see docs/PLAN.md §7)"""
import argparse
import json
import os
import sys


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser(prog="atlas")
    sub = ap.add_subparsers(dest="cmd", required=True)

    a = sub.add_parser("map")
    a.add_argument("site")
    a.add_argument("--model", default="gpt-6.1-sol")
    a.add_argument("--recrawl", action="store_true")
    a.add_argument("--no-model", action="store_true", help="label page kinds by code (nollm_map.py): $0 mapping")
    a.add_argument("--state", default="anon", help="login state: anon (default) or a signed-in state saved with `auth save`")

    a = sub.add_parser("auth")
    a.add_argument("action", choices=["save", "list"])
    a.add_argument("site", nargs="?")
    a.add_argument("state", nargs="?")
    a.add_argument("--url", help="login page to open (default: the site's home page)")

    a = sub.add_parser("show")
    a.add_argument("site")
    a.add_argument("--version", type=int)

    a = sub.add_parser("lookup")
    a.add_argument("site")
    a.add_argument("text")
    a.add_argument("--url")

    a = sub.add_parser("gen", help="legacy deterministic DSL planner")
    a.add_argument("site")
    a.add_argument("task")
    a.add_argument("--model", default="gpt-6.1-sol")
    a.add_argument("--start-url")

    a = sub.add_parser("solve", help="model-written script arm (the current Atlas product)")
    a.add_argument("site")
    a.add_argument("task")
    a.add_argument("--model", default="gpt-6.1-sol")
    a.add_argument("--start-url")
    a.add_argument("--state", default="anon", help="login state: anon (default) or a saved signed-in state")
    a.add_argument("--no-reuse", action="store_true", help="do not reuse verified saved scripts/shapes")
    a.add_argument("--no-automap", action="store_true", help="fail when no active map exists instead of mapping first")

    a = sub.add_parser("stale")
    a.add_argument("site")
    a.add_argument("--simulate", default="")
    a.add_argument("--heal", action="store_true")
    a.add_argument("--model", default="gpt-6.1-sol")

    a = sub.add_parser("versions")
    a.add_argument("site")

    a = sub.add_parser("rollback")
    a.add_argument("site")
    a.add_argument("version", type=int)

    a = sub.add_parser("spend")
    args = ap.parse_args()

    from . import llm, lookup, store
    if args.cmd == "map":
        from .mapper import map_signed_in, map_site
        if args.no_model and args.state != "anon":
            ap.error("--no-model cannot be combined with --state other than anon "
                     "(zero-model signed-in mapping is not supported)")
        if args.no_model:
            from .nollm_map import map_site_nollm
            map_site_nollm(args.site, recrawl=args.recrawl)
        elif args.state == "anon":
            map_site(args.site, model=args.model, recrawl=args.recrawl)
        else:
            map_signed_in(args.site, args.state, model=args.model, recrawl=args.recrawl)
    elif args.cmd == "auth":
        from . import auth
        if args.action == "save":
            print(f"saved sign-in to {auth.save_interactive(args.site, args.state, args.url)} (gitignored)")
        else:
            for f in sorted(auth.AUTH_DIR.glob("*/*.json")):
                print(f"{f.parent.name}  state {f.stem}")
    elif args.cmd == "show":
        m = store.get(args.site, args.version)
        print(f"{m['site']} v{m['version']} (parent {m.get('parent')}), mapper {m['mapper']}")
        for t in m["templates"]:
            print(f"- {t['id']} [{t['n_instances']} pages] {t['patterns']}\n    {t.get('purpose', '')}")
            for f in t["fields"]:
                print(f"    field {f['name']:<24} {f['selector']:<50} stability {f['stability']}{' optional' if f.get('optional') else ''}")
            for listing in t["lists"]:
                print(f"    list  {listing['name']:<24} {listing['item_selector']:<50} stability {listing['stability']} "
                      f"fields {[x['name'] for x in listing['fields']]}")
            for k in t["kv"]:
                print(f"    kv    {k['name']:<24} {k['selector']:<50} stability {k['stability']}")
        for c in m["connectors"]:
            if c.get("labelled"):
                print(f"  {c['id']:<4} {c['from']} → {c['to']}  {c['name']} ({c.get('role')}) via {c['link_sel']}")
        for sa in m.get("site_actions", []):
            print(f"  site action {sa['name']} ({sa['kind']}) {sa.get('url_template', sa.get('input_selector'))}")
    elif args.cmd == "lookup":
        hits, ms = lookup.search(args.site, args.text)
        print(f"{ms:.2f} ms: " + ", ".join(f"{h['action']} ({h['score']})" for h in hits))
        if args.url:
            tid, slots, ms2 = lookup.template_for(args.site, args.url)
            print(f"{ms2:.3f} ms: {args.url} → {tid} {slots}")
    elif args.cmd == "gen":
        from .runtime import solve
        r = solve({"task": args.task, "site": args.site, "start_url": args.start_url or store.get(args.site)["base_url"]}, args.model)
        keys = ("answer", "llm_calls", "usd", "latency_s", "lookup_ms", "scripts", "errors")
        print(json.dumps({k: r[k] for k in keys if k in r}, indent=1, ensure_ascii=False))
    elif args.cmd == "solve":
        from . import auth
        from .scriptgen import solve_script
        key = auth.keyed(args.site, args.state)
        m = store.get(key)
        if args.no_automap and not m:
            ap.error(f"no active map for {key} (remove --no-automap or run `python -m atlas map` first)")
        start = args.start_url or (m and m.get("base_url")) or f"https://{args.site}/"
        task = {"id": "cli", "task": args.task, "site": args.site, "auth_state": args.state, "start_url": start}
        r = solve_script(task, args.model, reuse=not args.no_reuse)
        keys = ("answer", "verified", "reuse", "llm_calls", "usd", "latency_s", "scripts", "errors")
        print(json.dumps({k: r[k] for k in keys if k in r}, indent=1, ensure_ascii=False))
    elif args.cmd == "stale":
        from . import stale
        if args.simulate:
            os.environ["ATLAS_SIMULATE"] = args.simulate
        rep = stale.check(args.site)
        if args.heal:
            stale.heal(args.site, rep, model=args.model)
    elif args.cmd == "versions":
        for v in store.versions(args.site):
            print(f"v{v['version']:<3} parent {str(v['parent']):<5} {v['status']:<12} {v['created_at']} sha {v['sha']} notes {v['n_notes']:<3} "
                  f"${v['cost_usd']:.4f} diff +{v['diff']['added']} -{v['diff']['removed']} ~{list(v['diff']['changed'])}")
    elif args.cmd == "rollback":
        store.rollback(args.site, args.version)
        print(f"active → v{args.version}")
    elif args.cmd == "spend":
        print(json.dumps(llm.summary(), indent=1))
