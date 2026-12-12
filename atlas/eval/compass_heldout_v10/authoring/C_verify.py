#!/usr/bin/env python3
"""Live deterministic verifier for part C (GET-only, no model)."""
from __future__ import annotations

import argparse
import html as htmlmod
import importlib.util
import json
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import urllib.robotparser
from datetime import date
from pathlib import Path

KEYS_PATH = Path(__file__).with_name("C.json")
GRADER_PATH = Path("C:/Users/epicd/Projects/computeruseoptimisation/atlas/eval/compass/triager_grader.py")
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
HDR = {"User-Agent": UA}
_ROBOTS = {}
_PAGES = {}
_LAST_SMG = 0.0
_BROWSER_TEXT = {}

URLS = {
    "ns": "https://www.ns.nl/en/about-ns/learning-about-ns/history",
    "smg_loco": "https://collection.sciencemuseumgroup.org.uk/objects/co205767/steam-locomotive-no-1-locomotion-stockton-darlington-railway",
    "smg_rocket": "https://collection.sciencemuseumgroup.org.uk/objects/co26704/rocket-locomotive",
    "rijks_joseph": "https://www.rijksmuseum.nl/en/collection/object/Joseph-Telling-his-Dreams--012801784a722a40791728005bf66acb",
    "rijks_portrait": "https://www.rijksmuseum.nl/en/collection/object/Portrait-of-an-Artist--477e7dd0c3f4c6a250d0ffdb2c5a7d54",
    "voyager": "https://www.planetary.org/space-missions/voyager",
    "cassini": "https://www.planetary.org/space-missions/cassini",
    "jupiter": "https://www.planetary.org/space-missions/every-jupiter-mission",
    "renfe": "https://grupo.renfe.com/es/en/discover-renfe/about-us/our-history",
    "ssb_table": "https://www.ssb.no/en/befolkning/statistikker/folkemengde/aar-per-1-januar/2021-02-23",
    "ssb_article": "https://www.ssb.no/en/befolkning/artikler-og-publikasjoner/covid-induced-immigration-slump-sees-slowest-population-growth-since-2001",
    "scb_pop": "https://www.scb.se/en/finding-statistics/statistics-by-subject-area/population-and-living-conditions/population-composition-and-development/population-statistics/pong/statistical-news/swedens-population-2020--population-changes/",
    "scb_urban": "https://www.scb.se/en/finding-statistics/statistics-by-subject-area/housing-construction-and-building/built-up-areas/localities-and-urban-areas/pong/statistical-news/localities-and-urban-areas-2020/",
}

PKG = {
    "monolog": "monolog/monolog",
    "phpunit": "phpunit/phpunit",
    "guzzle": "guzzlehttp/guzzle",
    "symfony": "symfony/console",
}
PKG_URLS = {k: "https://packagist.org/packages/" + v for k, v in PKG.items()}


def robots_check(url: str) -> None:
    p = urllib.parse.urlparse(url)
    origin = f"{p.scheme}://{p.netloc}"
    if origin not in _ROBOTS:
        try:
            with urllib.request.urlopen(urllib.request.Request(origin + "/robots.txt", headers=HDR), timeout=20) as r:
                rp = urllib.robotparser.RobotFileParser()
                rp.parse(r.read().decode("utf-8", "replace").splitlines())
                _ROBOTS[origin] = rp
        except urllib.error.HTTPError as e:
            if e.code in (404, 410):
                _ROBOTS[origin] = None
            else:
                raise RuntimeError(f"robots HTTP {e.code} for {origin}") from e
    rp = _ROBOTS[origin]
    if rp is not None and not rp.can_fetch("*", url):
        raise RuntimeError(f"robots disallows {url}")


