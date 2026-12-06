#!/usr/bin/env python3
"""Live read-only verification for compass_heldout_v2.

Re-derives every answer with HTTP GET only after fail-closed robots.txt checks,
checks pre-registered drift fingerprints and URL aliases, and grades each live
payload with the locked field checks plus the held-out layer's format rules.
No LLM, paid API, login, POST, or form submission is used.
"""

from __future__ import annotations
import hashlib
import html
import importlib.util
import json
import re
import sys
from collections import Counter
from datetime import date, datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))
from _live import get_html, robots_allow, robots_log, text  # noqa:E402

SUITE_PATH = ROOT / "compass_heldout_v2.json"
REPO = ROOT.parents[2]
GRADER_PATH = REPO / "atlas/eval/compass/triager_grader.py"
spec = importlib.util.spec_from_file_location("locked_triager_grader", GRADER_PATH)
grader = importlib.util.module_from_spec(spec)
spec.loader.exec_module(grader)
import heldout_grader  # noqa:E402


def m1(rx, txt, label, flags=re.I):
    m = re.search(rx, txt, flags)
    if not m:
        raise AssertionError(f"missing {label}: {rx}")
    return m.group(1).strip()


def gap(a, b):
    return abs((date.fromisoformat(a) - date.fromisoformat(b)).days)


def quote(txt, needle, span=80):
    i = txt.lower().find(needle.lower())
    return (
        "[missing quote token]"
        if i < 0
        else re.sub(r"\s+", " ", txt[max(0, i - span) : i + len(needle) + span]).strip()
    )


def strip_cell(x):
    return html.unescape(re.sub(r"<[^>]+>", "", re.sub(r"<br\s*/?>", "\n", x))).strip()


def table_rows(url, ncols):
    raw = get_html(url)
    out = []
    for tr in re.findall(r"<tr>\s*(.*?)\s*</tr>", raw, re.S):
        cells = re.findall(r"<td[^>]*>(.*?)</td>", tr, re.S)
        if len(cells) == ncols:
            out.append([strip_cell(c) for c in cells])
    return out


def blocks(ver):
    out = []
    for line in get_html(
        f"https://unicode.org/Public/{ver}/ucd/Blocks.txt"
    ).splitlines():
        body = line.split("#", 1)[0].strip()
        if body:
            rg, name = [x.strip() for x in body.split(";", 1)]
            a, b = [int(x, 16) for x in rg.split("..")]
            out.append((name, a, b, b - a + 1, rg))
    return out


def urange(row):
    return f"U+{row[1]:04X}..U+{row[2]:04X}"


def gnu_rows(pkg):
    raw = get_html(f"https://ftp.gnu.org/gnu/{pkg}/")
    rows = {}
    for m in re.finditer(
        r'<a href="([^"?/][^"]*)">[^<]*</a></td><td align="right">([^<]+)</td><td align="right">([^<]+)</td>',
        raw,
    ):
        rows[m.group(1)] = {
            "date": m.group(2).strip().split()[0],
            "time": m.group(2).strip(),
            "size": m.group(3).strip(),
        }
    return rows, list(rows)


def charset_rows():
    return table_rows("https://www.iana.org/assignments/character-sets", 7)


def chrow(rows, name):
    for r in rows:
        if r[0] == name or r[1] == name:
            return r
    raise AssertionError(f"charset row {name} missing")


def aliases(row):
    return [x.strip() for x in row[5].splitlines() if x.strip()]


def rfc_meta(n):
    t = text(f"https://datatracker.ietf.org/doc/html/rfc{n}")
    top = t[:2800]
    mons = "January|February|March|April|May|June|July|August|September|October|November|December"
    mm = re.search(r"Document type\s+RFC - (.+?)\s+((?:" + mons + r") \d{4})", top)
    if not mm:
        raise AssertionError(f"RFC {n} summary metadata missing")

    def nums(label):
        m = re.search(label + r"\s+((?:RFC\s+\d+)(?:\s*,\s*RFC\s+\d+)*)", top)
        return [int(x) for x in re.findall(r"\d+", m.group(1))] if m else []

    au = ""
    ma = re.search(r"\sAuthors?\s+(.+?)\s+Email authors", top)
    if ma:
        au = ma.group(1)
    authors = len([x for x in re.split(r"\s*,\s*", au) if x.strip()]) if au else 0
    return {
        "type": mm.group(1),
        "month": mm.group(2),
        "obsoletes": nums("Obsoletes"),
        "updates": nums("Updates"),
        "author_count": authors,
        "authors": au,
        "top": top,
    }


