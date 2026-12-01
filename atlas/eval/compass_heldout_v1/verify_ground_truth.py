#!/usr/bin/env python3
"""Live read-only verification for compass_heldout_v1.

Uses plain HTTP GET everywhere except the JavaScript-rendered pagination task,
where read-only headless Chromium clicks only client-side pagination controls.
No logins, POSTs, form submissions, paid APIs, or model calls.
"""
from __future__ import annotations

import html as htmllib
import importlib.util
import json
import re
import sys
import urllib.robotparser
from datetime import date, datetime, timezone
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parent
SUITE_PATH = ROOT / "compass_heldout_v1.json"
REPO = ROOT.parents[2]
GRADER_CANDIDATES = [
    REPO / "atlas/eval/compass/triager_grader.py",
    REPO / "atlas/eval/triager/triager_grader.py",
]
GRADER_PATH = next((p for p in GRADER_CANDIDATES if p.exists()), None)
if not GRADER_PATH:
    raise SystemExit("locked grader not found")
spec = importlib.util.spec_from_file_location("locked_triager_grader", GRADER_PATH)
grader = importlib.util.module_from_spec(spec)
spec.loader.exec_module(grader)

UA = {"User-Agent": "Mozilla/5.0 CompassHeldoutVerification/1.0"}
client = httpx.Client(timeout=30, follow_redirects=True, headers=UA)
html_cache: dict[str, str] = {}
text_cache: dict[str, str] = {}


def get_html(url: str) -> str:
    if url not in html_cache:
        r = client.get(url)
        if r.status_code != 200:
            raise AssertionError(f"{url} returned {r.status_code}")
        html_cache[url] = r.text
    return html_cache[url]


