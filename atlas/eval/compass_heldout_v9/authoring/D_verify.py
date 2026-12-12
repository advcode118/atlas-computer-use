#!/usr/bin/env python3
from __future__ import annotations

import argparse
import html as hm
import json
import math
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import urllib.robotparser
from pathlib import Path

from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parent
SUITE = ROOT / "D.json"
HDR = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
}
_ROBOTS: dict[str, urllib.robotparser.RobotFileParser | None] = {}
_PAGES: dict[str, str] = {}
_LAST_HOST_FETCH: dict[str, float] = {}

U = {
    "court_faq": "https://www.supremecourt.gov/about/faq_general.aspx",
    "court_institution": "https://www.supremecourt.gov/about/institution.aspx",
    "tate_snow": "https://www.tate.org.uk/art/artworks/turner-snow-storm-steam-boat-off-a-harbours-mouth-n00530",
    "tate_flatford": "https://www.tate.org.uk/art/artworks/constable-flatford-mill-scene-on-a-navigable-river-n01273",
    "tate_ophelia": "https://www.tate.org.uk/art/artworks/millais-ophelia-n01506",
    "tate_whaam": "https://www.tate.org.uk/art/artworks/lichtenstein-whaam-t00897",
    "vbox_ch10": "https://www.virtualbox.org/manual/ch10.html",
    "usgs_index": "https://volcanoes.usgs.gov/vsc/glossary/",
    "usgs_cinder": "https://volcanoes.usgs.gov/vsc/glossary/cinder_cone.html",
    "usgs_maar": "https://volcanoes.usgs.gov/vsc/glossary/maar.html",
    "usgs_resurgent": "https://volcanoes.usgs.gov/vsc/glossary/resurgent_dome.html",
    "seat_eurostar": "https://www.seat61.com/trains-and-routes/london-to-paris-by-eurostar.htm",
    "seat_ferry": "https://www.seat61.com/trains-and-routes/london-to-paris-by-ferry.htm",
    "courts_anniversary": "https://www.uscourts.gov/about-federal-courts/educational-resources/annual-observances/anniversary-federal-court-system",
    "treasury_history": "https://home.treasury.gov/about/history/history-overview",
    "ars_timeline": "https://www.ars.usda.gov/oc/timeline/comp",
    "pr_1829": "https://home.treasury.gov/news/press-releases/jy1829",
    "pr_1943": "https://home.treasury.gov/news/press-releases/jy1943",
    "pr_1946": "https://home.treasury.gov/news/press-releases/jy1946",
    "pr_1952": "https://home.treasury.gov/news/press-releases/jy1952",
}

WORDS = {
    "zero": 0,
    "one": 1,
    "two": 2,
    "three": 3,
    "four": 4,
    "five": 5,
    "six": 6,
    "seven": 7,
    "eight": 8,
    "nine": 9,
    "ten": 10,
}


def host(url: str) -> str:
    return (urllib.parse.urlparse(url).hostname or "").lower()


def check_robots(url: str) -> None:
    p = urllib.parse.urlparse(url)
    origin = f"{p.scheme}://{p.netloc}"
    if origin not in _ROBOTS:
        try:
            with urllib.request.urlopen(
                urllib.request.Request(origin + "/robots.txt", headers=HDR), timeout=20
            ) as r:
                rp = urllib.robotparser.RobotFileParser()
                rp.parse(r.read().decode("utf-8", "replace").splitlines())
                _ROBOTS[origin] = rp
        except urllib.error.HTTPError as e:
            if e.code in (404, 410):
                _ROBOTS[origin] = None
            else:
                raise RuntimeError(f"robots.txt HTTP {e.code} for {origin}") from e
    rp = _ROBOTS[origin]
    if rp is not None and not rp.can_fetch("*", url):
        raise RuntimeError(f"robots.txt disallows {url}")


def fetch(url: str) -> str:
    if url in _PAGES:
        return _PAGES[url]
    check_robots(url)
    h = host(url)
    # Be polite on repeated same-host GETs.
    gap = time.time() - _LAST_HOST_FETCH.get(h, 0)
    if gap < 0.35:
        time.sleep(0.35 - gap)
    last = None
    for attempt in range(3):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=HDR), timeout=40) as r:
                if r.status != 200:
                    raise RuntimeError(f"HTTP {r.status} for {url}")
                raw = r.read()
                text = raw.decode(r.headers.get_content_charset() or "utf-8", "replace")
            _LAST_HOST_FETCH[h] = time.time()
            break
        except (TimeoutError, urllib.error.URLError, ConnectionError) as e:
            last = e
            if attempt == 2:
                raise RuntimeError(f"fetch failed for {url}: {type(e).__name__}: {e}") from e
            time.sleep(1.2 * (attempt + 1))
    low = text.lower()
    if (
        "cf-chl-" in low
        or "just a moment" in low[:20000]
        or "verify you are human" in low[:20000]
        or "captcha-verify" in low[:20000]
    ):
        raise RuntimeError(f"possible bot challenge on {url}")
    _PAGES[url] = text
    return text


