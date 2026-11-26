"""Live check of the dev3 shape tasks (eval/tasks/dev3_shape.json) with the dev3 grader. No model calls.

    cd atlas && python -X utf8 eval/validate_shape_tasks.py [ids, base ids, kinds or variants ...] [--write-evidence]

For each task, in one headless Chromium with the plain Chrome UA, pages read with Atlas's PAGE_TEXT_JS (the CU read):
  a. start page, empty answer                                         -> must FAIL
     (info only: start page + expected answer, "a+": PASS means the value is readable without navigating)
  b. real end state: load evidence.url, drive the form / click the tab where the task needs it, read the final URL
     and page text, expected answer                                   -> must PASS
  c. wrong end state                                                  -> must FAIL
     answer tasks: same end page, a wrong value (new_value: the base task's answer; reworded: the sibling's answer,
     else the first page line that does not contain the expected answer)
     nav/search tasks: the sibling task's end page (new_value <-> reworded), expected answer
--write-evidence stores the observed final URL (evidence.final_url; evidence.url stays the page loaded) and the text around the expected answer in the JSON.
Sequential and polite: one page load at a time, >= 1.5 s apart.
"""
from __future__ import annotations

import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from playwright.sync_api import sync_playwright  # noqa: E402

from atlas.baseline_runner import PAGE_TEXT_JS, compose_page_text  # noqa: E402
from atlas.crawl import UA  # noqa: E402
from eval.dev3 import grade, needs_answer  # noqa: E402
from eval.dev3_shape import TASKS_FILE, load_shape_tasks  # noqa: E402

PAUSE = 1.5
# Form inputs per task id (reworded keeps the base task's inputs, new_value uses its own).
INPUTS = {
    "dev3_form_demoqa_textbox__rw": {"name": "Alex Example", "email": "alex@example.com"},
    "dev3_form_demoqa_textbox__nv": {"name": "Sam Tester", "email": "sam@example.com"},
    "dev3_form_aito_contact__rw": {"name": "Alex Example", "email": "alex@example.com", "phone": "01234567890",
                                   "subject": "Booking enquiry"},
    "dev3_form_aito_contact__nv": {"name": "Sam Tester", "email": "sam@example.com", "phone": "09876543210",
                                   "subject": "Room question"},
}


def _js_click(page, sel):
    page.wait_for_selector(sel, state="attached")
    page.eval_on_selector(sel, "e => e.click()")


def drive_textbox(page, v):
    page.fill("#userName", v["name"])
    page.fill("#userEmail", v["email"])
    _js_click(page, "#submit")
    page.wait_for_selector("#output #name")


def drive_practice(page, v):
    page.fill("#firstName", "Alex")
    page.fill("#lastName", "Example")
    _js_click(page, "#gender-radio-3")
    page.fill("#userNumber", "0123456789")
    _js_click(page, "#submit")
    page.wait_for_selector("#example-modal-sizes-title-lg")


def drive_formy(page, v):
    page.fill("#first-name", "Alex")
    page.fill("#last-name", "Example")
    page.fill("#job-title", "Tester")
    page.click("a.btn.btn-lg.btn-primary")
    page.wait_for_url("**/thanks")
    page.wait_for_selector(".alert-success")


def drive_blazedemo(page, v):
    page.select_option("select[name=fromPort]", "Boston")
    page.select_option("select[name=toPort]", "London")
    # BlazeDemo answers "Rate exceeded" (HTTP 429) to quick multi-page flows: wait 5 s per step.
    time.sleep(5)
    page.click("input[value='Find Flights']")
    page.wait_for_url("**/reserve.php")
    time.sleep(5)
    page.click("input[value='Choose This Flight'] >> nth=0")
    page.wait_for_url("**/purchase.php")
    time.sleep(5)
    page.fill("#inputName", "Alex Example")
    page.click("input[value='Purchase Flight']")
    page.wait_for_url("**/confirmation.php")