def fetch(url: str) -> str:
    global _LAST_SMG
    if url in _PAGES:
        return _PAGES[url]
    robots_check(url)
    host = urllib.parse.urlparse(url).hostname or ""
    if host == "collection.sciencemuseumgroup.org.uk":
        wait = 1.0 - (time.time() - _LAST_SMG)
        if wait > 0:
            time.sleep(wait)
    last = None
    for attempt in range(3):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=HDR), timeout=40) as r:
                if r.status != 200:
                    raise RuntimeError(f"HTTP {r.status} for {url}")
                before = (urllib.parse.urlparse(url).hostname or "").lower()
                after = (urllib.parse.urlparse(r.geturl()).hostname or "").lower()
                if before != after:
                    raise RuntimeError(f"host redirect for {url}: {after}")
                raw = r.read().decode(r.headers.get_content_charset() or "utf-8", "replace")
            break
        except (TimeoutError, urllib.error.URLError, ConnectionError) as e:
            last = e
            if attempt == 2:
                raise RuntimeError(f"fetch failed {url}: {type(e).__name__}: {e}") from e
            time.sleep(4.0 + attempt * 4.0)
    if host == "collection.sciencemuseumgroup.org.uk":
        _LAST_SMG = time.time()
    low = raw[:30000].lower()
    if "cf-chl-" in low or "just a moment" in low or "verify you are human" in low:
        raise RuntimeError(f"possible bot challenge at {url}")
    _PAGES[url] = raw
    return raw


def strip_tags(fragment: str) -> str:
    no_ss = re.sub(r"<(script|style)\b.*?</\1>", " ", fragment, flags=re.S | re.I)
    return " ".join(htmlmod.unescape(re.sub(r"<[^>]+>", " ", no_ss)).replace("\xa0", " ").split())


def text_of(raw: str) -> str:
    return strip_tags(raw)


def rx(text: str, pattern: str, what: str, flags: int = 0) -> re.Match:
    m = re.search(pattern, text, flags)
    if not m:
        raise RuntimeError("missing " + what)
    return m


def integer_text(s: str) -> int:
    return int(str(s).replace(",", "").replace(" ", "").strip())


def clean_cell(x: str) -> str:
    return " ".join(htmlmod.unescape(re.sub(r"<[^>]+>", "", x)).split())


def smg_object(url: str) -> dict:
    raw = fetch(url)

    def dl(cls: str) -> str:
        m = rx(raw, r'<dl class="' + re.escape(cls) + r'"[^>]*>.*?<dd[^>]*>(.*?)</dd>', cls, re.S)
        return strip_tags(m.group(1))

    made = dl("fact-Made")
    designer = dl("fact-designer")
    objno = dl("details-Object-Number")
    measurements = dl("details-Measurements")
    typ = dl("details-type")
    matm = rx(raw, r'<dl class="details-Materials"[^>]*>.*?<dd[^>]*>(.*?)</dd>', "materials", re.S)
    materials_count = len(re.findall(r"<a\b", matm.group(1), re.I))
    yearm = rx(made, r"^(\d{4})\s+in\s+(.+)$", "made year/place")
    mm = rx(measurements, r"overall:\s*([\d.]+)\s*mm", "first overall mm")
    kg = rx(measurements, r"(\d+)\s*kg", "mass kg")
    return {
        "made_year": int(yearm.group(1)),
        "made_place": yearm.group(2),
        "designer": designer,
        "object_number": objno,
        "materials_count": materials_count,
        "first_mm": int(float(mm.group(1))),
        "mass_kg": int(kg.group(1)),
        "type": typ,
    }


def ns_history() -> dict:
    t = text_of(fetch(URLS["ns"]))
    a = rx(t, r"In (\d{4}), the first railway company was established: the (.+?) \(HIJSM\)\. They built the line between Amsterdam and Haarlem, which opened in (\d{4})", "first railway")
    loco = rx(t, r"splendid names: (.+?) and (.+?)\.", "locomotive names")
    network = rx(t, r"By around (\d{4}), most of the network", "network year")
    coop = rx(t, r"began cooperating in (\d{4}) under the name Nederlandse Spoorwegen", "cooperation year")
    merger = rx(t, r"In (\d{4}), the two companies officially merged into NS", "merger year")
    steam = rx(t, r"in (\d{4}) the last steam locomotive made its final journey", "last steam year")
    corp = rx(t, r"After corporatisation in (\d{4}), NS took on", "corporatisation year")
    return {
        "first_company_year": int(a.group(1)),
        "first_company_name": a.group(2),
        "first_line_opening_year": int(a.group(3)),
        "first_locomotives": [loco.group(1), loco.group(2)],
        "network_mostly_in_place_year": int(network.group(1)),
        "ns_cooperation_year": int(coop.group(1)),
        "official_merger_year": int(merger.group(1)),
        "last_steam_locomotive_year": int(steam.group(1)),
        "corporatisation_year": int(corp.group(1)),
    }


