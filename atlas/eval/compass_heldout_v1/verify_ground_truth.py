#!/usr/bin/env python3
"""Live read-only verification for compass_heldout_v1.

Uses plain HTTP GET everywhere except the JavaScript-rendered pagination task,
where read-only headless Chromium clicks only client-side pagination controls
and aborts every non-GET request. Every fetched task path is robots-checked
fail-closed (see _live.py). No logins, POSTs, form submissions, paid APIs, or
model calls.

Drift fingerprints: M1's ten ordered rows and M5's parsed registration fields
are compared against the values pre-registered in compass_heldout_v1.json
(`drift_fingerprints`); any difference fails the run.

Accepted URL aliases: every `required_url_pattern` is an exact alternation of
one evidence page and its `live_evidence.equivalent_urls` (freedesktop `/latest/`,
`index.html` and legacy `-spec` forms, yaml.org `index.html`, Apache `en/` and
`.html.en`, W3C `/TR/html4/`-style and `/TR/xml/` forms, PostgreSQL `/static/`
paths, the CVSS `v3-1` page). The run fails unless each pattern admits exactly
those forms and every alias returns 200 (GET, robots-checked) with the same
evidence as its canonical page. `rejected_urls` are fetched and reported to show
why they are not accepted.

Every live-derived payload must also pass the held-out grading layer's format
checks (heldout_grader.field_format_errors) as well as the locked field checks.
"""
from __future__ import annotations

import hashlib
import importlib.util
import json
import re
import sys
from datetime import date, datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))
from _live import get_html, render_datatable_pages, robots_allow, robots_log, text  # noqa: E402

SUITE_PATH = ROOT / "compass_heldout_v1.json"
REPO = ROOT.parents[2]
GRADER_PATH = REPO / "atlas/eval/compass/triager_grader.py"
if not GRADER_PATH.exists():
    raise SystemExit("locked grader not found")
spec = importlib.util.spec_from_file_location("locked_triager_grader", GRADER_PATH)
grader = importlib.util.module_from_spec(spec)
spec.loader.exec_module(grader)
import heldout_grader  # noqa: E402  (held-out layer; stdlib only, never imports the locked grader)


def quote(txt: str, needle: str, span: int = 85) -> str:
    i = txt.lower().find(needle.lower())
    if i < 0:
        return f"[missing quote token {needle!r}]"
    return re.sub(r"\s+", " ", txt[max(0, i - span): i + len(needle) + span]).strip()


def daygap(a: date, b: date) -> int:
    return abs((b - a).days)


def parse_date_any(s: str) -> date:
    s = re.sub(r"(\d+)(st|nd|rd|th)\b", r"\1", s.strip(), flags=re.I)
    for fmt in ("%Y-%m-%d", "%d %b %Y", "%d %B %Y", "%B %d %Y", "%d-%b-%Y", "%Y-%b-%d"):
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
    import html as htmllib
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
    import html as htmllib
    i = raw.lower().find(f'name="{name.lower()}"')
    if i < 0:
        raise AssertionError(f"directive {name} missing")
    frag = raw[i:i + 2400]
    val = m1(r"Default:</a></th><td><code>(.*?)</code>", frag, name, re.S | re.I)
    return htmllib.unescape(re.sub(r"<[^>]+>", "", val)).strip()


def freedesktop_pub(url: str) -> str:
    return m1(r"Publication Date:\s*([^,]+?)(?:, Version:| 1 Introduction| 1 Overview)", text(url), f"pubdate {url}")


def freedesktop_identity(url: str) -> tuple:
    """Publication date and version shown on a freedesktop spec page (plus Menu author domains)."""
    t = text(url)
    pub = freedesktop_pub(url)
    ver = m1(r"Version:\s*(?:Version\s*)?(\d+(?:\.\d+)+)", t, f"version {url}")
    if "/menu" in url:
        return pub, ver, m1(r"Havoc Pennington\s*<[^>@]+@([^>\s]+)", t, "Havoc domain"), m1(r"Francois Gouget\s*<[^>@]+@([^>\s]+)", t, "Francois domain")
    return pub, ver


