"""python -m atlas <command> ...   (see docs/PLAN.md §7)"""
import argparse
import json
import os
import sys


def main(argv=None):
    sys.stdout.reconfigure(encoding="utf-8")
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv and argv[0] == "triage":
        argv[0] = "compass"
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
    a = sub.add_parser("gen")
    a.add_argument("site")
    a.add_argument("task")
    a.add_argument("--model", default="gpt-6-luna")
    a.add_argument("--start-url")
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
    from .compass.cli import add_compass_first_parser, add_parser as add_compass_parser
    add_compass_parser(sub)
    add_compass_first_parser(sub)
    from .compass.mcp_session import add_policy_arguments
    add_policy_arguments(sub.add_parser(
        "compass-mcp",
        help="run the hardened Compass interactive-session MCP server on stdio",
    ))
    args = ap.parse_args(argv)
    from . import llm, lookup, store
    if args.cmd == "map":
        from .mapper import map_signed_in, map_site
        if args.no_model and args.state == "anon":
            from .nollm_map import map_site_nollm
            map_site_nollm(args.site)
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
            for item in t["lists"]:
                print(f"    list  {item['name']:<24} {item['item_selector']:<50} stability {item['stability']} fields {[x['name'] for x in item['fields']]}")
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
        print(json.dumps({k: r[k] for k in ("answer", "llm_calls", "usd", "latency_s", "lookup_ms", "scripts", "errors") if k in r}, indent=1, ensure_ascii=False))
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
    elif args.cmd == "compass":
        from .compass.cli import run as run_compass
        raise SystemExit(run_compass(args))
    elif args.cmd == "compass-first":
        from .compass.cli import run_compass_first
        raise SystemExit(run_compass_first(args))
    elif args.cmd == "compass-mcp":
        from .compass.mcp_server import policy_from_args, run_stdio_server
        try:
            policy = policy_from_args(args)
        except (TypeError, ValueError) as e:
            print(f"atlas compass-mcp: error: {e}", file=sys.stderr)
            raise SystemExit(2) from e
        raise SystemExit(run_stdio_server(policy))