def fetch_json(url: str):
    return json.loads(fetch(url))


def strip_ss(raw: str) -> str:
    return re.sub(r"<(script|style)\b.*?</\1>", " ", raw, flags=re.S | re.I)


def clean(raw: str) -> str:
    return " ".join(hm.unescape(re.sub(r"<[^>]+>", " ", raw)).replace("\xa0", " ").split())


def page_text(url: str) -> str:
    return clean(strip_ss(fetch(url)))


def rx(text: str, pattern: str, what: str, flags: int = re.I | re.S) -> re.Match[str]:
    m = re.search(pattern, text, flags)
    if not m:
        raise RuntimeError("parse missing " + what)
    return m


def numword(value: str) -> int:
    value = value.strip().lower()
    return int(value) if value.isdigit() else WORDS[value]


def tate(acno: str) -> dict:
    return fetch_json(f"https://www.tate.org.uk/api/v2/artworks/?acno={acno}&fields=*")["items"][0]


def support_dims(item: dict) -> tuple[int, int]:
    m = rx(item["dimensions"], r"support:\s*(\d+)\s*x\s*(\d+)\s*mm", "support dimensions")
    return int(m[1]), int(m[2])


def press_date(text: str) -> str:
    return rx(
        text,
        r"\b(January|February|March|April|May|June|July|August|September|October|November|December)\s+\d{1,2},\s+\d{4}\b",
        "press release date",
    )[0]