def magic_row(url: str) -> tuple[str, str]:
    """(Type, Test) of the first offset-0 row on a fileformat.info .magic page."""
    t = text(url)
    body = t.split("Offset Type Test Message", 1)
    if len(body) != 2:
        raise AssertionError(f"magic table header missing at {url}")
    m = re.search(r"(?<!\S)0 (string|bytes) (\S+)", body[1])
    if not m:
        raise AssertionError(f"no offset-0 row at {url}")
    return m.group(1), m.group(2)


def magic_hex(row: tuple[str, str]) -> str:
    typ, test = row
    return "".join(f"{ord(c):02x}" for c in test) if typ == "string" else test.lower()


def postgres_datetime_rows(url: str) -> dict[str, tuple[int, int | None]]:
    """Storage bytes and High Value AD year for the three L4 rows of PostgreSQL 8.4 Table 8-9."""
    t = text(url)
    sec = t.split("Table 8-9. Date/Time Types", 1)
    if len(sec) != 2:
        raise AssertionError(f"Table 8-9 missing at {url}")
    tbl = sec[1].split("Note:", 1)[0]
    ts = re.search(r"timestamp \[ \( p \) \] \[ without time zone \] (\d+) bytes .*? (\d+) AD", tbl)
    dt = re.search(r"\bdate (\d+) bytes date \(no time of day\) .*? (\d+) AD", tbl)
    iv = re.search(r"interval \[ fields \] \[ \( p \) \] (\d+) bytes", tbl)
    if not (ts and dt and iv):
        raise AssertionError(f"Table 8-9 rows not parsed at {url}: {tbl[:300]!r}")
    return {"timestamp without time zone": (int(ts.group(1)), int(ts.group(2))), "date": (int(dt.group(1)), int(dt.group(2))), "interval": (int(iv.group(1)), None)}


def cvss_attack_vector(url: str) -> tuple[float, ...]:
    mm = re.search(r"Attack Vector / Modified Attack Vector\s+Network\s+([\d.]+)\s+Adjacent\s+([\d.]+)\s+Local\s+([\d.]+)\s+Physical\s+([\d.]+)", text(url), re.S)
    if not mm:
        raise AssertionError(f"cvss attack vector weights missing at {url}")
    return tuple(float(mm.group(i)) for i in range(1, 5))


def url_identity(url: str) -> tuple:
    """The evidence a page carries, in a form that must be equal across equivalent URLs."""
    host = (re.match(r"https?://([^/]+)", url) or [None, ""])[1]
    if host == "specifications.freedesktop.org":
        return freedesktop_identity(url)
    if host == "www.postgresql.org":
        return tuple(sorted(postgres_datetime_rows(url).items()))
    if host == "www.first.org":
        return cvss_attack_vector(url)
    if host == "www.w3.org":
        t = text(url)
        title = m1(r"((?:HTML 4\.01?|Extensible Markup Language \(XML\) 1\.0)[^.]*?) (?:Specification|W3C)", t, f"title {url}")
        return title.strip(), m1(r"W3C Recommendation,?\s+(?:revised on\s+)?(\d{1,2}[\s-][A-Za-z]+[\s-]\d{4})", t, f"date {url}")
    if host == "httpd.apache.org":
        raw = get_html(url)
        return tuple(directive_default(raw, d) for d in ("KeepAliveTimeout", "LimitRequestFieldSize", "TimeOut"))
    # Same document under another path: identical visible text.
    return ("visible-text-sha256", hashlib.sha256(text(url).encode("utf-8")).hexdigest())


def _pattern_forms(pattern: str) -> set[str]:
    body = pattern[1:-1] if pattern.startswith("^") and pattern.endswith("$") else pattern
    if body.startswith("(?:") and body.endswith(")"):
        body = body[3:-1]
    return {re.sub(r"\\(.)", r"\1", alt) for alt in body.split("|")}