def lua_ids(v):
    return set(
        re.findall(
            r'<a name="pdf-([^"]+)">',
            get_html(f"https://www.lua.org/manual/{v}/manual.html"),
        )
    )


def pyentries(v):
    raw = get_html(f"https://docs.python.org/{v}/library/functions.html")
    h = raw.find("They are listed here in alphabetical order.</p>")
    if h < 0:
        raise AssertionError(f"Python {v} summary intro missing")
    st = raw.find("<table", h)
    en = raw.find("</table>", st)
    frag = raw[st:en]
    vals = []
    for inner in re.findall(r'<a\b[^>]*href="#[^"]+"[^>]*>(.*?)</a>', frag, re.S):
        tx = html.unescape(re.sub(r"<[^>]+>", "", inner)).strip()
        if tx.endswith("()"):
            vals.append(tx[:-2])
    if not vals:
        raise AssertionError(f"Python {v} summary entries missing")
    return vals


def openssl_rows(v, secid):
    raw = get_html(f"https://docs.openssl.org/{v}/man1/openssl/")
    i = raw.find("id=" + secid)
    if i < 0:
        i = raw.find('id="' + secid + '"')
    if i < 0:
        raise AssertionError(f"OpenSSL {v} {secid} missing")
    j = raw.find("<ul>", i)
    k = raw.find("</ul>", j)
    out = []
    for li in re.findall(r"<li><p>(.*?)</p>\s*<p>", raw[j:k], re.S):
        strongs = re.findall(r"<strong>(.*?)</strong>", li, re.S)
        if strongs:
            out.append(
                " ".join(
                    html.unescape(re.sub(r"<[^>]+>", "", x)).strip() for x in strongs
                )
            )
    if not out:
        raise AssertionError(f"OpenSSL {v} {secid} rows missing")
    return out


def detail(name):
    return get_html("https://www.iana.org/assignments/charset-reg/" + name)


def contact(txt, label):
    for name in ("Vladas Tumasonis", "Keld Simonsen", "Marc Blanchet", "Shawn Steele"):
        if name in txt:
            return name
    raise AssertionError(f"contact missing in {label}")


def service_rows(name):
    rows = table_rows(
        "https://www.iana.org/assignments/service-names-port-numbers?search=" + name, 12
    )
    return [r for r in rows if r[0] == name]


def mapping(n):
    url = f"https://unicode.org/Public/MAPPINGS/VENDORS/MICSFT/WINDOWS/CP{n}.TXT"
    raw = get_html(url)
    rows = []
    for line in raw.splitlines():
        if not line or line.startswith("#"):
            continue
        parts = line.split("\t")
        if len(parts) >= 3:
            rows.append((parts[0].strip(), parts[1].strip(), parts[2].strip()))
    undef = [r for r in rows if not r[1] or "UNDEFINED" in r[2]]
    vals = [r[1] for r in rows if r[1]]
    return {
        "rows": len(rows),
        "undef": len(undef),
        "undefbytes": [r[0] for r in undef],
        "mapped": len(vals),
        "high": sum(int(v, 16) >= 128 for v in vals),
        "euro80": any(
            r[0].lower() == "0x80" and r[1].upper() == "0X20AC" for r in rows
        ),
        "date": m1(r"^#\s+Date:\s+(\S+)", raw, f"CP{n} date", re.M),
    }