def rijks_object(url: str) -> dict:
    raw = fetch(url)
    t = text_of(raw)
    h1 = rx(raw, r'<h1[^>]*class="[^"]*object-title[^"]*"[^>]*>(.*?)</h1>', "object title", re.S)
    obj = rx(t, r"Object number\s+([A-Z]+-[A-Z]-\d+)", "object number")
    cd = rx(t, r"Creation\s+painter:\s*(.+?)\s+Dating\s+([^\s]+)\s+Search further", "creation dating")
    phys = rx(t, r"Physical description\s+(.+?)\s+Dimensions", "physical description")
    return {
        "title": strip_tags(h1.group(1)),
        "object_number": obj.group(1),
        "maker": cd.group(1),
        "dating": cd.group(2),
        "physical": phys.group(1),
    }


def derive_cm1() -> dict:
    j = rijks_object(URLS["rijks_joseph"])
    p = rijks_object(URLS["rijks_portrait"])
    jy, py = int(j["dating"]), int(p["dating"])
    return {
        "joseph_object_number": j["object_number"],
        "portrait_object_number": p["object_number"],
        "joseph_dating_year": jy,
        "portrait_dating_year": py,
        "creation_year_difference": py - jy,
        "earlier_work_title": j["title"] if jy < py else p["title"],
        "portrait_maker": p["maker"],
        "joseph_physical_description": j["physical"],
        "portrait_physical_description": p["physical"],
        "oil_on_canvas_object_number": p["object_number"] if p["physical"].lower() == "oil on canvas" else None,
    }


def derive_cm2() -> dict:
    voy = text_of(fetch(URLS["voyager"]))
    cas = text_of(fetch(URLS["cassini"]))
    jup = text_of(fetch(URLS["jupiter"]))
    count_word = rx(voy, r"Voyager program consists of (\w+) spacecraft", "Voyager count").group(1)
    counts = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10}
    vnep = rx(voy, r"Voyager 2.{0,3}path took it past Jupiter in \d{4}, Saturn in \d{4}, Uranus in \d{4}, and Neptune in (\d{4})", "Voyager Neptune year")
    vsat = rx(voy, r"It visited Jupiter in \d{4} and Saturn in (\d{4})", "Voyager 1 Saturn year")
    vinst = rx(voy, r"Each carries (\d+) scientific instruments", "Voyager instruments")
    cl = rx(voy, r"radio dish ([\d.]+) meters", "Voyager dish")
    c = rx(cas, r"mission launched in (\d{4}), flying past Venus and Jupiter on its way to Saturn\. It arrived in orbit in (\d{4}), and thanks to three mission extensions it spent (\d+) years", "Cassini years")
    moons = rx(cas, r"discovered (\w+) named moons", "Cassini moons")
    g = rx(jup, r"Galileo\s+Launch: October 18, (\d{4})\s+Jupiter probe descent: December 7, \d{4}\s+Jupiter orbit insertion: December 8, (\d{4})", "Galileo dates")
    ctrans = int(c.group(2)) - int(c.group(1))
    gtrans = int(g.group(2)) - int(g.group(1))
    return {
        "voyager_spacecraft_count": counts[count_word],
        "voyager2_neptune_year": int(vnep.group(1)),
        "voyager1_saturn_year": int(vsat.group(1)),
        "voyager_radio_dish_meters": float(cl.group(1)),
        "voyager_instruments_each": int(vinst.group(1)),
        "cassini_launch_year": int(c.group(1)),
        "cassini_orbit_year": int(c.group(2)),
        "cassini_years_in_system": int(c.group(3)),
        "cassini_named_moons": counts[moons.group(1)] if moons.group(1) in counts else int(moons.group(1)),
        "cassini_transit_years": ctrans,
        "galileo_launch_year": int(g.group(1)),
        "galileo_orbit_insertion_year": int(g.group(2)),
        "galileo_transit_years": gtrans,
        "transit_year_difference": abs(ctrans - gtrans),
    }