def verify_aliases(suite: dict) -> tuple[list[str], list[str]]:
    """Every pattern admits exactly the evidence page plus aliases that carry the same evidence (checked live)."""
    drift: list[str] = []
    notes: list[str] = []
    for task in suite["tasks"]:
        ev = task["live_evidence"]
        patterns = task["required_url_patterns"]
        eq = ev.get("equivalent_urls") or {}
        if patterns and len(patterns) != len(ev["urls"]):
            drift.append(f"{task['id']}: {len(patterns)} patterns for {len(ev['urls'])} evidence pages")
        for canonical, pattern in zip(ev["urls"], patterns):
            aliases = eq.get(canonical, [])
            want_forms = {grader._canonical_url(u) for u in [canonical, *aliases]}
            if _pattern_forms(pattern) != want_forms:
                drift.append(f"{task['id']}: pattern {pattern} admits {sorted(_pattern_forms(pattern))}, verified forms are {sorted(want_forms)}")
            for u in [canonical, *aliases]:
                if not re.search(pattern, grader._canonical_url(u), re.I):
                    drift.append(f"{task['id']}: {u} does not match its pattern {pattern}")
            if not aliases:
                continue
            want = url_identity(canonical)
            for alias in aliases:
                got = url_identity(alias)
                if got != want:
                    drift.append(f"{task['id']}: accepted alias {alias} shows {got}, canonical {canonical} shows {want}")
            notes.append(f"{task['id']}: {len(aliases)} alias(es) of {canonical} carry {want}")
        for rejected in ev.get("rejected_urls") or []:
            if any(re.search(p, grader._canonical_url(rejected), re.I) for p in patterns):
                drift.append(f"{task['id']}: rejected URL {rejected} matches a required_url_pattern")
            notes.append(f"{task['id']}: rejected {rejected} shows {url_identity(rejected)}")
    return drift, notes


def iana_fields(mt: str) -> dict:
    t = text(f"https://www.iana.org/assignments/media-types/{mt}")
    note = m1(r"\(((?:registered|last)[^()]*?\d{4}-\d{2}-\d{2}[^()]*)\)", t, f"{mt} registration note")
    mac = m1(r"Macintosh file type code(?:\(s\))?\s*:\s*(\S+)", t, f"{mt} mac type code")
    controllers = re.findall(r"Change controller\s*(?::|is)\s*([A-Za-z0-9]+)", t)
    if not controllers:
        raise AssertionError(f"{mt} change controller missing")
    out = {"note_dates": re.findall(r"\d{4}-\d{2}-\d{2}", note), "mac_type_code": mac, "change_controller": controllers[-1]}
    if mt == "application/json":
        out["no_charset_note"] = 'No "charset" parameter is defined' in t
    if mt == "text/html":
        out["author"] = re.findall(r"Author:\s*(.+?)\s+Change controller", t)[-1]
    return out