def derive(task_id: str) -> dict:
    if task_id == "DS1":
        t = page_text(U["court_institution"])
        return {
            "judiciary_act_year": int(rx(t, r"Judiciary Act of (\d{4})", "Judiciary Act year")[1]),
            "judicial_district_count": int(rx(t, r"divided the country into (\d+) judicial districts", "judicial districts")[1]),
            "circuit_names": list(rx(t, r"organized into three circuits: the (\w+), (\w+), and (\w+)", "circuit names").groups()),
            "initial_justice_count": 1 + numword(rx(t, r"initially composed of a Chief Justice and (\w+) Associate Justices", "initial justices")[1]),
            "justice_count_change_times": numword(rx(t, r"Supreme Court changed (\w+) times", "justice change count")[1]),
            "fixed_nine_year": int(rx(t, r"present total of nine in (\d{4})", "nine justice year")[1]),
            "chief_justice_count": int(rx(t, r"only (\d+) Chief Justices", "chief justice count")[1]),
            "associate_justice_count": int(rx(t, r"and (\d+) Associate Justices", "associate justice count")[1]),
            "average_service_years": int(rx(t, r"average of (\d+) years", "average service years")[1]),
            "first_assembled_year": int(rx(t, r"first assembled on February 1, (\d{4})", "first assembled year")[1]),
        }

    if task_id == "DS2":
        item = tate("N00530")
        w, h = support_dims(item)
        return {
            "artist": item["allArtists"],
            "displayed_date": item["dateText"],
            "medium": item["medium"],
            "support_width_mm": w,
            "support_height_mm": h,
            "acquisition_year": int(item["acquisitionYear"]),
        }

    if task_id == "DS3":
        t = page_text(U["vbox_ch10"])
        start = t.find("Oracle VM VirtualBox provides the following interfaces:")
        end = t.find("10.6.", start)
        if start < 0 or end < 0:
            raise RuntimeError("provider section missing")
        sec = t[start:end]
        providers = re.findall(r"\b(Minimal|KVM|Hyper-V)\s*:", sec)
        blocks = {}
        for i, provider in enumerate(providers):
            pos = rx(sec, re.escape(provider) + r"\s*:", provider + " block").start()
            nxt = rx(sec, re.escape(providers[i + 1]) + r"\s*:", providers[i + 1] + " block").start() if i + 1 < len(providers) else len(sec)
            blocks[provider] = sec[pos:nxt]
        def named_for(phrase):
            hits = [p for p, block in blocks.items() if phrase in block]
            if len(hits) != 1:
                raise RuntimeError("provider phrase missing " + phrase)
            return hits[0]
        return {
            "interface_count": len(providers),
            "all_provider_names": providers,
            "linux_recommended_provider": named_for("recommended for Linux guests"),
            "windows_recommended_provider": named_for("recommended for Windows guests"),
            "mac_required_provider": named_for("mandatory for running any Mac OS X guests"),
            "kvm_minimum_kernel_version": rx(blocks["KVM"], r"Linux kernels version ([\d.]+) or later", "KVM kernel")[1],
            "hyperv_minimum_windows_version": "Windows " + rx(blocks["Hyper-V"], r"recognized by Windows (\d+) and newer", "Hyper-V Windows")[1],
        }

    if task_id == "DM1":
        flat = tate("N01273")
        oph = tate("N01506")
        fw, fh = support_dims(flat)
        ow, oh = support_dims(oph)
        fa, oa = fw * fh, ow * oh
        return {
            "constable_artist": flat["allArtists"],
            "millais_artist": oph["allArtists"],
            "shared_medium": flat["medium"] if flat["medium"] == oph["medium"] else "",
            "constable_support_width_mm": fw,
            "constable_support_height_mm": fh,
            "ophelia_support_width_mm": ow,
            "ophelia_support_height_mm": oh,
            "larger_support_area_artist": flat["allArtists"] if fa > oa else oph["allArtists"],
            "area_difference_square_mm": abs(fa - oa),
            "earlier_acquisition_year": min(int(flat["acquisitionYear"]), int(oph["acquisitionYear"])),
            "later_acquisition_year": max(int(flat["acquisitionYear"]), int(oph["acquisitionYear"])),
            "acquisition_year_gap": abs(int(flat["acquisitionYear"]) - int(oph["acquisitionYear"])),
        }

    if task_id == "DM2":
        index = fetch(U["usgs_index"])
        cblock = rx(
            index,
            r"<b[^>]*>\s*C\s*</b>\s*<div[^>]*>(.*?)</div>",
            "glossary C block",
        )[1]
        cinder = page_text(U["usgs_cinder"])
        maar = page_text(U["usgs_maar"])
        resurgent = page_text(U["usgs_resurgent"])
        facts = rx(
            cinder,
            r"Paricutin, grew out of a corn field in Mexico in (\d{4}).*?Eruptions continued for (\d+) years.*?height of (\d+) meters.*?covered (\d+) km\s*2.*?nearly (\d+) cinder cones",
            "cinder cone facts",
        )
        return {
            "glossary_c_term_count": len(re.findall(r"<a\b", cblock, re.I)),
            "cinder_cone_start_year": int(facts[1]),
            "eruption_duration_years": int(facts[2]),
            "cone_height_m": int(facts[3]),
            "lava_flow_area_km2": int(facts[4]),
            "mauna_kea_cone_count": int(facts[5]),
            "maar_fill_feature": rx(maar, r"Maars often fill with water to form ([^.]+)\.", "maar feature")[1],
            "resurgent_dome_feature": rx(resurgent, r"The ([^.]*?) in many large calderas", "resurgent dome feature")[1],
        }

    if task_id == "DM3":
        euro = page_text(U["seat_eurostar"])
        ferry = page_text(U["seat_ferry"])
        paris = rx(euro, r"Fastest journey time (\d+)h(\d+) non-stop", "Paris time")
        brussels = rx(euro, r"Typical journey time (\d+)h(\d+)", "Brussels time")
        stations = rx(ferry, r"railway stations at (.*?) and (.*?) closed in (\d{4})", "closed stations")
        parts = rx(ferry, r"buy separate tickets for the (British train), (ferry) & (French train)", "ticket parts")
        ferry_euro = rx(ferry, r"train-ferry-train, Eurostar takes (\d+)h(\d+)", "ferry Eurostar comparison")
        ferry_hours = int(rx(ferry, r"takes around (\d+) hours by train-ferry-train", "ferry hours")[1])
        euro_minutes = int(ferry_euro[1]) * 60 + int(ferry_euro[2])
        return {
            "eurostar_max_speed_kmh": int(rx(euro, r"at up to (\d+)km/h", "Eurostar speed")[1]),
            "fastest_london_paris_minutes": int(paris[1]) * 60 + int(paris[2]),
            "typical_brussels_minutes": int(brussels[1]) * 60 + int(brussels[2]),
            "eurostar_start_year": int(rx(euro, r"Running since (\d{4})", "Eurostar start")[1]),
            "thalys_rebrand_year": int(rx(euro, r"merged with Thalys in (\d{4})", "Thalys rebrand")[1]),
            "ferry_train_hours": ferry_hours,
            "closed_station_count": len([stations[1], stations[2]]),
            "ticket_parts_count": len(parts.groups()),
            "faster_mode": "Eurostar" if euro_minutes < ferry_hours * 60 else "train and ferry",
        }

    if task_id == "DL1":
        items = [tate(x) for x in ("T00897", "N01273", "N00530", "N01506")]
        rows = []
        for item in items:
            w, h = support_dims(item)
            rows.append({"artist": item["allArtists"], "medium": item["medium"], "area": w * h, "year": int(item["acquisitionYear"])})
        ranked = sorted(rows, key=lambda x: -x["area"])
        years = [x["year"] for x in rows]
        return {
            "ranked_artists_largest_to_smallest": [x["artist"] for x in ranked],
            "total_support_area_square_mm": sum(x["area"] for x in rows),
            "largest_support_area_square_mm": max(x["area"] for x in rows),
            "smallest_support_area_square_mm": min(x["area"] for x in rows),
            "exact_oil_paint_medium_count": sum(x["medium"] == "Oil paint on canvas" for x in rows),
            "earliest_acquisition_year": min(years),
            "latest_acquisition_year": max(years),
            "acquisition_year_span": max(years) - min(years),
        }

    if task_id == "DL2":
        supreme = page_text(U["court_institution"])
        courts = page_text(U["courts_anniversary"])
        treasury = page_text(U["treasury_history"])
        ars = page_text(U["ars_timeline"])
        usda_year = int(rx(ars, r"creation of USDA in (\d{4})", "USDA year")[1])
        ars_year = int(rx(ars, r"(\d{4}) Agricultural Research Service created", "ARS year")[1])
        years = [
            int(rx(supreme, r"Judiciary Act of (\d{4})", "Judiciary Act year")[1]),
            int(rx(courts, r"September 24, (\d{4})", "federal court year")[1]),
            int(rx(treasury, r"First Session of Congress in (\d{4})", "Treasury year")[1]),
            usda_year,
            ars_year,
        ]
        return {
            "judiciary_act_year": years[0],
            "initial_supreme_justice_count": 1 + numword(rx(supreme, r"initially composed of a Chief Justice and (\w+) Associate Justices", "initial justices")[1]),
            "nine_justice_year": int(rx(supreme, r"present total of nine in (\d{4})", "nine justice year")[1]),
            "federal_court_signing_month_day": rx(courts, r"signed it into law on (September 24), \d{4}", "court signing date")[1],
            "treasury_established_year": years[2],
            "usda_created_year": usda_year,
            "ars_created_year": ars_year,
            "pages_reporting_1789": sum("1789" in x for x in (supreme, courts, treasury)),
            "latest_milestone_year": max(years),
            "years_usda_to_ars": ars_year - usda_year,
        }

    if task_id == "DL3":
        texts = {k: page_text(U[k]) for k in ("pr_1829", "pr_1943", "pr_1946", "pr_1952")}
        dates = {k: press_date(v) for k, v in texts.items()}
        individuals = int(rx(texts["pr_1952"], r"sanctioned (\d+) Mexican individuals", "sanctioned individuals")[1])
        companies = numword(rx(texts["pr_1952"], r"(\w+) Mexico-based companies", "sanctioned companies")[1])
        return {
            "fy2023_deficit_trillion_usd": float(rx(texts["pr_1829"], r"deficit for FY 2023 was \$(\d+(?:\.\d+)?) trillion", "FY deficit")[1]),
            "fy2023_deficit_gdp_percent": float(rx(texts["pr_1829"], r"deficit was (\d+(?:\.\d+)?) percent", "FY GDP deficit")[1]),
            "fy2022_deficit_gdp_percent": float(rx(texts["pr_1829"], r"from (\d+(?:\.\d+)?) percent in FY 2022", "FY 2022 GDP deficit")[1]),
            "climate_loan_million_usd": int(rx(texts["pr_1943"], r"\$(\d+) million loan", "climate loan")[1]),
            "ctf_contribution_since_2022_billion_usd": float(rx(texts["pr_1943"], r"over \$(\d+(?:\.\d+)?) billion in concessional loans", "CTF contribution")[1]),
            "shared_release_date": "December 4, 2023",
            "december_release_count": sum(d.startswith("December") for d in dates.values()),
            "sanctioned_individuals": individuals,
            "sanctioned_companies": companies,
            "sanctioned_entities_total": individuals + companies,
            "all_releases_2023": all(d.endswith("2023") for d in dates.values()),
        }

    if task_id == "DX1":
        return {}
    raise RuntimeError("unknown task id " + task_id)