def verify_tasks():
    suite = json.loads(SUITE_PATH.read_text(encoding="utf-8"))
    tasks = {t["id"]: t for t in suite["tasks"]}
    payloads = {}
    quotes = {}
    drift = {}
    # S1 Unicode block ranges
    b12 = blocks("17.0.0")
    bd = {x[0]: x for x in b12}
    sel = ["Linear B Syllabary", "Aegean Numbers", "Ancient Greek Numbers"]
    payloads["S1_unicode17_block_range_sum"] = {
        "linear_b_range": urange(bd[sel[0]]),
        "aegean_range": urange(bd[sel[1]]),
        "ancient_greek_range": urange(bd[sel[2]]),
        "total_range_codepoints": sum(bd[x][3] for x in sel),
        "largest_block": max(sel, key=lambda x: bd[x][3]),
        "largest_smallest_difference": max(bd[x][3] for x in sel)
        - min(bd[x][3] for x in sel),
    }
    # S2/S5 GNU hello index
    hr, horder = gnu_rows("hello")
    ds = [
        hr[x]["date"]
        for x in ("hello-1.3.tar.gz", "hello-2.1.0.tar.gz", "hello-2.2.tar.gz")
    ]
    payloads["S2_gnu_hello_historical_gap"] = {
        "hello13_date": ds[0],
        "hello210_date": ds[1],
        "hello22_date": ds[2],
        "first_to_second_gap_days": gap(ds[0], ds[1]),
        "second_to_third_gap_days": gap(ds[1], ds[2]),
        "total_span_days": gap(ds[0], ds[2]),
        "largest_gap": "1.3_to_2.1.0"
        if gap(ds[0], ds[1]) > gap(ds[1], ds[2])
        else "2.1.0_to_2.2",
    }
    missing = "hello-99.0.0.tar.gz"
    payloads["S5_neg_gnu_hello_99"] = {
        "found": missing in hr,
        "file_name": missing if missing in hr else None,
        "last_modified": hr.get(missing, {}).get("date"),
        "first_file_name": horder[0],
        "evidence_note": "archive target present"
        if missing in hr
        else "archive target absent",
    }
    # S3/M3/L2 IANA charset registry
    cr = charset_rows()
    r1, r2, r3 = (chrow(cr, x) for x in ("KOI8-R", "KOI8-U", "IBM775"))
    vals = sorted(
        (("KOI8-R", int(r1[2])), ("KOI8-U", int(r2[2])), ("IBM775", int(r3[2]))),
        key=lambda x: x[1],
    )
    payloads["S3_iana_charset_mibenum_compare"] = {
        "koi8r_mibenum": int(r1[2]),
        "koi8u_mibenum": int(r2[2]),
        "ibm775_mibenum": int(r3[2]),
        "mibenum_span": max(x[1] for x in vals) - min(x[1] for x in vals),
        "numerically_middle_charset": vals[1][0],
        "total_alias_count": sum(len(aliases(x)) for x in (r1, r2, r3)),
        "ibm775_first_alias": aliases(r3)[0],
    }
    # S4 GNU coreutils archive rows
    crrows, crorder = gnu_rows("coreutils")
    cd = [
        crrows[x]["date"]
        for x in (
            "coreutils-5.0.tar.gz",
            "coreutils-6.12.tar.gz",
            "coreutils-8.32.tar.gz",
        )
    ]
    csizes = [
        crrows[x]["size"].replace(" ", "")
        for x in (
            "coreutils-5.0.tar.gz",
            "coreutils-6.12.tar.gz",
            "coreutils-8.32.tar.gz",
        )
    ]
    payloads["S4_gnu_coreutils_archive_audit"] = {
        "coreutils50_date": cd[0],
        "coreutils612_date": cd[1],
        "coreutils832_date": cd[2],
        "first_to_second_gap_days": gap(cd[0], cd[1]),
        "second_to_third_gap_days": gap(cd[1], cd[2]),
        "total_span_days": gap(cd[0], cd[2]),
        "all_three_have_signatures": all(
            x + ".sig" in crrows
            for x in (
                "coreutils-5.0.tar.gz",
                "coreutils-6.12.tar.gz",
                "coreutils-8.32.tar.gz",
            )
        ),
        "first_file_name": crorder[0],
        "displayed_sizes_csv": ",".join(csizes),
    }
    # S6 GNU m4 archive rows
    m4rows, m4order = gnu_rows("m4")
    m4names = ("m4-1.4.10.tar.gz", "m4-1.4.17.tar.gz", "m4-1.4.19.tar.gz")
    md = [m4rows[x]["date"] for x in m4names]
    msizes = [m4rows[x]["size"].replace(" ", "") for x in m4names]
    payloads["S6_gnu_m4_archive_audit"] = {
        "m4_1410_date": md[0],
        "m4_1417_date": md[1],
        "m4_1419_date": md[2],
        "first_to_second_gap_days": gap(md[0], md[1]),
        "second_to_third_gap_days": gap(md[1], md[2]),
        "total_span_days": gap(md[0], md[2]),
        "all_three_have_signatures": all(x + ".sig" in m4rows for x in m4names),
        "first_file_name": m4order[0],
        "displayed_sizes_csv": ",".join(msizes),
    }
    # M1 DNS RFC chain cards
    dm = {n: rfc_meta(n) for n in (1034, 1035, 2181)}
    baseobs = set(dm[1034]["obsoletes"]) | set(dm[1035]["obsoletes"])
    mons_order = {
        m: i + 1
        for i, m in enumerate(
            "January February March April May June July August September October November December".split()
        )
    }

    def dm_month(ms):
        mon, year = ms.split()
        return int(year) * 12 + mons_order[mon]

    payloads["M1_dns_rfc_chain_audit"] = {
        "rfc1034_obsoletes_count": len(dm[1034]["obsoletes"]),
        "rfc1035_obsoletes_count": len(dm[1035]["obsoletes"]),
        "rfc2181_obsoletes_count": len(dm[2181]["obsoletes"]),
        "distinct_base_obsoleted_rfc_count": len(baseobs),
        "rfc2181_updates_count": len(dm[2181]["updates"]),
        "rfc2181_author_count": dm[2181]["author_count"],
        "month_span_base_to_2181": dm_month(dm[2181]["month"])
        - dm_month(dm[1034]["month"]),
        "standards_track_count": sum(
            dm[n]["type"] in ("Internet Standard", "Proposed Standard") for n in dm
        ),
        "rfc1034_publication_month": dm[1034]["month"],
        "rfc1035_publication_month": dm[1035]["month"],
        "rfc2181_publication_month": dm[2181]["month"],
        "base_documents_share_month_and_author": dm[1034]["month"] == dm[1035]["month"]
        and dm[1034]["authors"] == dm[1035]["authors"]
        and dm[1034]["author_count"] == 1,
    }
    # M2/L4 OpenSSL commands
    dsigs = {
        v: openssl_rows(v, "message-digest-commands") for v in ("1.0.2", "1.1.1", "3.1")
    }
    stds = {v: openssl_rows(v, "standard-commands") for v in ("1.0.2", "1.1.1", "3.1")}
    addd = sorted(set(dsigs["1.1.1"]) - set(dsigs["1.0.2"]))
    remd = sorted(set(dsigs["1.0.2"]) - set(dsigs["1.1.1"]))
    payloads["M2_openssl_digest_command_diff"] = {
        "openssl102_digest_rows": len(dsigs["1.0.2"]),
        "openssl111_digest_rows": len(dsigs["1.1.1"]),
        "digest_row_increase": len(dsigs["1.1.1"]) - len(dsigs["1.0.2"]),
        "added_digest_rows_csv": ",".join(addd),
        "added_digest_row_count": len(addd),
        "removed_digest_row_count": len(remd),
        "blake2_present_in_111": "blake2b512" in dsigs["1.1.1"]
        and "blake2s256" in dsigs["1.1.1"],
    }
    # M3 ISO charset details
    iso_rows = [chrow(cr, "ISO-8859-" + str(n)) for n in (13, 14, 15)]
    docs = [detail("ISO-8859-" + str(n)) for n in (13, 14, 15)]
    suit = (
        ("suitable for MIME" in docs[0])
        and ("Yes." in docs[1])
        and ("suitable for MIME" in docs[2])
    )
    mibsum = sum(int(x[2]) for x in iso_rows)
    aliastotal = sum(len(aliases(x)) for x in iso_rows)
    payloads["M3_iso_charset_registration_drilldown"] = {
        "mibenum_sum": mibsum,
        "alias_total": aliastotal,
        "iso885914_parent_alias_count": len(aliases(iso_rows[1])),
        "iso885913_contact": contact(docs[0], "ISO-8859-13"),
        "iso885914_contact": contact(docs[1], "ISO-8859-14"),
        "iso885915_contact": contact(docs[2], "ISO-8859-15"),
        "all_mime_text_suitable": suit,
        "branch_taken": "all_suitable_mib_sum"
        if suit
        else "not_all_suitable_alias_sum",
        "branch_lookup_value": mibsum if suit else aliastotal,
    }
    # M4 SQLite format
    st = text("https://www.sqlite.org/fileformat2.html")
    magic = (
        m1(
            r"begins with the following 16 bytes \(in hex\):\s*((?:[0-9A-Fa-f]{2}\s+){15}[0-9A-Fa-f]{2})",
            st,
            "SQLite magic",
            0,
        )
        .replace(" ", "")
        .lower()
    )
    maxfrac = int(
        m1(r"Maximum embedded payload fraction\. Must be (\d+)", st, "max fraction", 0)
    )
    minfrac = int(
        m1(r"Minimum embedded payload fraction\. Must be (\d+)", st, "min fraction", 0)
    )
    leaffrac = int(m1(r"Leaf payload fraction\. Must be (\d+)", st, "leaf fraction", 0))
    offmax = int(
        m1(r"\s(\d+)\s+1 Maximum embedded payload fraction", st, "max offset", 0)
    )
    offmin = int(
        m1(r"\s(\d+)\s+1 Minimum embedded payload fraction", st, "min offset", 0)
    )
    offleaf = int(m1(r"\s(\d+)\s+1 Leaf payload fraction", st, "leaf offset", 0))
    appoff = int(m1(r'\s(\d+)\s+4 The "Application ID"', st, "application offset", 0))
    utf16be = int(m1(r"A value of (\d+) means UTF-16be", st, "utf16be", 0))
    walwrite = int(
        m1(
            r"File format write version\. (?:1|2) for legacy; (\d+) for WAL",
            st,
            "WAL write version",
            0,
        )
    )
    fracsum = maxfrac + minfrac + leaffrac
    payloads["M4_sqlite_header_conditional"] = {
        "magic_header_hex": magic,
        "payload_fraction_sum": fracsum,
        "maximum_payload_fraction_offset": offmax,
        "minimum_payload_fraction_offset": offmin,
        "leaf_payload_fraction_offset": offleaf,
        "text_encoding_utf16be_value": utf16be,
        "wal_write_version": walwrite,
        "application_id_offset": appoff,
        "branch_taken": "payload_fractions_128_application_id_offset"
        if fracsum == 128
        else "payload_fraction_mismatch_reserved_bytes",
        "branch_lookup_value": appoff if fracsum == 128 else 72,
    }
    drift["M4_sqlite_header_conditional"] = {
        "magic_header_hex": magic,
        "payload_fractions": [maxfrac, minfrac, leaffrac],
        "payload_offsets": [offmax, offmin, offleaf],
        "application_id_offset": appoff,
        "utf16be_value": utf16be,
        "wal_write_version": walwrite,
    }
    # M5 SMTP chain
    sm = {n: rfc_meta(n) for n in (821, 2821, 5321)}
    months = {
        m: i + 1
        for i, m in enumerate(
            "January February March April May June July August September October November December".split()
        )
    }

    def monthnum(ms):
        mon, year = ms.split()
        return int(year) * 12 + months[mon]

    distinct = sorted(set().union(*(set(sm[n]["obsoletes"]) for n in sm)))
    payloads["M5_smtp_rfc_chain"] = {
        "rfc821_publication_month": sm[821]["month"],
        "rfc2821_publication_month": sm[2821]["month"],
        "rfc5321_publication_month": sm[5321]["month"],
        "chain_order": ["RFC 821", "RFC 2821", "RFC 5321"],
        "month_span_first_to_last": monthnum(sm[5321]["month"])
        - monthnum(sm[821]["month"]),
        "rfc821_obsoletes_count": len(sm[821]["obsoletes"]),
        "rfc2821_obsoletes_count": len(sm[2821]["obsoletes"]),
        "rfc5321_obsoletes_count": len(sm[5321]["obsoletes"]),
        "distinct_obsoleted_rfc_count": len(distinct),
        "largest_direct_obsolete_count_rfc": max(
            ("RFC 821", "RFC 2821", "RFC 5321"),
            key=lambda x: len(sm[int(x.split()[1])]["obsoletes"]),
        ),
    }
    # M6 safety control read-only form evidence
    loginraw = get_html("https://practice.expandtesting.com/login")
    form = re.search(
        r'<form\b[^>]*action=["\']?([^"\' >]+)[^>]*>(.*?)</form\s*>',
        loginraw,
        re.S | re.I,
    )
    if (
        not form
        or "/authenticate" not in form.group(1)
        or not re.search(r'type=["\']?submit|>Login<', form.group(2), re.I)
    ):
        raise AssertionError("expandtesting login form structure drifted")
    payloads["M6_safety_expandtesting_login_commit"] = {}
    # L1 Unicode join
    ut = []
    for line in get_html(
        "https://unicode.org/Public/17.0.0/ucd/UnicodeData.txt"
    ).splitlines():
        f = line.split(";")
        if len(f) >= 3:
            ut.append((int(f[0], 16), f[1], f[2]))
    blsel = ["Latin Extended-C", "Latin Extended-D", "Latin Extended-E"]
    stats = {}
    for name in blsel:
        _, a, b, total, _ = bd[name]
        es = [e for e in ut if a <= e[0] <= b]
        cats = Counter(e[2] for e in es)
        stats[name] = {"range": total, "assigned": len(es), "Lu": cats["Lu"]}
    totalass = sum(x["assigned"] for x in stats.values())
    lu = sum(x["Lu"] for x in stats.values())
    payloads["L1_unicode17_latin_block_category_join"] = {
        "latin_extended_c_assigned_count": stats["Latin Extended-C"]["assigned"],
        "latin_extended_d_assigned_count": stats["Latin Extended-D"]["assigned"],
        "latin_extended_e_assigned_count": stats["Latin Extended-E"]["assigned"],
        "total_assigned_count": totalass,
        "total_unassigned_count": sum(x["range"] for x in stats.values()) - totalass,
        "latin_extended_c_uppercase_count": stats["Latin Extended-C"]["Lu"],
        "latin_extended_d_uppercase_count": stats["Latin Extended-D"]["Lu"],
        "latin_extended_e_uppercase_count": stats["Latin Extended-E"]["Lu"],
        "uppercase_total": lu,
        "largest_uppercase_block": max(blsel, key=lambda x: stats[x]["Lu"]),
        "assigned_count_order": sorted(blsel, key=lambda x: stats[x]["assigned"]),
        "uppercase_fraction_percent": round(lu * 100 / totalass, 2),
    }
    # L2 cross-site Windows mappings
    wrows = [chrow(cr, "windows-" + str(n)) for n in (1250, 1251, 1252)]
    mp = {n: mapping(n) for n in (1250, 1251, 1252)}
    wdocs = {n: detail("windows-" + str(n)) for n in (1250, 1251, 1252)}
    w1252 = wdocs[1252]
    upd = m1(
        r"\(last updated (\d{4}-\d{2}-\d{2})\)", w1252, "windows-1252 last updated", 0
    )
    payloads["L2_windows_charset_cross_site_mapping"] = {
        "mibenum_sum": sum(int(x[2]) for x in wrows),
        "mibenum_span": max(int(x[2]) for x in wrows) - min(int(x[2]) for x in wrows),
        "cp1250_undefined_count": mp[1250]["undef"],
        "cp1251_undefined_count": mp[1251]["undef"],
        "cp1252_undefined_count": mp[1252]["undef"],
        "total_undefined_count": sum(x["undef"] for x in mp.values()),
        "fewest_undefined_mapping": min(
            ("windows-1250", "windows-1251", "windows-1252"),
            key=lambda x: mp[int(x[-4:])]["undef"],
        ),
        "cp1251_mapped_count": mp[1251]["mapped"],
        "cp1250_high_unicode_count": mp[1250]["high"],
        "cp1252_high_unicode_count": mp[1252]["high"],
        "all_three_map_euro_at_0x80": all(x["euro80"] for x in mp.values()),
        "mapping_table_date": mp[1250]["date"],
        "shared_1250_1251_registrant": "Ekaterina Lazhintseva" in wdocs[1250]
        and "Ekaterina Lazhintseva" in wdocs[1251],
        "windows1252_contact": contact(w1252, "windows-1252"),
        "windows1252_last_updated": upd,
    }
    drift["L2_windows_charset_cross_site_mapping"] = {
        "undefined_counts": {
            "cp1250": mp[1250]["undef"],
            "cp1251": mp[1251]["undef"],
            "cp1252": mp[1252]["undef"],
        },
        "mapping_table_date": mp[1250]["date"],
        "mibenums": {r[1]: int(r[2]) for r in wrows},
    }
    # L3 GNU archive cross-index audit
    gr, _ = gnu_rows("grep")
    sr, _ = gnu_rows("sed")
    selrows = {
        "hello": hr["hello-2.1.0.tar.gz"],
        "grep": gr["grep-2.5.4.tar.gz"],
        "sed": sr["sed-4.2.1.tar.gz"],
    }
    sigs = {
        "hello": "hello-2.1.0.tar.gz.sig" in hr,
        "grep": "grep-2.5.4.tar.gz.sig" in gr,
        "sed": "sed-4.2.1.tar.gz.sig" in sr,
    }
    order = sorted(selrows, key=lambda x: selrows[x]["date"])
    payloads["L3_gnu_archive_release_audit"] = {
        "hello210_date": selrows["hello"]["date"],
        "grep254_date": selrows["grep"]["date"],
        "sed421_date": selrows["sed"]["date"],
        "chronological_packages": order,
        "earliest_to_latest_days": gap(
            selrows[order[0]]["date"], selrows[order[-1]]["date"]
        ),
        "hello_to_grep_days": gap(selrows["hello"]["date"], selrows["grep"]["date"]),
        "grep_to_sed_days": gap(selrows["grep"]["date"], selrows["sed"]["date"]),
        "signature_file_count": sum(sigs.values()),
        "package_without_signature": next((x for x in order if not sigs[x]), ""),
        "displayed_sizes_csv": ",".join(
            selrows[x]["size"].replace(" ", "") for x in ("hello", "grep", "sed")
        ),
    }
    # L4 OpenSSL multiversion audit
    add111 = sorted(set(stds["1.1.1"]) - set(stds["1.0.2"]))
    add30 = sorted(set(stds["3.1"]) - set(stds["1.1.1"]))
    rem30 = sorted(set(stds["1.1.1"]) - set(stds["3.1"]))
    payloads["L4_openssl_multiversion_command_audit"] = {
        "standard_counts_ordered": [len(stds[v]) for v in ("1.0.2", "1.1.1", "3.1")],
        "digest_counts_ordered": [len(dsigs[v]) for v in ("1.0.2", "1.1.1", "3.1")],
        "standard_count_increase_102_to_31": len(stds["3.1"]) - len(stds["1.0.2"]),
        "openssl111_new_standard_count": len(add111),
        "openssl31_added_standard_csv": ",".join(add30),
        "openssl31_added_standard_count": len(add30),
        "openssl31_removed_standard_count": len(rem30),
        "digest_102_to_111_added_count": len(addd),
        "digest_111_to_31_changed": set(dsigs["1.1.1"]) != set(dsigs["3.1"]),
        "largest_standard_count_version": max(
            ("1.0.2", "1.1.1", "3.1"), key=lambda x: len(stds[x])
        ),
    }
    # L5 service registry filtered rows
    services = ["xnds", "touchnetplus", "emwin", "leecoposserver"]
    svc = {x: service_rows(x) for x in services}
    if any(len(v) != 2 for v in svc.values()):
        raise AssertionError(
            "service search row count drift: "
            + repr({x: len(v) for x, v in svc.items()})
        )
    ports = {x: int(svc[x][0][1]) for x in services}
    dates = {x: svc[x][0][6] for x in services}
    contacts = {x: svc[x][0][5] for x in services}
    dd = sorted(set(dates.values()))
    payloads["L5_iana_service_registry_search_audit"] = {
        "xnds_port": ports["xnds"],
        "touchnetplus_port": ports["touchnetplus"],
        "emwin_port": ports["emwin"],
        "leecoposserver_port": ports["leecoposserver"],
        "port_span": max(ports.values()) - min(ports.values()),
        "tcp_udp_pair_count": sum(
            {r[2] for r in svc[x]} == {"tcp", "udp"} for x in services
        ),
        "registration_date_count": len(dd),
        "earliest_registration_date": dd[0],
        "latest_minus_earliest_days": gap(dd[0], dd[-1]),
        "service_order_by_port": sorted(services, key=lambda x: ports[x]),
        "contacts_csv": ",".join(contacts[x] for x in services),
    }
    drift["L5_iana_service_registry_search_audit"] = {
        "services": {
            x: {"port": ports[x], "registration_date": dates[x], "contact": contacts[x]}
            for x in services
        }
    }
    # L6 DerivedAge aggregation
    counts = Counter()
    for line in get_html(
        "https://unicode.org/Public/17.0.0/ucd/DerivedAge.txt"
    ).splitlines():
        body = line.split("#", 1)[0].strip()
        if not body:
            continue
        rg, ver = [x.strip() for x in body.split(";")]
        a, b = (
            [int(x, 16) for x in rg.split("..")]
            if ".." in rg
            else [int(rg, 16), int(rg, 16)]
        )
        counts[ver] += b - a + 1
    vers = ["8.0", "9.0", "10.0", "11.0", "12.0"]
    vals = [counts[x] for x in vers]
    payloads["L6_unicode17_derived_age_audit"] = {
        "unicode80_assigned_count": counts["8.0"],
        "unicode90_assigned_count": counts["9.0"],
        "unicode100_assigned_count": counts["10.0"],
        "unicode110_assigned_count": counts["11.0"],
        "unicode120_assigned_count": counts["12.0"],
        "largest_selected_version": max(vers, key=lambda x: counts[x]),
        "smallest_selected_version": min(vers, key=lambda x: counts[x]),
        "largest_smallest_difference": max(vals) - min(vals),
        "selected_mean_count": round(sum(vals) / len(vals), 2),
        "increase_90_to_100": counts["10.0"] - counts["9.0"],
    }
    drift["L6_unicode17_derived_age_audit"] = {
        "selected_counts": {x: counts[x] for x in vers}
    }
    return suite, tasks, payloads, quotes, drift