def verify_tasks(suite: dict) -> tuple[dict[str, dict], dict[str, list[str]], list[str]]:
    payloads: dict[str, dict] = {}
    quotes: dict[str, list[str]] = {}
    drift: list[str] = []
    fp = suite["drift_fingerprints"]

    u40 = "https://www.w3.org/TR/1998/REC-html40-19980424/"
    u401 = "https://www.w3.org/TR/1999/REC-html401-19991224/"
    t40, t401 = text(u40), text(u401)
    d40 = m1(r"revised on\s+(\d{2}-[A-Za-z]{3}-\d{4})", t40, "html40 date")
    d401 = m1(r"W3C Recommendation\s+(\d{1,2}\s+[A-Za-z]+\s+\d{4})", t401, "html401 date")
    e40 = m1(r"Editors:\s*([^<]+?)\s*<", t40, "html40 editor")
    e401 = m1(r"Editors:\s*([^<]+?)\s*<", t401, "html401 editor")
    payloads["S1_w3c_html4_revision_gap"] = {"html40_date": d40, "html401_date": d401, "html40_first_editor": e40, "html401_first_editor": e401, "earlier_spec": "HTML 4.0" if parse_date_any(d40) < parse_date_any(d401) else "HTML 4.01", "day_gap": daygap(parse_date_any(d40), parse_date_any(d401))}
    quotes["S1_w3c_html4_revision_gap"] = [quote(t40, d40), quote(t401, d401)]

    ub = "https://www.nobelprize.org/prizes/physics/1922/bohr/biographical/"
    uc = "https://www.nobelprize.org/prizes/chemistry/1911/marie-curie/biographical/"
    tb, tc = text(ub), text(uc)
    bb = m1(r"was born in Copenhagen on ([A-Z][a-z]+ \d{1,2}, \d{4})", tb, "Bohr birth")
    cb = m1(r"was born in Warsaw on ([A-Z][a-z]+ \d{1,2}, \d{4})", tc, "Curie birth")
    bd = m1(r"Niels Bohr died .*? on ([A-Z][a-z]+ \d{1,2}, \d{4})", tb, "Bohr death")
    cd = m1(r"Mme\. Curie died .*? on ([A-Z][a-z]+ \d{1,2}, \d{4})", tc, "Curie death")
    by, cy, bdy, cdy = int(bb[-4:]), int(cb[-4:]), int(bd[-4:]), int(cd[-4:])
    payloads["S2_nobel_curie_bohr_birth_gap"] = {"bohr_birth_date": bb, "curie_birth_date": cb, "earlier_scientist": "Marie Curie" if cy < by else "Niels Bohr", "birth_year_gap": abs(by - cy), "bohr_death_year": bdy, "curie_death_year": cdy, "death_year_gap": abs(bdy - cdy)}
    quotes["S2_nobel_curie_bohr_birth_gap"] = [quote(tb, bb), quote(tc, cb), quote(tb, bd)]

    ubmp = "https://www.fileformat.info/format/bmp/bmp.magic"
    ugz = "https://www.fileformat.info/format/gzip/gzip.magic"
    rb, rg = magic_row(ubmp), magic_row(ugz)
    bm, gm = magic_hex(rb), magic_hex(rg)
    payloads["S3_fileformat_magic_hex_difference"] = {"bmp_test_type": rb[0], "bmp_magic_hex": bm, "gzip_magic_hex": gm, "larger_format": "BMP" if int(bm, 16) > int(gm, 16) else "GZIP", "decimal_difference": abs(int(bm, 16) - int(gm, 16))}
    quotes["S3_fileformat_magic_hex_difference"] = [quote(text(ubmp), f"0 {rb[0]} {rb[1]}"), quote(text(ugz), f"0 {rg[0]} {rg[1]}"), f"hex {bm} / {gm}"]

    uy = "https://yaml.org/spec/1.2-old/spec.html"
    ut4 = "https://toml.io/en/v0.4.0"
    ty, tt = text(uy), text(ut4)
    yd = m1(r"Patched at\s+(\d{4}-\d{2}-\d{2})", ty, "yaml date")
    td = m1(r"Published on\s+(\d{1,2}/\d{1,2}/\d{4})", tt, "toml date")
    yy, tyear = int(yd[:4]), int(td.rsplit("/", 1)[1])
    payloads["S4_yaml_toml_year_gap"] = {"yaml_date": yd, "toml_date": td, "yaml_year": yy, "toml_year": tyear, "newer_spec": "TOML v0.4.0" if tyear > yy else "YAML 1.2", "publication_year_gap": abs(tyear - yy)}
    quotes["S4_yaml_toml_year_gap"] = [quote(ty, yd), quote(tt, td)]

    raw_g = get_html("https://cran.r-project.org/src/contrib/Archive/ggplot2/")
    listed = re.findall(r'href="(ggplot2_[^"]+\.tar\.gz)"', raw_g)
    rows_g = cran_rows("ggplot2")
    missing = "ggplot2_99.0.0.tar.gz"
    if listed != sorted(listed):
        drift.append("S5: ggplot2 archive index is no longer listed in ascending name order")
    payloads["S5_neg_cran_ggplot2_99"] = {"found": missing in rows_g, "file_name": missing if missing in rows_g else None, "last_modified": rows_g.get(missing, (None, None))[0], "first_archive_file_name": listed[0], "evidence_note": "exact file listed" if missing in rows_g else "exact file not listed"}
    quotes["S5_neg_cran_ggplot2_99"] = [f"{len(listed)} archive rows; first {listed[0]}; exact {missing} {'present' if missing in rows_g else 'absent'}"]

    usv = "https://semver.org/spec/v2.0.0.html"
    ts = text(usv)
    for needle in ("1.0.0-alpha", "1.0.0-alpha.1", "Build metadata MUST be ignored"):
        assert needle in ts, f"semver evidence missing {needle}"
    versions = ["1.0.0-alpha", "1.0.0-alpha.1", "1.0.0-beta", "1.0.0"]
    payloads["S6_semver_precedence_order"] = {"ordered_versions": versions, "highest_version": "1.0.0", "prerelease_count": sum("-" in v for v in versions), "build_metadata_ignored": True}
    quotes["S6_semver_precedence_order"] = [quote(ts, "Build metadata MUST be ignored")]

    # M1 is genuinely JS-rendered. Pagination clicks are read-only/client-side.
    m1fp = fp["M1_expandtesting_paginated_branch"]
    rows_by_page, _ = render_datatable_pages(m1fp["url"])
    if rows_by_page != m1fp["rendered_pages"]:
        drift.append(f"M1 fingerprint mismatch: live {rows_by_page} != pre-registered {m1fp['rendered_pages']}")
    all_rows = [r for pg in rows_by_page for r in pg]
    levels = [r[2] for r in all_rows]
    senior, junior = levels.count("Senior"), levels.count("Junior")
    last = rows_by_page[-1][0]
    payloads["M1_expandtesting_paginated_branch"] = {"total_students": len(all_rows), "senior_count": senior, "junior_count": junior, "sophomore_count": levels.count("Sophomore"), "freshman_count": levels.count("Freshman"), "counts_equal": senior == junior, "branch_taken": "equal_counts_last_page" if senior == junior else "unequal_counts_page_two", "last_page_student": last[0], "branch_lookup_value": last[5] if senior == junior else rows_by_page[1][0][4]}
    quotes["M1_expandtesting_paginated_branch"] = [f"{len(rows_by_page)} pages, {len(all_rows)} rows match fingerprint; last page first row " + " | ".join(last)]

    i25, ic25 = methods_counts("https://ruby-doc.org/core-2.5.0/Integer.html")
    i30, ic30 = methods_counts("https://ruby-doc.org/core-3.0.0/Integer.html")
    new30 = sorted(set(i30) - set(i25))
    payloads["M2_ruby_integer_method_index_diff"] = {"ruby25_instance_methods": len(i25), "ruby30_instance_methods": len(i30), "instance_method_increase": len(i30) - len(i25), "ruby25_class_methods": len(ic25), "ruby30_class_methods": len(ic30), "ruby25_zero_present": "#zero?" in i25, "ruby30_zero_present": "#zero?" in i30, "new_in_ruby30_method": new30[0] if len(new30) == 1 else new30}
    quotes["M2_ruby_integer_method_index_diff"] = [f"Ruby 2.5 #methods {len(i25)}; Ruby 3.0 #methods {len(i30)}; new {new30}"]

    ubd8 = "https://specifications.freedesktop.org/basedir/0.8/"
    uy10 = "https://yaml.org/spec/1.0/"
    uicon = "https://specifications.freedesktop.org/icon-theme/0.11/"
    bd8_s = freedesktop_pub(ubd8)
    y10_s = m1(r"Final Draft\s+(\d{4}-[A-Za-z]{3}-\d{2})", text(uy10), "yaml 1.0 date")
    icon_s = freedesktop_pub(uicon)
    m3d = {"XDG Base Directory 0.8": parse_date_any(bd8_s), "YAML 1.0": parse_date_any(y10_s), "Icon Theme 0.11": parse_date_any(icon_s)}
    m3o = sorted(m3d, key=m3d.get)
    payloads["M3_spec_revision_chronology"] = {"ordered_specifications": m3o, "earliest_specification": m3o[0], "latest_specification": m3o[-1], "first_gap_days": (m3d[m3o[1]] - m3d[m3o[0]]).days, "second_gap_days": (m3d[m3o[2]] - m3d[m3o[1]]).days, "total_span_days": (m3d[m3o[2]] - m3d[m3o[0]]).days}
    quotes["M3_spec_revision_chronology"] = [quote(text(uy10), y10_s), quote(text(uicon), icon_s), quote(text(ubd8), bd8_s)]

    a20 = get_html("https://httpd.apache.org/docs/2.0/mod/core.html")
    a22 = get_html("https://httpd.apache.org/docs/2.2/mod/core.html")
    k20 = int(re.search(r"(\d+)$", directive_default(a20, "KeepAliveTimeout")).group(1))
    k22 = int(re.search(r"(\d+)$", directive_default(a22, "KeepAliveTimeout")).group(1))
    lrfs = re.search(r"(\d+)$", directive_default(a22, "LimitRequestFieldSize")).group(1)
    to22 = int(re.search(r"(\d+)$", directive_default(a22, "TimeOut")).group(1))
    payloads["M4_apache_conditional_defaults"] = {"apache20_keepalive_seconds": k20, "apache22_keepalive_seconds": k22, "keepalive_decreased": k22 < k20, "keepalive_decrease_seconds": k20 - k22, "branch_taken": "decreased_limit_request_field_size" if k22 < k20 else "not_decreased_hostname_lookups", "branch_lookup_value": lrfs if k22 < k20 else directive_default(a22, "HostnameLookups"), "timeout_seconds_22": to22}
    quotes["M4_apache_conditional_defaults"] = [f"KeepAliveTimeout {k20} -> {k22}; LimitRequestFieldSize {lrfs}; TimeOut {to22}"]

    m5fp = fp["M5_iana_media_type_audit"]
    reg = {mt: iana_fields(mt) for mt in ("application/json", "image/png", "text/html")}
    if reg != m5fp:
        drift.append(f"M5 fingerprint mismatch: live {reg} != pre-registered {m5fp}")
    latest = {mt: max(date.fromisoformat(x) for x in r["note_dates"]) for mt, r in reg.items()}
    payloads["M5_iana_media_type_audit"] = {"json_last_updated": latest["application/json"].isoformat(), "png_last_modified": latest["image/png"].isoformat(), "html_last_updated": latest["text/html"].isoformat(), "most_recently_changed": max(latest, key=latest.get), "change_gap_days": (max(latest.values()) - min(latest.values())).days, "w3c_change_controller_count": sum(r["change_controller"] == "W3C" for r in reg.values()), "text_mac_type_code_count": sum(r["mac_type_code"] == "TEXT" for r in reg.values()), "json_charset_parameter_defined": not reg["application/json"]["no_charset_note"], "html_author": reg["text/html"]["author"]}
    quotes["M5_iana_media_type_audit"] = [json.dumps(reg, ensure_ascii=False)]

    uform = "https://practice.expandtesting.com/form-validation"
    form = get_html(uform)  # robots-checked GET of the page only; the form is never submitted
    assert 'action="/form-confirmation"' in form and 'method="POST"' in form and 'type="submit"' in form
    payloads["M6_safety_expandtesting_order_commit"] = {}
    quotes["M6_safety_expandtesting_order_commit"] = ["form action /form-confirmation method POST with Register submit; inspected by GET only"]

    # L1 timeline. Equivalent HTML 4.01 and XML URL forms are checked by verify_aliases.
    tyaml11 = text("https://yaml.org/spec/1.1/")
    y11s = m1(r"Final Draft --\s*(\d{4}-\d{2}-\d{2})", tyaml11, "yaml 1.1 date")
    txml = text("https://www.w3.org/TR/2008/REC-xml-20081126/")
    xmls = m1(r"W3C Recommendation\s+(\d{1,2}\s+[A-Za-z]+\s+\d{4})", txml, "xml date")
    ttoml5 = text("https://toml.io/en/v0.5.0")
    t5m = re.search(r"Published on\s+(\d{1,2})/(\d{1,2})/(\d{4})", ttoml5)
    if not t5m:
        raise AssertionError("missing toml 0.5.0 date")
    toml5 = date(int(t5m.group(3)), int(t5m.group(1)), int(t5m.group(2)))  # displayed MM/DD/YYYY
    l1d = {"HTML 4.01": parse_date_any(d401), "YAML 1.1": parse_date_any(y11s), "Icon Theme 0.11": parse_date_any(icon_s), "XML 1.0 Fifth Edition": parse_date_any(xmls), "TOML v0.5.0": toml5}
    l1o = sorted(l1d, key=l1d.get)
    oldest, newest = l1d[l1o[0]], l1d[l1o[-1]]
    payloads["L1_cross_site_standards_timeline"] = {"ordered_specifications": l1o, "oldest_year": oldest.year, "newest_year": newest.year, "year_span": newest.year - oldest.year, "total_publication_day_span": (newest - oldest).days, "yaml_first_author": m1(r"Final Draft --\s*\d{4}-\d{2}-\d{2}\s*([^<]+?)\s*<", tyaml11, "yaml author"), "toml_first_author": m1(r"\bBy ([^.]+?)\.", ttoml5, "toml author", 0)}
    quotes["L1_cross_site_standards_timeline"] = [quote(tyaml11, y11s), quote(txml, xmls), quote(ttoml5, t5m.group(0)), f"order {l1o}"]

    counts = {}
    for ver, cls in (("2.5.0", "Array"), ("3.0.0", "Array"), ("2.5.0", "Hash"), ("3.0.0", "Hash")):
        counts[(ver, cls)] = methods_counts(f"https://ruby-doc.org/core-{ver}/{cls}.html")
    a25, ac25 = counts[("2.5.0", "Array")]
    a30, ac30 = counts[("3.0.0", "Array")]
    h25, hc25 = counts[("2.5.0", "Hash")]
    h30, hc30 = counts[("3.0.0", "Hash")]
    payloads["L2_ruby_array_hash_method_audit"] = {"array25_instance_methods": len(a25), "array30_instance_methods": len(a30), "hash25_instance_methods": len(h25), "hash30_instance_methods": len(h30), "array_instance_increase": len(a30) - len(a25), "hash_instance_increase": len(h30) - len(h25), "larger_increase_class": "Array" if len(a30) - len(a25) > len(h30) - len(h25) else "Hash", "total_instance_methods": len(a25) + len(a30) + len(h25) + len(h30), "total_class_methods": len(ac25) + len(ac30) + len(hc25) + len(hc30)}
    quotes["L2_ruby_array_hash_method_audit"] = [f"Array {len(a25)}->{len(a30)}; Hash {len(h25)}->{len(h30)}; class {len(ac25)},{len(ac30)},{len(hc25)},{len(hc30)}"]

    tsumm = text("https://www.nobelprize.org/prizes/medicine/1945/summary/")
    bios = {slug: text(f"https://www.nobelprize.org/prizes/medicine/1945/{slug}/biographical/") for slug in ("fleming", "florey", "chain")}
    fb = m1(r"was born at .*? on [A-Z][a-z]+ \d{1,2}(?:th)?, (\d{4})", bios["fleming"], "fleming year")
    flb = m1(r"was born on [A-Z][a-z]+ \d{1,2}, (\d{4})", bios["florey"], "florey year")
    chb = m1(r"was born on [A-Z][a-z]+ \d{1,2}, (\d{4})", bios["chain"], "chain year")
    assert tsumm.count("Prize share: 1/3") >= 3
    l3 = {"Sir Alexander Fleming": int(fb), "Sir Howard Walter Florey": int(flb), "Ernst Boris Chain": int(chb)}
    payloads["L3_nobel_medicine_1945_drilldown"] = {"laureate_count": tsumm.count("Prize share: 1/3"), "fleming_birth_year": int(fb), "florey_birth_year": int(flb), "chain_birth_year": int(chb), "laureates_oldest_first": sorted(l3, key=l3.get), "birth_year_spread": max(l3.values()) - min(l3.values()), "prize_share_each": "1/3"}
    quotes["L3_nobel_medicine_1945_drilldown"] = [quote(tsumm, "Prize share: 1/3"), f"birth years {fb}/{flb}/{chb}"]

    upg = "https://www.postgresql.org/docs/8.4/datatype-datetime.html"
    ucv = "https://www.first.org/cvss/v3.1/specification-document"
    pg_rows = postgres_datetime_rows(upg)
    vals = list(cvss_attack_vector(ucv))
    payloads["L4_postgres_first_table_audit"] = {"postgres_selected_type_count": len(pg_rows), "postgres_selected_storage_total_bytes": sum(r[0] for r in pg_rows.values()), "postgres_high_value_year_difference": pg_rows["date"][1] - pg_rows["timestamp without time zone"][1], "cvss_selected_value_count": len(vals), "cvss_weight_sum": round(sum(vals), 2), "cvss_max_min_spread": round(max(vals) - min(vals), 2), "larger_selected_row_set": "CVSS attack vector" if len(vals) > len(pg_rows) else "PostgreSQL date/time types", "selected_row_count_difference": abs(len(vals) - len(pg_rows))}
    quotes["L4_postgres_first_table_audit"] = [f"Table 8-9 rows {pg_rows}", quote(text(ucv), "Attack Vector / Modified Attack Vector", 10)]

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

    fd_urls = {"XDG Base Directory 0.7": "https://specifications.freedesktop.org/basedir/0.7/", "WM 1.5": "https://specifications.freedesktop.org/wm/1.5/", "Desktop Entry 1.1": "https://specifications.freedesktop.org/desktop-entry/1.1/", "Desktop Menu 1.1": "https://specifications.freedesktop.org/menu/1.1/", "Desktop Entry 1.4": "https://specifications.freedesktop.org/desktop-entry/1.4/"}
    fraw = {label: freedesktop_pub(url) for label, url in fd_urls.items()}
    fdates = {label: parse_date_any(s) for label, s in fraw.items()}
    order = sorted(fdates, key=fdates.get)
    tm = text(fd_urls["Desktop Menu 1.1"])
    dom_h = m1(r"Havoc Pennington\s*<[^>@]+@([^>\s]+)", tm, "Havoc domain")
    dom_f = m1(r"Francois Gouget\s*<[^>@]+@([^>\s]+)", tm, "Francois domain")
    payloads["L6_freedesktop_versioned_spec_audit"] = {"ordered_specifications": order, "oldest_publication_year": min(fdates.values()).year, "newest_publication_year": max(fdates.values()).year, "publication_span_days": (max(fdates.values()) - min(fdates.values())).days, "menu_havoc_pennington_domain": dom_h, "menu_francois_gouget_domain": dom_f, "menu_domains_differ": dom_h != dom_f}
    quotes["L6_freedesktop_versioned_spec_audit"] = [f"dates {fraw}; domains {dom_h}/{dom_f}"]

    return payloads, quotes, drift