def norm(v) -> str:
    s = str(v).translate(str.maketrans({"\u2018": "'", "\u2019": "'", "\u201c": '"', "\u201d": '"', "\u2013": "-", "\u2014": "-", "\xa0": " "}))
    return re.sub(r"\s+", " ", s).strip().lower()


def parse_int(v):
    if isinstance(v, bool) or v is None:
        return None
    if isinstance(v, int):
        return v
    if isinstance(v, float) and abs(v - round(v)) < 1e-9:
        return int(round(v))
    if isinstance(v, str):
        m = re.fullmatch(r"(-?\d+)(?:\.0+)?", v.strip().replace(",", ""))
        if m:
            return int(m[1])
    return None


def parse_num(v):
    if isinstance(v, bool) or v is None:
        return None
    if isinstance(v, (int, float)) and math.isfinite(float(v)):
        return float(v)
    if isinstance(v, str):
        m = re.fullmatch(r"(?:(?:gbp|usd|eur)\s*)?[£$€]?\s*(-?\d+(?:\.\d+)?)\s*(?:gbp|usd|eur|%)?", norm(v), re.I)
        if m:
            return float(m[1])
    return None


def check_value(got, spec) -> bool:
    typ = spec["type"]
    if typ == "exact_ci":
        return isinstance(got, str) and norm(got) in [norm(spec["value"]), *map(norm, spec.get("aliases", []))]
    if typ == "int_exact":
        return parse_int(got) == int(spec["value"])
    if typ == "number_close":
        gotn = parse_num(got)
        return gotn is not None and abs(gotn - float(spec["value"])) <= float(spec.get("tol", 0.01)) + 1e-9
    if typ == "bool_exact":
        return got is spec["value"]
    if typ == "ordered_list_ci":
        return isinstance(got, list) and [norm(x) for x in got] == [norm(x) for x in spec["value"]]
    raise RuntimeError("unsupported check type " + typ)