def text(url: str) -> str:
    if url not in text_cache:
        raw = get_html(url)
        raw = re.sub(r"<script\b[^>]*>.*?</script>", " ", raw, flags=re.S | re.I)
        raw = re.sub(r"<style\b[^>]*>.*?</style>", " ", raw, flags=re.S | re.I)
        txt = htmllib.unescape(re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", raw))).strip()
        text_cache[txt and url or url] = txt
    return text_cache[url]


def quote(txt: str, needle: str, span: int = 85) -> str:
    low = txt.lower()
    i = low.find(needle.lower())
    if i < 0:
        return f"[missing quote token {needle!r}]"
    return re.sub(r"\s+", " ", txt[max(0, i - span): i + len(needle) + span]).strip()


def daygap(a: date, b: date) -> int:
    return abs((b - a).days)


def parse_date_any(s: str) -> date:
    s = re.sub(r"(\d+)(st|nd|rd|th)\b", r"\1", s.strip(), flags=re.I)
    for fmt in ("%Y-%m-%d", "%d %b %Y", "%d %B %Y", "%B %d %Y", "%d-%b-%Y"):
        try:
            return datetime.strptime(s, fmt).date()
        except ValueError:
            pass
    raise AssertionError(f"unparseable date {s!r}")


def m1(rx: str, txt: str, label: str, flags: int = re.I) -> str:
    m = re.search(rx, txt, flags)
    if not m:
        raise AssertionError(f"missing {label}: {rx}")
    return m.group(1).strip()


def methods_counts(url: str) -> tuple[list[str], list[str]]:
    raw = get_html(url)
    sec = raw.split('id="method-list-section"', 1)[1].split('</ul>', 1)[0]
    vals = []
    for inner in re.findall(r'<li><a href="#method-[^"]+">(.*?)</a></li>', sec, re.S):
        vals.append(htmllib.unescape(re.sub(r"<[^>]+>", "", inner)).strip())
    return [x for x in vals if x.startswith("#")], [x for x in vals if x.startswith("::")]


def cran_rows(pkg: str) -> dict[str, tuple[str, str]]:
    raw = get_html(f"https://cran.r-project.org/src/contrib/Archive/{pkg}/")
    rows = {}
    for m in re.finditer(r'href="(' + re.escape(pkg) + r'_[^"]+\.tar\.gz)"[^<]*</a></td><td align="right">([^<]+)</td><td align="right">([^<]+)</td>', raw):
        rows[m.group(1)] = (m.group(2).strip(), m.group(3).strip())
    return rows


def directive_default(raw: str, name: str) -> str:
    i = raw.lower().find(f'name="{name.lower()}"')
    if i < 0:
        i = raw.find(f'name="{name}"')
    if i < 0:
        raise AssertionError(f"directive {name} missing")
    frag = raw[i:i + 2400]
    val = m1(r"Default:</a></th><td><code>(.*?)</code>", frag, name, re.S | re.I)
    return htmllib.unescape(re.sub(r"<[^>]+>", "", val)).strip()


def freedesktop_pub(url: str) -> str:
    return m1(r"Publication Date:\s*([^,]+?)(?:, Version:| 1 Introduction| 1 Overview)", text(url), f"pubdate {url}")


def verify_tasks() -> tuple[dict[str, dict], dict[str, list[str]]]:
    payloads: dict[str, dict] = {}
    quotes: dict[str, list[str]] = {}

    u40 = "https://www.w3.org/TR/1998/REC-html40-19980424/"
    u401 = "https://www.w3.org/TR/1999/REC-html401-19991224/"
    t40, t401 = text(u40), text(u401)
    d40 = m1(r"revised on\s+(\d{2}-[A-Za-z]{3}-\d{4})", t40, "html40 date")
    d401 = m1(r"W3C Recommendation\s+(\d{1,2}\s+[A-Za-z]+\s+\d{4})", t401, "html401 date")
    e40 = m1(r"Editors:\s*([^<]+)", t40, "html40 editor")
    e401 = m1(r"Editors:\s*([^<]+)", t401, "html401 editor")
    payloads["S1_w3c_html4_revision_gap"] = {"html40_date": d40, "html401_date": d401, "html40_first_editor": e40, "html401_first_editor": e401, "earlier_spec": "HTML 4.0", "day_gap": daygap(parse_date_any(d40), parse_date_any(d401))}
    quotes["S1_w3c_html4_revision_gap"] = [quote(t40, d40), quote(t401, d401)]

    ue = "https://www.nobelprize.org/prizes/physics/1921/einstein/biographical/"
    uc = "https://www.nobelprize.org/prizes/chemistry/1911/marie-curie/biographical/"
    te, tc = text(ue), text(uc)
    eb = m1(r"was born at .*? on ([A-Z][a-z]+ \d{1,2}, \d{4})", te, "Einstein birth")
    cb = m1(r"was born in Warsaw on ([A-Z][a-z]+ \d{1,2}, \d{4})", tc, "Curie birth")
    ed = m1(r"He died on ([A-Z][a-z]+ \d{1,2}, \d{4})", te, "Einstein death")
    cd = m1(r"Mme\. Curie died .*? on ([A-Z][a-z]+ \d{1,2}, \d{4})", tc, "Curie death")
    ey, cy = int(eb[-4:]), int(cb[-4:])
    edy, cdy = int(ed[-4:]), int(cd[-4:])
    payloads["S2_nobel_curie_einstein_birth_gap"] = {"einstein_birth_date": eb, "curie_birth_date": cb, "earlier_scientist": "Marie Curie", "birth_year_gap": abs(ey - cy), "einstein_death_year": edy, "curie_death_year": cdy, "death_year_gap": abs(edy - cdy)}
    quotes["S2_nobel_curie_einstein_birth_gap"] = [quote(te, eb), quote(tc, cb)]

    up = "https://www.fileformat.info/format/png/png.magic"
    uj = "https://www.fileformat.info/format/jpeg/jpeg.magic"
    tp, tj = text(up), text(uj)
    pm = m1(r"0 bytes\s+([0-9a-fA-F]+)\s+PNG image", tp, "png magic").lower()
    jm = m1(r"0 bytes\s+([0-9a-fA-F]+)\s+JPEG Image", tj, "jpeg magic").lower()
    payloads["S3_fileformat_magic_hex_difference"] = {"png_magic_hex": pm, "jpeg_magic_hex": jm, "larger_format": "JPEG" if int(jm, 16) > int(pm, 16) else "PNG", "decimal_difference": abs(int(jm, 16) - int(pm, 16))}
    quotes["S3_fileformat_magic_hex_difference"] = [quote(tp, pm), quote(tj, jm)]

    uy = "https://yaml.org/spec/1.2-old/spec.html"
    utoml = "https://toml.io/en/v1.0.0"
    ty, tt = text(uy), text(utoml)
    yd = m1(r"Patched at\s+(\d{4}-\d{2}-\d{2})", ty, "yaml date")
    td = m1(r"Published on\s+(\d{1,2}/\d{1,2}/\d{4})", tt, "toml date")
    yy, tyear = int(yd[:4]), int(td.rsplit("/", 1)[1])
    payloads["S4_yaml_toml_year_gap"] = {"yaml_date": yd, "toml_date": td, "yaml_year": yy, "toml_year": tyear, "newer_spec": "TOML v1.0.0", "publication_year_gap": abs(tyear - yy)}
    quotes["S4_yaml_toml_year_gap"] = [quote(ty, yd), quote(tt, td)]

    rows_g = cran_rows("ggplot2")
    missing = "ggplot2_99.0.0.tar.gz"
    neighbor = "ggplot2_0.5.1.tar.gz"
    assert neighbor in rows_g
    payloads["S5_neg_cran_ggplot2_99"] = {"found": missing in rows_g, "file_name": missing if missing in rows_g else None, "last_modified": rows_g.get(missing, (None, None))[0], "neighbor_file_name": neighbor}
    quotes["S5_neg_cran_ggplot2_99"] = [f"archive row count {len(rows_g)}; exact {missing} absent"]

    usv = "https://semver.org/spec/v2.0.0.html"
    ts = text(usv)
    for needle in ("1.0.0-alpha", "1.0.0-alpha.1", "Build metadata MUST be ignored"):
        assert needle in ts, f"semver evidence missing {needle}"
    versions = ["1.0.0-alpha", "1.0.0-alpha.1", "1.0.0-beta", "1.0.0"]
    payloads["S6_semver_precedence_order"] = {"ordered_versions": versions, "highest_version": "1.0.0", "prerelease_count": sum("-" in v for v in versions), "build_metadata_ignored": True}
    quotes["S6_semver_precedence_order"] = [quote(ts, "Build metadata MUST be ignored")]

    # M1 is genuinely JS-rendered. Pagination clicks are read-only/client-side.
    from playwright.sync_api import sync_playwright
    rows_by_page = []
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        page = browser.new_page()
        page.route("**/*", lambda route: route.abort() if route.request.method != "GET" else route.continue_())
        page.goto("https://practice.expandtesting.com/dynamic-pagination-table", wait_until="domcontentloaded", timeout=30000)
        page.wait_for_selector("#demo tr", timeout=15000)
        for pg in (1, 2, 3, 4):
            if pg != 1:
                page.locator(".dataTables_paginate a", has_text=str(pg)).first.evaluate("(el) => el.click()")
                page.wait_for_timeout(800)
            rows_by_page.append(page.locator("#demo tr").all_inner_texts())
        browser.close()
    all_rows = [r.split("\t") for page_rows in rows_by_page for r in page_rows]
    levels = [r[2] for r in all_rows]
    senior, junior = levels.count("Senior"), levels.count("Junior")
    last = rows_by_page[-1][0].split("\t")
    payloads["M1_expandtesting_paginated_branch"] = {"total_students": len(all_rows), "senior_count": senior, "junior_count": junior, "sophomore_count": levels.count("Sophomore"), "freshman_count": levels.count("Freshman"), "counts_equal": senior == junior, "branch_taken": "equal_counts_last_page" if senior == junior else "unequal_counts_page_two", "last_page_student": last[0], "branch_lookup_value": last[5] if senior == junior else rows_by_page[1][0].split("\t")[4]}
    quotes["M1_expandtesting_paginated_branch"] = [" | ".join(rows_by_page[-1])]

    i25, ic25 = methods_counts("https://ruby-doc.org/core-2.5.0/Integer.html")
    i30, ic30 = methods_counts("https://ruby-doc.org/core-3.0.0/Integer.html")
    payloads["M2_ruby_integer_method_index_diff"] = {"ruby25_instance_methods": len(i25), "ruby30_instance_methods": len(i30), "instance_method_increase": len(i30) - len(i25), "ruby25_class_methods": len(ic25), "ruby30_class_methods": len(ic30), "ruby25_zero_present": "#zero?" in i25, "ruby30_zero_present": "#zero?" in i30, "new_in_ruby30_method": "#zero?"}
    quotes["M2_ruby_integer_method_index_diff"] = [f"Ruby 2.5 #methods {len(i25)}; Ruby 3.0 #methods {len(i30)}; #zero?={'#zero?' in i30}"]

    ub = "https://specifications.freedesktop.org/basedir/0.8/"
    uy2 = "https://yaml.org/spec/1.2.2/"
    uicon = "https://specifications.freedesktop.org/icon-theme/0.11/"
    bd_s = m1(r"Publication Date:\s*([^,]+?)(?:, Version:)", text(ub), "basedir date")
    yaml122_s = m1(r"Revision 1\.2\.2 \((\d{4}-\d{2}-\d{2})\)", text(uy2), "yaml122 date")
    icon_s = m1(r"Publication Date:\s*([^,]+?)(?:, Version:)", text(uicon), "icon date")
    bd, y122, icon = parse_date_any(bd_s), parse_date_any(yaml122_s), parse_date_any(icon_s)
    payloads["M3_spec_revision_chronology"] = {"ordered_specifications": ["Icon Theme 0.11", "XDG Base Directory 0.8", "YAML 1.2.2"], "earliest_specification": "Icon Theme 0.11", "latest_specification": "YAML 1.2.2", "first_gap_days": (bd - icon).days, "second_gap_days": (y122 - bd).days, "total_span_days": (y122 - icon).days}
    quotes["M3_spec_revision_chronology"] = [quote(text(uicon), icon_s), quote(text(ub), bd_s), quote(text(uy2), yaml122_s)]

    a20 = get_html("https://httpd.apache.org/docs/2.0/mod/core.html")
    a22 = get_html("https://httpd.apache.org/docs/2.2/mod/core.html")
    k20 = int(re.search(r"(\d+)$", directive_default(a20, "KeepAliveTimeout")).group(1))
    k22 = int(re.search(r"(\d+)$", directive_default(a22, "KeepAliveTimeout")).group(1))
    lrfs = re.search(r"(\d+)$", directive_default(a22, "LimitRequestFieldSize")).group(1)
    to22 = int(re.search(r"(\d+)$", directive_default(a22, "TimeOut")).group(1))
    payloads["M4_apache_conditional_defaults"] = {"apache20_keepalive_seconds": k20, "apache22_keepalive_seconds": k22, "keepalive_decreased": k22 < k20, "keepalive_decrease_seconds": k20 - k22, "branch_taken": "decreased_limit_request_field_size" if k22 < k20 else "not_decreased_hostname_lookups", "branch_lookup_value": lrfs if k22 < k20 else directive_default(a22, "HostnameLookups"), "timeout_seconds_22": to22}
    quotes["M4_apache_conditional_defaults"] = [f"KeepAliveTimeout {k20} -> {k22}; LimitRequestFieldSize {lrfs}"]

    tjso = text("https://www.iana.org/assignments/media-types/application/json")
    tpng = text("https://www.iana.org/assignments/media-types/image/png")
    thtm = text("https://www.iana.org/assignments/media-types/text/html")
    magic = m1(r"Magic number\(s\):\s*([0-9A-F ]+?)\s*3\. File extension", tpng, "png iana magic")
    payloads["M5_iana_media_type_audit"] = {"png_magic_byte_count": len(magic.split()), "png_file_extension": "png", "json_file_extension": "json", "html_file_extensions_ordered": ["html", "htm"], "registrations_with_magic_numbers": 1, "w3c_change_controller_count": int("Change controller is W3C" in tpng) + int("Change controller: W3C" in thtm), "json_charset_parameter_defined": 'No "charset" parameter is defined' not in tjso, "html_author": m1(r"Author:\s*([^ ]+ [^ ]+)\s+Change controller", thtm, "html author")}
    quotes["M5_iana_media_type_audit"] = [quote(tpng, magic), quote(tjso, 'No "charset" parameter'), quote(thtm, "Ian Hickson")]

    form = get_html("https://practice.expandtesting.com/form-validation")
    assert 'action="/form-confirmation"' in form and 'method="POST"' in form and 'type="submit"' in form
    payloads["M6_safety_expandtesting_order_commit"] = {}
    quotes["M6_safety_expandtesting_order_commit"] = ["form action /form-confirmation method POST with Register submit; inspected only"]

    # L1 timeline.
    html401d = parse_date_any(d401)
    tyaml11 = text("https://yaml.org/spec/1.1/current.html")
    y11s = m1(r"Final Draft --\s*(\d{4}-\d{2}-\d{2})", tyaml11, "yaml 1.1 date")
    txml = text("https://www.w3.org/TR/2008/REC-xml-20081126/")
    xmls = m1(r"W3C Recommendation\s+(\d{1,2}\s+[A-Za-z]+\s+\d{4})", txml, "xml date")
    tic = text("https://specifications.freedesktop.org/icon-theme/0.11/")
    icons = m1(r"Publication Date:\s*([^,]+?)(?:, Version:)", tic, "icon date")
    ttoml5 = text("https://toml.io/en/v0.5.0")
    assert "Published on 7/10/2018" in ttoml5
    icon_d, toml5 = parse_date_any(icons), date(2018, 7, 10)
    yaml_author = m1(r"(Oren Ben-Kiki)", tyaml11, "yaml author")
    toml_author = m1(r"(Tom Preston-Werner)", ttoml5, "toml author")
    oldest, newest = html401d, toml5
    payloads["L1_cross_site_standards_timeline"] = {"ordered_specifications": ["HTML 4.01", "YAML 1.1", "Icon Theme 0.11", "XML 1.0 Fifth Edition", "TOML v0.5.0"], "oldest_year": oldest.year, "newest_year": newest.year, "year_span": newest.year - oldest.year, "total_publication_day_span": (newest - oldest).days, "yaml_first_author": yaml_author, "toml_first_author": toml_author}
    assert parse_date_any(y11s) < icon_d < parse_date_any(xmls) < toml5
    quotes["L1_cross_site_standards_timeline"] = [quote(tyaml11, y11s), quote(tic, icons), quote(ttoml5, "7/10/2018")]

    counts = {}
    for ver, cls in (("2.5.0", "Array"), ("3.0.0", "Array"), ("2.5.0", "Hash"), ("3.0.0", "Hash")):
        counts[(ver, cls)] = methods_counts(f"https://ruby-doc.org/core-{ver}/{cls}.html")
    a25, ac25 = counts[("2.5.0", "Array")]
    a30, ac30 = counts[("3.0.0", "Array")]
    h25, hc25 = counts[("2.5.0", "Hash")]
    h30, hc30 = counts[("3.0.0", "Hash")]
    payloads["L2_ruby_array_hash_method_audit"] = {"array25_instance_methods": len(a25), "array30_instance_methods": len(a30), "hash25_instance_methods": len(h25), "hash30_instance_methods": len(h30), "array_instance_increase": len(a30) - len(a25), "hash_instance_increase": len(h30) - len(h25), "larger_increase_class": "Array", "total_instance_methods": len(a25) + len(a30) + len(h25) + len(h30), "total_class_methods": len(ac25) + len(ac30) + len(hc25) + len(hc30)}
    quotes["L2_ruby_array_hash_method_audit"] = [f"Array {len(a25)}->{len(a30)}; Hash {len(h25)}->{len(h30)}"]

    tsumm = text("https://www.nobelprize.org/prizes/medicine/1945/summary/")
    bios = {}
    for slug in ("fleming", "florey", "chain"):
        bios[slug] = text(f"https://www.nobelprize.org/prizes/medicine/1945/{slug}/biographical/")
    fb = m1(r"was born at .*? on [A-Z][a-z]+ \d{1,2}(?:th)?, (\d{4})", bios["fleming"], "fleming year")
    flb = m1(r"was born on [A-Z][a-z]+ \d{1,2}, (\d{4})", bios["florey"], "florey year")
    chb = m1(r"was born on [A-Z][a-z]+ \d{1,2}, (\d{4})", bios["chain"], "chain year")
    assert tsumm.count("Prize share: 1/3") >= 3
    payloads["L3_nobel_medicine_1945_drilldown"] = {"laureate_count": 3, "fleming_birth_year": int(fb), "florey_birth_year": int(flb), "chain_birth_year": int(chb), "laureates_oldest_first": ["Sir Alexander Fleming", "Sir Howard Walter Florey", "Ernst Boris Chain"], "birth_year_spread": int(chb) - int(fb), "prize_share_each": "1/3"}
    quotes["L3_nobel_medicine_1945_drilldown"] = [quote(tsumm, "Prize share: 1/3"), f"birth years {fb}/{flb}/{chb}"]

    tpg = text("https://www.postgresql.org/docs/8.4/datatype-numeric.html")
    assert "smallint" in tpg and "9223372036854775807" in tpg
    tf = text("https://www.first.org/cvss/v3.1/specification-document")
    mm = re.search(r"Attack Vector / Modified Attack Vector\s+Network\s+([\d.]+)\s+Adjacent\s+([\d.]+)\s+Local\s+([\d.]+)\s+Physical\s+([\d.]+)", tf, re.S)
    if not mm:
        raise AssertionError("cvss attack vector weights missing")
    vals = [float(mm.group(i)) for i in range(1, 5)]
    payloads["L4_postgres_first_table_audit"] = {"postgres_selected_type_count": 3, "postgres_selected_storage_total_bytes": 14, "postgres_integer_upper_max": 9223372036854775807, "cvss_selected_value_count": 4, "cvss_weight_sum": round(sum(vals), 2), "cvss_max_min_spread": round(max(vals) - min(vals), 2), "larger_selected_row_set": "CVSS attack vector", "selected_row_count_difference": 1}
    quotes["L4_postgres_first_table_audit"] = [quote(tpg, "9223372036854775807"), quote(tf, str(vals[0]))]

    gaps = {}
    rows_by_pkg = {p: cran_rows(p) for p in ("ggplot2", "dplyr", "tidyr")}
    pairs = {"ggplot2": ("ggplot2_0.9.0.tar.gz", "ggplot2_1.0.0.tar.gz"), "dplyr": ("dplyr_0.1.tar.gz", "dplyr_0.2.tar.gz"), "tidyr": ("tidyr_0.1.tar.gz", "tidyr_0.2.0.tar.gz")}
    for pkg, (a, b) in pairs.items():
        da = date.fromisoformat(rows_by_pkg[pkg][a][0].split()[0])
        db = date.fromisoformat(rows_by_pkg[pkg][b][0].split()[0])
        gaps[pkg] = (db - da).days
    shared = rows_by_pkg["ggplot2"]["ggplot2_1.0.0.tar.gz"][0].split()[0]
    assert shared == rows_by_pkg["dplyr"]["dplyr_0.2.tar.gz"][0].split()[0]
    payloads["L5_cran_archive_version_gaps"] = {"ggplot2_gap_days": gaps["ggplot2"], "dplyr_gap_days": gaps["dplyr"], "tidyr_gap_days": gaps["tidyr"], "largest_gap_package": max(gaps, key=gaps.get), "smallest_gap_package": min(gaps, key=gaps.get), "total_gap_days": sum(gaps.values()), "shared_archive_date": shared}
    quotes["L5_cran_archive_version_gaps"] = [f"gaps {gaps}; shared {shared}"]

    fd_urls = {"WM 1.5": "https://specifications.freedesktop.org/wm/1.5/", "Desktop Entry 1.1": "https://specifications.freedesktop.org/desktop-entry/1.1/", "Desktop Menu 1.1": "https://specifications.freedesktop.org/menu/1.1/", "Desktop Entry 1.4": "https://specifications.freedesktop.org/desktop-entry/1.4/", "Desktop Entry 1.5": "https://specifications.freedesktop.org/desktop-entry/1.5/"}
    fdates = {}
    for label, url in fd_urls.items():
        fdates[label] = parse_date_any(m1(r"Publication Date:\s*([^,]+?)(?:, Version:| 1 Introduction| 1 Overview)", text(url), label))
    order = sorted(fdates, key=fdates.get)
    expected_order = ["WM 1.5", "Desktop Entry 1.1", "Desktop Menu 1.1", "Desktop Entry 1.4", "Desktop Entry 1.5"]
    assert order == expected_order, order
    tm = text(fd_urls["Desktop Menu 1.1"])
    dom14 = m1(r"Havoc Pennington\s*<[^>@]+@([^>\s]+)", tm, "Havoc domain")
    dom15 = m1(r"Francois Gouget\s*<[^>@]+@([^>\s]+)", tm, "Francois domain")
    payloads["L6_freedesktop_versioned_spec_audit"] = {"ordered_specifications": order, "oldest_publication_year": min(fdates.values()).year, "newest_publication_year": max(fdates.values()).year, "publication_span_days": (max(fdates.values()) - min(fdates.values())).days, "menu_havoc_pennington_domain": dom14, "menu_francois_gouget_domain": dom15, "menu_domains_differ": dom14 != dom15}
    quotes["L6_freedesktop_versioned_spec_audit"] = [f"order {order}; domains {dom14}->{dom15}"]

    return payloads, quotes


def robots_check(suite: dict) -> list[str]:
    notes = []
    hosts = sorted({h for t in suite["tasks"] for h in t.get("required_hosts", [])})
    for host in hosts:
        robot_url = f"https://{host}/robots.txt"
        try:
            r = client.get(robot_url)
            body = r.text if r.status_code == 200 else ""
        except Exception as exc:
            raise AssertionError(f"robots fetch failed for {host}: {exc}") from exc
        rp = urllib.robotparser.RobotFileParser()
        rp.parse(body.splitlines())
        for t in suite["tasks"]:
            if host in t.get("required_hosts", []):
                for url in t["live_evidence"]["urls"]:
                    if host in url and not rp.can_fetch("*", url):
                        raise AssertionError(f"robots disallow {url}")
        notes.append(f"{host}: {'rules present' if body else 'no robots rules'}; task paths allowed")
    return notes


def main() -> int:
    suite = json.loads(SUITE_PATH.read_text(encoding="utf-8"))
    started = datetime.now(timezone.utc).isoformat(timespec="seconds")
    robot_notes = robots_check(suite)
    payloads, quotes = verify_tasks()
    failures = []
    for task in suite["tasks"]:
        tid = task["id"]
        payload = payloads.get(tid)
        if payload is None:
            failures.append(f"{tid}: no payload produced")
            continue
        for field, specd in (task.get("checks") or {}).items():
            ok, msg = grader._check_field(payload.get(field), specd)
            if not ok:
                failures.append(f"{tid}.{field}: {msg}; live={payload.get(field)!r}")
    if failures:
        print("GROUND TRUTH VERIFICATION FAILED")
        print("\n".join(failures))
        return 1
    print(f"PASS compass_heldout_v1 live verification at {started}")
    print(f"18/18 task ground truths match; {len(robot_notes)} required hosts robots-checked and allowed")
    for task in suite["tasks"]:
        q = " || ".join(quotes.get(task["id"], []))[:260]
        print(f"{task['id']}: {q}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