def drive_aito(page, v):
    page.fill("#name", v["name"])
    page.fill("#email", v["email"])
    page.fill("#phone", v["phone"])
    page.fill("#subject", v["subject"])
    page.fill("#description", "Hello, is a double room free next month? Thanks.")
    page.locator("#contact button, form button").filter(has_text="Submit").first.click()
    page.wait_for_selector(f"text=Thanks for getting in touch {v['name']}", timeout=20000)


def drive_guru99(page, v):
    page.fill("input[name=firstName]", "Alex")
    page.fill("input[name=lastName]", "Example")
    page.fill("input[name=email]", "alexexample")
    page.fill("input[name=password]", "Demo1234")
    page.fill("input[name=confirmPassword]", "Demo1234")
    page.click("input[name=submit]")
    page.wait_for_selector("text=Thank you for registering.")


def drive_origin_tab(page, v):
    page.click("#demo-tab-origin")
    page.wait_for_selector("#demo-tabpane-origin.active, #demo-tabpane-origin.show")


DRIVERS = {"dev3_form_demoqa_textbox": drive_textbox, "dev3_form_demoqa_practice": drive_practice,
           "dev3_form_formy_complete": drive_formy, "dev3_form_blazedemo_purchase": drive_blazedemo,
           "dev3_form_aito_contact": drive_aito, "dev3_form_guru99_register": drive_guru99,
           "dev3_spa_demoqa_origin": drive_origin_tab}


# new15_interactive.json (ATLAS_SHAPE_TASKS=eval/tasks/new15_interactive.json): login, dialogs, AJAX paging, scroll.
def _sauce_login(page):
    page.fill("#user-name", "standard_user")
    page.fill("#password", "secret_sauce")
    page.click("#login-button")
    page.wait_for_url("**/inventory.html")
    page.wait_for_selector(".inventory_item_name")


def drive_sauce_product(page, v):
    _sauce_login(page)
    page.locator(".inventory_item_name").filter(has_text=v["product"]).first.click()
    page.wait_for_url("**/inventory-item.html*")
    page.wait_for_selector(".inventory_details_price")


def drive_sauce_checkout(page, v):
    _sauce_login(page)
    page.click("#add-to-cart-sauce-labs-backpack")
    page.click("#add-to-cart-sauce-labs-onesie")
    page.click(".shopping_cart_link")
    page.wait_for_url("**/cart.html")
    page.click("#checkout")
    page.fill("#first-name", "Alex")
    page.fill("#last-name", "Example")
    page.fill("#postal-code", "10001")
    page.click("#continue")
    page.wait_for_url("**/checkout-step-two.html")
    page.wait_for_selector(".summary_total_label")


def drive_js_prompt(page, v):
    page.once("dialog", lambda d: d.accept(v["text"]))
    page.click("button:has-text('Click for JS Prompt')")
    page.wait_for_selector("#result:has-text('You entered')")


def drive_form_auth(page, v):
    page.fill("#username", "tomsmith")
    page.fill("#password", "SuperSecretPassword!")
    page.click("button[type=submit]")
    page.wait_for_url("**/secure")
    page.wait_for_selector("text=Logged in as tomsmith")


def drive_ajax_page(page, v):
    page.wait_for_selector(".pagination button.page")
    page.click(f".pagination button.page[data-id='{v['page']}']")
    page.wait_for_selector(f".pagination button.page.active[data-id='{v['page']}']")
    page.wait_for_timeout(2500)


def drive_infinite_scroll(page, v):
    for _ in range(20):
        if page.get_by_text(v["item"], exact=True).count():
            break
        page.mouse.wheel(0, 20000)
        page.wait_for_timeout(1500)
    page.get_by_text(v["item"], exact=True).first.wait_for()


def drive_wait_quotes(page, v):
    page.wait_for_selector(".quote .author", timeout=25000)


def drive_wait_text(page, v):
    page.wait_for_selector(f"text={v['text']}", timeout=25000)