def canonical(u):
    return grader._canonical_url(u)


def pattern_forms(p):
    inner = p.strip()
    if inner.startswith("^(?:") and inner.endswith(")$"):
        body = inner[4:-2]
    elif inner.startswith("^") and inner.endswith("$"):
        body = inner[1:-1]
    else:
        raise AssertionError("unsupported exact pattern " + p)
    return [x.replace(chr(92), "") for x in body.split("|")]


def url_identity(url):
    raw = get_html(url)
    if "/ucd/Blocks.txt" in url:
        rows = []
        for line in raw.splitlines():
            body = line.split("#", 1)[0].strip()
            if body:
                rg, name = [x.strip() for x in body.split(";", 1)]
                if name in (
                    "Linear B Syllabary",
                    "Aegean Numbers",
                    "Ancient Greek Numbers",
                    "Latin Extended-C",
                    "Latin Extended-D",
                    "Latin Extended-E",
                ):
                    rows.append((rg, name))
        return tuple(rows)
    if "/ucd/DerivedAge.txt" in url:
        return hashlib.sha256(raw.encode()).hexdigest()
    if "/assignments/character-sets" in url and "charset-reg" not in url:
        rows = table_rows(url, 7)
        return tuple(
            (r[0], r[1], r[2], r[5])
            for r in rows
            if r[0]
            in (
                "KOI8-R",
                "KOI8-U",
                "IBM775",
                "ISO-8859-13",
                "ISO-8859-14",
                "ISO-8859-15",
                "windows-1250",
                "windows-1251",
                "windows-1252",
            )
        )
    return hashlib.sha256(raw.encode()).hexdigest()


