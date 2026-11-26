"""Login-state demo: one map per login state, on the-internet.herokuapp.com (a public test site whose demo login,
tomsmith / SuperSecretPassword!, is printed on its own login page; nothing private is used).

  1. map the site signed out (anon)                      -> key the-internet.herokuapp.com
  2. sign in once, save the cookies (gitignored)          -> data/auth/<site>/member.json
  3. map it again signed in                               -> key the-internet.herokuapp.com#member (private export)
  4. compare page kinds; answer a signed-in-only task in each state with a model-written script
  5. expire the session -> stale check says auth_expired and heal refuses (no signed-out pages under a signed-in key)

python -I eval/auth_demo.py [mapping model, default claude-sonnet] [script model, default claude-opus]
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from playwright.sync_api import sync_playwright  # noqa: E402

from atlas import auth, stale, store  # noqa: E402
from atlas.crawl import UA  # noqa: E402
from atlas.mapper import map_signed_in, map_site  # noqa: E402
from atlas.scriptgen import solve_script  # noqa: E402
from atlas.sites import SITES, auto_config  # noqa: E402

SITE = "the-internet.herokuapp.com"
HOME = f"https://{SITE}/"
OUT = Path(__file__).resolve().parent / "results" / "auth_demo.json"


def sign_in(path: Path) -> None:
    with sync_playwright() as pw:
        b = pw.chromium.launch(headless=True)
        ctx = b.new_context(user_agent=UA)
        p = ctx.new_page()
        p.goto(HOME + "login")
        p.fill("#username", "tomsmith")
        p.fill("#password", "SuperSecretPassword!")
        p.click("button[type=submit]")
        p.wait_for_url("**/secure")
        path.parent.mkdir(parents=True, exist_ok=True)
        ctx.storage_state(path=str(path))
        b.close()


def kinds(key: str) -> list[str]:
    m = store.get(key)
    return sorted(f"{t['id']} {t['patterns'][0]}" for t in m["templates"])


def main(map_model: str, script_model: str) -> None:
    rep = {}
    cfg = auto_config(HOME, max_pages=10)
    cfg["seeds"] = [HOME, HOME + "secure"]
    cfg["probe_terms"] = []
    SITES[SITE] = cfg
    print("1) map signed out")
    map_site(SITE, model=map_model, recrawl=True)
    state_file = auth.AUTH_DIR / SITE / "member.json"
    print("2) sign in once, save cookies")
    sign_in(state_file)
    print("3) map signed in")
    map_signed_in(SITE, "member", model=map_model, recrawl=True,
                  cfg_over={"base_url": HOME + "secure", "seeds": [HOME + "secure", HOME]})
    rep["anon_kinds"], rep["member_kinds"] = kinds(SITE), kinds(SITE + "#member")
    rep["member_map_private"] = store.get(SITE + "#member").get("auth")
    print("anon:", rep["anon_kinds"])
    print("member:", rep["member_kinds"])

    task = {"id": "secure_msg", "site": SITE, "start_url": HOME + "secure",
            "task": "Open the Secure Area and report the sub-heading text shown under its main heading."}
    print("4) task signed in, then signed out")
    for state in ("member", "anon"):
        r = solve_script({**task, "auth_state": state}, script_model)
        rep[f"task_{state}"] = {k: r.get(k) for k in ("answer", "verified", "llm_calls", "usd", "latency_s", "errors")}
        rep[f"task_{state}"]["final_url"] = (r.get("last_run") or {}).get("final_url")
        print(state, json.dumps(rep[f"task_{state}"], ensure_ascii=False)[:400])

    print("5) expire the session")
    good = state_file.read_text(encoding="utf-8")
    st = json.loads(good)
    for c in st["cookies"]:
        c["value"] = "expired"
    state_file.write_text(json.dumps(st), encoding="utf-8")
    try:
        chk = stale.check(SITE + "#member")
        rep["expired_check"] = chk.get("status") or [t["status"] for t in chk["templates"]]
        rep["expired_heal"] = stale.heal(SITE + "#member", chk, model=map_model)
    finally:
        state_file.write_text(good, encoding="utf-8")
    print("expired:", rep["expired_check"], "heal:", rep["expired_heal"])
    OUT.write_text(json.dumps(rep, indent=1, ensure_ascii=False), encoding="utf-8")
    print(f"wrote {OUT}")


if __name__ == "__main__":
    main(*(sys.argv[1:3] + ["claude-sonnet", "claude-opus"][len(sys.argv[1:3]):]))