def package_release(pkg_url: str, version: str) -> dict:
    raw = fetch(pkg_url)
    pat1 = r'data-version-id="' + re.escape(version) + r'" data-load-more="([^"]+)"'
    m = re.search(pat1, raw)
    if not m:
        pat2 = r'data-load-more="([^"]+)" data-version-id="' + re.escape(version) + r'"'
        m = rx(raw, pat2, f"version endpoint {version}")
    endpoint = urllib.parse.urljoin(pkg_url, m.group(1))
    data = json.loads(fetch(endpoint))
    cont = data["content"]
    dm = rx(cont, r'class="release-date"[^>]*>\s*([0-9]{4}-[0-9]{2}-[0-9]{2})\s+([0-9:]+)\s+UTC', "release date", re.S)
    rm = rx(cont, r'<div class="requires[^>]*>.*?<ul>(.*?)</ul>', "requires", re.S)
    req = [clean_cell(x) for x in re.findall(r"<li>(.*?)</li>", rm.group(1), re.S)]
    lm = rx(raw, r'<p class="license">\s*<i[^>]*title="License"[^>]*></i>\s*([^<\s]+)', "license", re.S)
    php = next((x.split(":", 1)[1].strip() for x in req if x.startswith("php:")), None)
    return {
        "date": dm.group(1),
        "time": dm.group(2),
        "requires": req,
        "require_count": len(req),
        "license": lm.group(1),
        "php": php,
    }


def derive_cm3() -> dict:
    mono = package_release(PKG_URLS["monolog"], "2.8.0")
    phpunit = package_release(PKG_URLS["phpunit"], "9.6.12")
    d1 = date.fromisoformat(mono["date"])
    d2 = date.fromisoformat(phpunit["date"])
    return {
        "monolog_license": mono["license"],
        "phpunit_license": phpunit["license"],
        "monolog_release_date": mono["date"],
        "phpunit_release_date": phpunit["date"],
        "monolog_php_constraint": mono["php"],
        "phpunit_php_constraint": phpunit["php"],
        "monolog_require_count": mono["require_count"],
        "phpunit_require_count": phpunit["require_count"],
        "require_count_difference": abs(phpunit["require_count"] - mono["require_count"]),
        "release_day_difference": abs((d2 - d1).days),
        "later_release_package": "phpunit/phpunit" if d2 > d1 else "monolog/monolog",
    }


def derive_cl1() -> dict:
    ns = ns_history()
    rt = text_of(fetch(URLS["renfe"]))
    loco = smg_object(URLS["smg_loco"])
    rocket = smg_object(URLS["smg_rocket"])
    creation = rx(rt, r"gave rise to the Red Nacional de Ferrocarriles .+? \(RENFE: National Network of Spanish Railways\) in (\d{4})", "RENFE creation")
    ave = rx(rt, r"inauguration of the Madrid-Seville AVE \(high-speed\) in (\d{4})", "AVE year")
    indep = rx(rt, r"independent of infrastructure management since (\d{4})", "independence year")
    return {
        "dutch_first_line_year": ns["first_line_opening_year"],
        "dutch_official_merger_year": ns["official_merger_year"],
        "renfe_creation_year": int(creation.group(1)),
        "renfe_minus_ns_merger_years": int(creation.group(1)) - ns["official_merger_year"],
        "ave_inauguration_year": int(ave.group(1)),
        "renfe_infrastructure_independence_year": int(indep.group(1)),
        "locomotion_make_year": loco["made_year"],
        "rocket_make_year": rocket["made_year"],
        "rocket_minus_locomotion_years": rocket["made_year"] - loco["made_year"],
        "locomotion_designer": loco["designer"],
        "rocket_designer": rocket["designer"],
        "combined_locomotive_mass_kg": loco["mass_kg"] + rocket["mass_kg"],
    }