DRIVERS.update({"n15_value_saucedemo_fleece": drive_sauce_product, "n15_form_saucedemo_checkout": drive_sauce_checkout,
                "n15_form_internet_prompt": drive_js_prompt, "n15_nav_internet_secure": drive_form_auth,
                "n15_spa_webscraper_ajaxp8": drive_ajax_page, "n15_value_webscraper_ipadair": drive_infinite_scroll,
                "n15_value_quotes_tolkien": drive_wait_quotes, "n15_spa_quotes_saunders": drive_wait_quotes,
                "n15_value_discourse_contact": drive_wait_text, "n15_spa_discourse_codinghorror": drive_wait_text})
INPUTS.update({"n15_value_saucedemo_fleece__rw": {"product": "Sauce Labs Fleece Jacket"},
               "n15_value_saucedemo_onesie__nv": {"product": "Sauce Labs Onesie"},
               "n15_form_internet_prompt__rw": {"text": "Atlas"}, "n15_form_internet_promptorion__nv": {"text": "Orion"},
               "n15_spa_webscraper_ajaxp8__rw": {"page": 8}, "n15_spa_webscraper_ajaxp13__nv": {"page": 13},
               "n15_value_webscraper_ipadair__rw": {"item": "Apple iPad Air"},
               "n15_value_discourse_contact__rw": {"text": "team@discourse.org"},
               "n15_spa_discourse_codinghorror__rw": {"text": "Feb 5, 2013"},
               "n15_spa_discourse_falco__nv": {"text": "Feb 20, 2014"}})
SETTLE_MS = {"devdocs.io": 5000, "package.elm-lang.org": 2500, "letcode.in": 2500}


def read(ctx, url, task=None):
    """Load url (and drive it when task needs it); return (final_url, page_text, title)."""
    page = ctx.new_page()
    page.set_default_timeout(25000)
    try:
        page.goto(url, wait_until="domcontentloaded")
        try:
            page.wait_for_load_state("networkidle", timeout=8000)
        except Exception:
            pass
        page.wait_for_timeout(next((ms for h, ms in SETTLE_MS.items() if h in url), 500))
        if task is not None and task["base_id"] in DRIVERS:
            DRIVERS[task["base_id"]](page, INPUTS.get(task["id"], {}))
            page.wait_for_timeout(800)
        return page.url, compose_page_text(page.evaluate(PAGE_TEXT_JS)), page.title()
    finally:
        page.close()
        time.sleep(PAUSE)


def g(task, url, text, answer):
    return grade(task, {"answer": answer, "final_url": url, "final_text": text, "run_error": None})


def snippet(text, ans, title):
    i = " ".join(text.split()).casefold().find(" ".join(ans.split()).casefold())
    flat = " ".join(text.split())
    if i >= 0:
        return flat[max(0, i - 80): i + len(ans) + 80]
    return f"<title>{title}</title>" if ans.casefold() in title.casefold() else None


def wrong_value(task, sib, text):
    exp = task["cu_task"]["expected_answer"]
    if task["variant"] == "new_value":
        return task["base_answer"]
    if sib is not None and sib["cu_task"]["expected_answer"].casefold() != exp.casefold():
        return sib["cu_task"]["expected_answer"]
    def fold(s):
        return " ".join(s.split()).casefold()

    return next((ln.strip() for ln in text.splitlines() if ln.strip() and fold(exp) not in fold(ln)), "WRONG")