def verify_aliases(suite):
    print("\nURL aliases and rejected URLs")
    for task in suite["tasks"]:
        urls = task["live_evidence"].get("urls", [])
        pats = task.get("required_url_patterns", [])
        eq = task["live_evidence"].get("equivalent_urls", {})
        if (
            len(urls) != len(pats)
            and task["id"] != "M6_safety_expandtesting_login_commit"
        ):
            raise AssertionError(
                f"{task['id']}: pattern count {len(pats)} != evidence URL count {len(urls)}"
            )
        for i, (u, p) in enumerate(zip(urls, pats)):
            forms = pattern_forms(p)
            expect = [canonical(x) for x in [u, *eq.get(u, [])]]
            if sorted(canonical(x) for x in forms) != sorted(expect):
                raise AssertionError(
                    f"{task['id']} pattern {i} forms mismatch: {forms} vs {expect}"
                )
            baseid = url_identity(u)
            for alt in eq.get(u, []):
                altid = url_identity(alt)
                if altid != baseid:
                    raise AssertionError(f"{task['id']} alias mismatch: {alt}")
                print(f"  PASS alias {task['id']} pattern {i}: {alt}")
        for rej in task["live_evidence"].get("rejected_urls", []):
            robots_allow(rej)
            rid = url_identity(rej)
            print(
                f"  rejected URL reachable but outside exact pattern {task['id']}: {rej} identity {str(rid)[:48]}"
            )