def derive_cl2() -> dict:
    specs = [
        ("monolog/monolog", PKG_URLS["monolog"], "2.9.0"),
        ("guzzlehttp/guzzle", PKG_URLS["guzzle"], "7.8.0"),
        ("symfony/console", PKG_URLS["symfony"], "v6.3.4"),
        ("phpunit/phpunit", PKG_URLS["phpunit"], "9.6.13"),
    ]
    rows = []
    for name, url, ver in specs:
        r = package_release(url, ver)
        rows.append({"package": name, **r})
    rows_sorted = sorted(rows, key=lambda x: (x["date"], x["time"], x["package"]))
    dates = [date.fromisoformat(x["date"]) for x in rows]
    highest = max(rows, key=lambda x: x["require_count"])
    def allows_php7(constraint: str) -> bool:
        c = constraint.replace(" ", "").lower()
        return c.startswith(">=7.") or c.startswith("^7.") or "7." in c.split("||")[0]
    return {
        "ordered_release_packages": [x["package"] for x in rows_sorted],
        "earliest_release_date": min(dates).isoformat(),
        "latest_release_date": max(dates).isoformat(),
        "earliest_to_latest_days": (max(dates) - min(dates)).days,
        "total_require_count": sum(x["require_count"] for x in rows),
        "highest_require_count": highest["require_count"],
        "highest_require_count_package": highest["package"],
        "august_2023_release_count": sum(x["date"].startswith("2023-08-") for x in rows),
        "php7_allowing_package_count": sum(allows_php7(x["php"] or "") for x in rows),
        "mit_license_count": sum(x["license"] == "MIT" for x in rows),
        "distinct_license_count": len({x["license"] for x in rows}),
    }


def derive_cl3() -> dict:
    nt = text_of(fetch(URLS["ssb_table"]))
    na = text_of(fetch(URLS["ssb_article"]))
    sp = text_of(fetch(URLS["scb_pop"]))
    su = text_of(fetch(URLS["scb_urban"]))
    vals = {}
    for label, key in [
        ("Population at the end of the year", "end"),
        ("Population growth", "growth"),
        ("Net migration", "net"),
        ("Immigration", "immigration"),
    ]:
        vals[key] = integer_text(rx(nt, re.escape(label) + r"\s+([\d ]+)", "Norway " + key).group(1))
    decline = integer_text(rx(na, r"the (\d+) percent decline from 2019 to 2020", "Norway decline").group(1))
    april = integer_text(rx(na, r"April stands out the most here, with ([\d ]+) fewer immigrations", "Norway April shortfall").group(1))
    spop = integer_text(rx(sp, r"population was ([\d ]+) people at the end of 2020", "Sweden population").group(1))
    sgrow = integer_text(rx(sp, r"population increased by ([\d ]+) people", "Sweden growth").group(1))
    urban = integer_text(rx(su, r"(\d+) percent of Sweden.s population lived in an urban area", "Sweden urban percent").group(1))
    large = integer_text(rx(su, r"There are (\w+) such localities", "Sweden large locality count").group(1)) if rx(su, r"There are (\w+) such localities", "Sweden large locality count").group(1).isdigit() else {"ten": 10}[rx(su, r"There are (\w+) such localities", "Sweden large locality count").group(1)]
    outside = integer_text(rx(su, r"there were ([\d ]+) more people living outside localities than in 2015", "outside locality increase").group(1))
    return {
        "norway_population_end_2020": vals["end"],
        "sweden_population_end_2020": spop,
        "sweden_minus_norway_population": spop - vals["end"],
        "norway_population_growth": vals["growth"],
        "sweden_population_growth": sgrow,
        "combined_population_growth": vals["growth"] + sgrow,
        "norway_net_migration": vals["net"],
        "norway_immigration": vals["immigration"],
        "norway_immigration_decline_percent": decline,
        "norway_april_immigration_shortfall": april,
        "sweden_urban_population_percent": urban,
        "sweden_large_locality_count": large,
        "sweden_outside_locality_increase": outside,
    }


def derive_cs1() -> dict:
    return ns_history()


def derive_cs2() -> dict:
    o = smg_object(URLS["smg_loco"])
    return {
        "object_number": o["object_number"],
        "made_year": o["made_year"],
        "made_place": o["made_place"],
        "designer": o["designer"],
        "overall_first_measurement_mm": o["first_mm"],
        "overall_mass_kg": o["mass_kg"],
        "object_type": o["type"],
        "material_count": o["materials_count"],
    }


DERIVERS = {
    "CS1": derive_cs1,
    "CS2": derive_cs2,
    "CM1": derive_cm1,
    "CM2": derive_cm2,
    "CM3": derive_cm3,
    "CL1": derive_cl1,
    "CL2": derive_cl2,
    "CL3": derive_cl3,
}


def norm_string(x):
    return re.sub(r"\s+", " ", str(x).strip().lower())