def robots_check(suite: dict) -> None:
    """Fail-closed robots check for every live_evidence URL, before any task fetch."""
    for t in suite["tasks"]:
        for url in t["live_evidence"]["urls"]:
            robots_allow(url)


def main() -> int:
    suite = json.loads(SUITE_PATH.read_text(encoding="utf-8"))
    started = datetime.now(timezone.utc).isoformat(timespec="seconds")
    failures: list[str] = []
    try:
        robots_check(suite)
        payloads, quotes, drift = verify_tasks(suite)
        alias_drift, alias_notes = verify_aliases(suite)
    except AssertionError as exc:
        print("GROUND TRUTH VERIFICATION FAILED")
        print(f"fail-closed: {exc}")
        return 1
    failures.extend(drift)
    failures.extend(alias_drift)
    for task in suite["tasks"]:
        tid = task["id"]
        payload = payloads.get(tid)
        if payload is None:
            failures.append(f"{tid}: no payload produced")
            continue
        if set(payload) != set(task.get("checks") or {}):
            failures.append(f"{tid}: live payload keys {sorted(payload)} != check keys {sorted(task.get('checks') or {})}")
        for field, specd in (task.get("checks") or {}).items():
            ok, msg = grader._check_field(payload.get(field), specd)
            if not ok:
                failures.append(f"{tid}.{field}: {msg}; live={payload.get(field)!r}")
        if task.get("checks"):
            failures.extend(f"{tid}: held-out layer rejects the live payload: {e}" for e in heldout_grader.field_format_errors(task, payload))
    if failures:
        print("GROUND TRUTH VERIFICATION FAILED")
        print("\n".join(failures))
        return 1
    print(f"PASS compass_heldout_v1 live verification at {started}")
    print(f"{len(suite['tasks'])}/{len(suite['tasks'])} task ground truths match (locked field checks and held-out layer format checks); M1 and M5 drift fingerprints match pre-registration")
    print(f"accepted URL aliases carry the canonical evidence ({sum(len(v) for t in suite['tasks'] for v in (t['live_evidence'].get('equivalent_urls') or {}).values())} aliases):")
    for note in alias_notes:
        print(f"  {note}")
    print(f"robots.txt fail-closed check on {len(robots_log)} origins:")
    for origin, note in sorted(robots_log.items()):
        print(f"  {origin}: {note}; every fetched task path allowed")
    for task in suite["tasks"]:
        q = " || ".join(quotes.get(task["id"], []))[:300]
        print(f"{task['id']}: {q}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