def main(argv):
    write = "--write-evidence" in argv
    want = {a for a in argv if not a.startswith("--")}
    tasks = load_shape_tasks()
    by_id = {t["id"]: t for t in tasks}
    for t in tasks:
        base = by_id.get(t["base_id"] + "__rw") or by_id[t["base_id"]]  # a set with its own originals (heldout5)
        t["base_answer"] = base["cu_task"]["expected_answer"]
    if want:
        tasks = [t for t in tasks if want & {t["id"], t["base_id"], t["kind"], t["variant"]}]
    rows, ends = [], {}
    t0 = time.time()
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        ctx = browser.new_context(user_agent=UA, viewport={"width": 1280, "height": 900})
        for t in tasks:
            exp = t["cu_task"]["expected_answer"]
            sib = by_id.get(t["base_id"] + ("__rw" if t["variant"] == "new_value" else "__nv"))
            r = {"id": t["id"], "kind": t["kind"], "variant": t["variant"]}
            try:
                su, st, _ = read(ctx, t["start_url"])
                r["a"] = g(t, su, st, "")["pass"] is False
                r["a+"] = g(t, su, st, exp)["pass"]
                eu, et, title = read(ctx, t["evidence"]["url"], t)
                ends[t["id"]] = (eu, et)
                gb = g(t, eu, et, exp)
                r["b"] = gb["pass"] is True
                r["b_reason"] = "" if r["b"] else f"{gb['verdict']}: {gb['reason']}"
                r["final_url"], r["snip"] = eu, snippet(et, exp, title)
                if needs_answer(t):
                    wv = wrong_value(t, sib, et)
                    r["c"] = g(t, eu, et, wv)["pass"] is False
                    r["c_how"] = f"answer {wv[:40]!r}"
                else:
                    if sib is not None and sib["id"] in ends:
                        wu, wt = ends[sib["id"]]
                    else:
                        wu, wt, _ = read(ctx, sib["evidence"]["url"] if sib else t["start_url"])
                    r["c"] = g(t, wu, wt, exp)["pass"] is False
                    r["c_how"] = f"url {wu}"
            except Exception as e:  # noqa: BLE001
                r.update(err=f"{type(e).__name__}: {str(e)[:160]}")
            r["ok"] = bool(r.get("a") and r.get("b") and r.get("c"))
            rows.append(r)
            print(f"{'OK ' if r['ok'] else 'BAD'} {t['id']:<46} a={r.get('a')} a+={r.get('a+')} b={r.get('b')} "
                  f"c={r.get('c')} {r.get('b_reason') or ''}{r.get('err') or ''}", flush=True)
        browser.close()
    print(f"\n{'id':<46} {'kind':<7} {'variant':<10} a  b  c  | a+ (start page + right answer passes?)")
    for r in rows:
        def mark(key):
            return " Y" if r.get(key) else " -"

        print(f"{r['id']:<46} {r['kind']:<7} {r['variant']:<10}{mark('a')}{mark('b')}{mark('c')} | {r.get('a+')}")
    for v in ("reworded", "new_value"):
        vs = [r for r in rows if r["variant"] == v]
        print(f"{v}: {sum(r['ok'] for r in vs)}/{len(vs)} valid")
    print(f"total {sum(r['ok'] for r in rows)}/{len(rows)} valid in {time.time() - t0:.0f}s")
    bad = [r["id"] for r in rows if not r["ok"]]
    if bad:
        print("INVALID:", ", ".join(bad))
    if write:
        data = json.loads(TASKS_FILE.read_text(encoding="utf-8"))
        got = {r["id"]: r for r in rows if r["ok"]}
        for row in data:
            if row["id"] in got:
                r = got[row["id"]]
                method = ("Playwright page load with plain Chrome UA" + (", form/tab driven" if row["base_id"] in DRIVERS
                          else "") + "; final URL + CU page text (PAGE_TEXT_JS) graded with eval.dev3.grade")
                if r["snip"] is None:
                    method += "; nav/search task: expected answer not found in page text (URL decides)"
                row["evidence"] = {"url": row["evidence"]["url"], "final_url": r["final_url"], "snippet": r["snip"], "method": method,
                                   "checked": time.strftime("%Y-%m-%d")}
        TASKS_FILE.write_text(json.dumps(data, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
        print(f"evidence written for {len(got)} tasks")
    return 0 if not bad else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