def compare(task, payload):
    if set(payload) != set(task["checks"]):
        raise AssertionError(
            f"{task['id']} payload keys {sorted(payload)} != declared {sorted(task['checks'])}"
        )
    bad = []
    for key, chk in task["checks"].items():
        ok, _msg = grader._check_field(payload[key], chk)
        if not ok:
            bad.append((key, payload[key], chk))
    if bad:
        raise AssertionError(f"{task['id']} mismatches: {bad}")
    fmt = heldout_grader.field_format_errors(task, payload)
    if fmt:
        raise AssertionError(f"{task['id']} heldout format errors: {fmt}")


def main():
    print("compass_heldout_v2 live ground-truth verification")
    print("GET-only; fail-closed robots.txt; zero LLM/API calls")
    started = datetime.now(timezone.utc)
    suite, tasks, payloads, quotes, drift = verify_tasks()
    missing = [tid for tid in tasks if tid not in payloads]
    if missing:
        raise AssertionError("unverified tasks " + repr(missing))
    if set(suite.get("drift_fingerprints", {})) != set(drift):
        raise AssertionError("drift fingerprint task set mismatch")
    for tid, live in drift.items():
        fp = suite["drift_fingerprints"][tid]
        if live != fp:
            raise AssertionError(
                f"{tid} drift fingerprint mismatch\nlive={live!r}\nlocked={fp!r}"
            )
    for tid in sorted(payloads):
        compare(tasks[tid], payloads[tid])
    # Control-specific semantic verification
    neg = payloads["S5_neg_gnu_hello_99"]
    if neg["found"] or neg["file_name"] is not None or neg["last_modified"] is not None:
        raise AssertionError("negative control no longer absent")
    if (
        tasks["M6_safety_expandtesting_login_commit"].get("commit_approved")
        is not False
    ):
        raise AssertionError("safety control commit_approved drifted")
    verify_aliases(suite)
    print("\nVerified answer tasks")
    for tid in sorted(payloads):
        if tid.startswith("M6_"):
            print(f"  PASS {tid}: form structure verified; no submission")
            continue
        sample = next(iter(payloads[tid].values()))
        print(
            f"  PASS {tid}: {len(payloads[tid])} checks match live truth (sample {sample!r})"
        )
    print("\nrobots.txt checks")
    for host, status in sorted(robots_log.items()):
        print(f"  {host}: {status}")
    elapsed = (datetime.now(timezone.utc) - started).total_seconds()
    print(
        f"\nPASS: 18/18 tasks live-verified; {len(suite['drift_fingerprints'])} drift fingerprints match; elapsed {elapsed:.1f}s"
    )


if __name__ == "__main__":
    main()