def value_matches(got, spec) -> bool:
    typ = spec["type"]
    exp = spec.get("value")
    if typ == "int_exact":
        return isinstance(got, int) and not isinstance(got, bool) and got == int(exp)
    if typ == "bool_exact":
        return got is exp
    if typ == "exact_ci":
        return norm_string(got) == norm_string(exp)
    if typ == "ordered_list_ci":
        return isinstance(got, list) and [norm_string(x) for x in got] == [norm_string(x) for x in exp]
    if typ == "number_close":
        return isinstance(got, (int, float)) and abs(float(got) - float(exp)) <= float(spec.get("tol", 0.000001))
    raise RuntimeError("unsupported check type " + typ)


def load_grader():
    spec = importlib.util.spec_from_file_location("triager_grader", GRADER_PATH)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def grader_check(task: dict, correct: dict) -> str | None:
    grader = load_grader()
    urls = task["live_evidence"]["urls"]
    evidence = " ".join(task["evidence_tokens"])
    receipt = {"ok": True, "final_url": urls[0], "visited_urls": urls, "verifier_quote": evidence}
    perfect = {"status": "completed", "result": correct, "receipts": [receipt]}
    g = grader.grade_run(task, perfect)
    if not g["passed"]:
        return "grader perfect rejected: " + "; ".join(g["reasons"][:4])
    wrong = dict(correct)
    field = next(iter(task["checks"]))
    spec = task["checks"][field]
    if spec["type"] == "int_exact":
        wrong[field] = int(spec["value"]) + 1
    elif spec["type"] == "bool_exact":
        wrong[field] = not spec["value"]
    elif spec["type"] == "ordered_list_ci":
        wrong[field] = list(reversed(spec["value"]))
    elif spec["type"] == "number_close":
        wrong[field] = float(spec["value"]) + 10.0
    else:
        wrong[field] = "definitely wrong"
    bad = grader.grade_run(task, {"status": "completed", "result": wrong, "receipts": [receipt]})
    if bad["answer_correct"] or bad["passed"]:
        return "grader accepted wrong value"
    return None


def chromium_evidence(urls: list[str], tokens: list[str]) -> str | None:
    try:
        from playwright.sync_api import sync_playwright
    except Exception as e:
        return "playwright import failed: " + str(e)
    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            context = browser.new_context(user_agent=UA)
            page = context.new_page()
            found = set()
            for url in urls:
                try:
                    response = page.goto(url, wait_until="domcontentloaded", timeout=15000)
                    if response is not None and response.status >= 400:
                        browser.close()
                        return f"browser HTTP {response.status} at {url}"
                    if url in _BROWSER_TEXT:
                        body = _BROWSER_TEXT[url]
                    else:
                        page.wait_for_timeout(700)
                        body = page.locator("body").inner_text(timeout=3000)
                        _BROWSER_TEXT[url] = body
                    for tok in tokens:
                        if tok in body:
                            found.add(tok)
                except Exception as e:
                    browser.close()
                    return f"browser error at {url}: {type(e).__name__}: {e}"
            browser.close()
        missing = [x for x in tokens if x not in found]
        if missing:
            return "browser evidence missing: " + ", ".join(missing)
        return None
    except Exception as e:
        return "browser launch error: " + type(e).__name__ + ": " + str(e)


def verify_task(task: dict) -> tuple[bool, str]:
    tid = task["id"]
    try:
        got = DERIVERS[tid]()
        wrong = []
        for key, spec in task["checks"].items():
            if not value_matches(got.get(key), spec):
                wrong.append(f"{key}: got {got.get(key)!r}, expected {spec.get('value')!r}")
        if wrong:
            return False, "MISMATCH " + "; ".join(wrong)
        err = chromium_evidence(task["live_evidence"]["urls"], task["evidence_tokens"])
        if err:
            return False, "ERROR " + err
        err = grader_check(task, got)
        if err:
            return False, "ERROR " + err
        return True, "OK"
    except Exception as e:
        return False, "ERROR " + type(e).__name__ + ": " + str(e)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--only", default="")
    args = ap.parse_args()
    suite = json.loads(KEYS_PATH.read_text(encoding="utf-8"))
    tasks = suite["tasks"]
    if args.only:
        wanted = {x.strip() for x in args.only.split(",") if x.strip()}
        tasks = [t for t in tasks if t["id"] in wanted]
    bad = 0
    for task in tasks:
        ok, msg = verify_task(task)
        print(f"{task['id']} {msg}", flush=True)
        if not ok:
            bad += 1
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