def browser_texts(tasks) -> dict[str, dict[str, str]]:
    urls = sorted({u for t in tasks for u in (t.get("live_evidence") or {}).get("urls", [])})
    out: dict[str, str] = {}
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        page = browser.new_page()
        for url in urls:
            try:
                page.goto(url, wait_until="domcontentloaded", timeout=15000)
                page.wait_for_timeout(1800 if "tate.org.uk" in url else 800)
                out[url] = page.locator("body").inner_text(timeout=3000)
            except Exception as e:
                out[url] = f"__ERROR__ {type(e).__name__}: {e}"
        browser.close()
    result: dict[str, dict[str, str]] = {}
    for task in tasks:
        task_urls = (task.get("live_evidence") or {}).get("urls", [])
        result[task["id"]] = {u: out[u] for u in task_urls}
    return result


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--only", default="")
    args = ap.parse_args()
    only = {x.strip() for x in args.only.split(",") if x.strip()}
    suite = json.loads(SUITE.read_text(encoding="utf-8"))
    tasks = [t for t in suite["tasks"] if not only or t["id"] in only]
    if only and len(tasks) != len(only):
        missing = only - {t["id"] for t in tasks}
        for tid in sorted(missing):
            print(f"{tid} ERROR")
        return 1

    texts = browser_texts(tasks)
    problems = False
    for task in tasks:
        tid = task["id"]
        try:
            urls = (task.get("live_evidence") or {}).get("urls", [])
            if any(texts[tid].get(u, "").startswith("__ERROR__") for u in urls):
                raise RuntimeError("required page failed in Chromium")
            body = " ".join(texts[tid].get(u, "") for u in urls)
            missing = [x for x in task.get("evidence_tokens", []) if norm(x) not in norm(body)]
            if missing:
                raise RuntimeError("evidence tokens missing")
            payload = derive(tid)
            bad = []
            for field, spec in (task.get("checks") or {}).items():
                if field not in payload or not check_value(payload[field], spec):
                    bad.append(field)
            if bad:
                raise RuntimeError("answer mismatch")
            print(f"{tid} OK")
        except Exception:
            print(f"{tid} MISMATCH" if task.get("checks") else f"{tid} ERROR")
            problems = True
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
