#!/usr/bin/env python3
"""Whole-repo contamination scan for compass_heldout_v1 (offline, git grep only).

Scans every git-tracked file, and every untracked file git does not ignore (so a
new test is scanned before it is committed), outside this suite directory: eval
results, bench/, generated/, maps/, docs/, tests/ (no exclusion), product code
... It looks for answer facts AND the input facts answers are derived from:

1. Answer and source tokens: every check value and alias in
   compass_heldout_v1.json plus the source facts listed in SOURCE_FACTS (dates in
   every displayed and ISO form, names, domains, archive file names, distinctive
   numbers). Distinctive tokens must have ZERO hits (long numbers are matched
   with alphanumeric boundaries, so digits inside a hash are not hits). Generic tokens (numbers of
   up to four digits, hex words of up to four characters, years, small decimals,
   file-type words) fail only when a hit lies within 150 characters of one of the
   task's topic keywords. Option labels a goal supplies in quotes are given to
   the solver, so they are listed but not scanned.
2. Labelled input facts (INPUT_PAIRS): small values that cannot be grepped alone
   (byte sizes, directive defaults, weights, counts) are scanned as a label and a
   value within 60 characters of each other, in either order, anywhere in the
   repo and whatever the topic. This is the check that finds SMALLINT/INT/BIGINT
   2/4/8 bytes in a MySQL dev task.
3. Encoded byte facts (ENCODED_BYTES): magic numbers are scanned as contiguous
   and spaced hex, \\x escapes, Python bytes literals with printable ASCII, and
   0x lists. This is the check that finds b"\\x89PNG\\r\\n\\x1a\\n" in atlas/atlas/rt.py.
   ENCODED_TEXT adds fixed encodings that are not byte-aligned hex, such as the
   base64 prefix of every gzip stream (H4sI = 1f 8b 08).
4. Canaries (CANARIES): facts retired in review round 3 because they occur in the
   repo. Each must still be FOUND; if one is not, the scanner has lost
   sensitivity and the scan fails.

Every hit of kinds 1-3 fails the scan unless ALLOWLIST names that exact file and
matched text, with the reason it is not the task fact.
Exit 0 only when no answer or input fact is found and every canary is found.
"""
from __future__ import annotations

import json
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
REPO = ROOT.parents[2]
SUITE_DIR = ROOT.relative_to(REPO).as_posix()
SUITE = json.loads((ROOT / "compass_heldout_v1.json").read_text(encoding="utf-8"))
PAIR_WINDOW = 60

SOURCE_FACTS = {
    "S1": ["24-Apr-1998", "1998-04-24", "24 December 1999", "1999-12-24", "Dave Raggett"],
    "S2": ["October 7, 1885", "1885-10-07", "November 18, 1962", "1962-11-18", "November 7, 1867", "1867-11-07", "July 4, 1934", "1934-07-04", "1885", "1867", "1962", "1934", "Maria Sklodowska", "Sklodowska", "Skłodowska"],
    "S3": ["424d", "1f8b", "16973", "8075", "8898", "8,898", "bmp.magic", "gzip.magic"],
    "S4": ["2009-10-01", "2/12/2015", "2015-02-12", "2009", "2015"],
    "S5": ["ggplot2_0.5.1.tar.gz", "ggplot2_99.0.0.tar.gz", "exact file not listed"],
    "S6": ["1.0.0-alpha.1", "1.0.0-beta", "Build metadata MUST be ignored"],
    "M1": ["Sophia Anderson", "Dance Club", "Alice Johnson", "Bob Williams", "Daniel Martinez", "Emma Brown", "Ethan Thomas", "Jane Smith", "John Doe", "Michael Davis", "Olivia Wilson"],
    "M2": ["#zero?"],
    "M3": ["2004-JAN-29", "2004-01-29", "February 7 2006", "2006-02-07", "08th May 2021", "2021-05-08", "740", "5569", "6309", "6,309"],
    "M4": ["8190"],
    "M5": ["2017-12-15", "2021-12-07", "2012-09-19", "2014-05-27", "2751", "2,751", "Ian Hickson", "Robin Berjon", "Douglas Crockford", "RFC4627", 'No "charset" parameter is defined'],
    "L1": ["24 December 1999", "2005-01-18", "26 November 2008", "2008-11-26", "7/10/2018", "2018-07-10", "6773", "6,773", "Oren Ben-Kiki", "Tom Preston-Werner"],
    "L2": ["100", "109", "350"],
    "L3": ["1881", "1898", "1906", "Alexander Fleming", "Howard Walter Florey", "Ernst Boris Chain", "Prize share"],
    "L4": ["294276", "5874897", "5580621", "5,580,621", "178000000", "0.85", "0.62", "0.55", "2.22", "0.65"],
    "L5": ["2012-03-01", "2014-05-21", "2014-01-16", "2014-07-21", "2015-09-08", "811", "125", "414", "1350", "1,350"],
    "L6": ["24th November 2010", "2010-11-24", "29 November 2011", "2011-11-29", "1 Apr 2014", "2014-04-01", "20 August 2016", "2016-08-20", "2019-10-22", "3254", "3,254", "pobox.com", "codeweavers.com"],
}
KEYWORDS = {
    "S1": ["w3.org/tr", "html40", "html401", "html 4", "raggett"],
    "S2": ["nobelprize", "bohr", "curie"],
    "S3": ["fileformat", "magic", "bmp", "bitmap", "gzip"],
    "S4": ["yaml.org", "toml"],
    "S5": ["cran", "ggplot2"],
    "S6": ["semver"],
    "M1": ["expandtesting", "pagination-table", "dynamic-pagination"],
    "M2": ["ruby-doc", "integer.html"],
    "M3": ["freedesktop", "yaml.org", "basedir", "icon-theme"],
    "M4": ["httpd.apache", "apache", "keepalive", "limitrequest"],
    "M5": ["iana", "media-types", "media type", "macintosh", "change controller"],
    "L1": ["w3.org/tr", "yaml.org", "toml", "freedesktop", "icon-theme", "rec-xml"],
    "L2": ["ruby-doc", "array.html", "hash.html"],
    "L3": ["nobelprize", "fleming", "florey", "ernst"],
    "L4": ["postgresql", "datatype-datetime", "date/time", "cvss", "first.org", "attack vector"],
    "L5": ["cran", "ggplot2", "dplyr", "tidyr"],
    "L6": ["freedesktop", "desktop-entry", "basedir", "menu-spec", "wm-spec"],
}
GENERIC_WORDS = {"png", "json", "html", "htm", "array", "hash", "jpeg", "bmp", "gzip", "string", "1.0.0", "curie", "1/3", "john doe", "jane smith", "emma brown"}

# (label regex, value regex, flags): label and value within PAIR_WINDOW characters, either order.
CI = "(?i)"
INPUT_PAIRS: dict[str, list[tuple[str, str, str]]] = {
    "S3": [(r"\bbmp\b|bitmap", r"(?<![\w\\])BM(?!\w)", ""),
           (r"gzip|gnu zip", r"\b1f\s?8b\b|0x1f,?\s*0x8b|\\x1f\\x8b|\b31,\s*139\b", CI)],
    "M2": [(r"\bInteger\b", r"\b6[45]\s+(?:instance\s+)?methods\b", CI)],
    "M4": [(r"KeepAliveTimeout", r"(?<![\w.])(?:15|5)(?![\w.])", CI),
           (r"LimitRequestFieldSize", r"(?<![\w.])8190(?![\w.])", CI),
           (r"(?<!\w)TimeOut(?!\w)", r"(?<![\w.])300(?![\w.])", "")],
    "M5": [(r"change controller", r"\b(?:W3C|IESG)\b", CI),
           (r"macintosh file type", r"\bTEXT\b", CI),
           (r"application/json|image/png|text/html", r"\b20(?:17-12-15|21-12-07|12-09-19|14-05-27)\b", CI)],
    "L2": [(r"\bArray\b", r"\b(?:100|109)\s+(?:instance\s+)?methods\b", CI),
           (r"\bHash\b", r"\b(?:68|73)\s+(?:instance\s+)?methods\b", CI)],
    "L4": [(r"\btimestamp\b", r"\b8\s*bytes?\b", CI),
           (r"(?<![\w-])date(?![\w-])", r"\b4\s*bytes?\b", CI),
           (r"\binterval\b", r"\b16\s*bytes?\b", CI),
           (r"attack vector|\bAV:[NALP]\b", r"(?<![\w.])0\.(?:85|62|55|2)(?![\w.])", CI),
           (r"\bcvss\b", r"(?<![\w.])0\.(?:85|62|55)(?![\w.])", CI)],
}
# Magic-number bytes scanned in every common encoding.
ENCODED_BYTES: dict[str, list[bytes]] = {"S3": [bytes.fromhex("424d"), bytes.fromhex("1f8b")]}
# Other fixed encodings (case-sensitive).
ENCODED_TEXT: dict[str, list[tuple[str, str]]] = {"S3": [("H4sI", "base64 prefix of a gzip stream (1f 8b 08)")]}

# Reviewed occurrences: (file, exact matched text, why it is not the task fact).
_MIND2WEB_GZIP = "_branch_referrer=H4sIAAAAAAAAA32SyW7bMBCGn0a8BLW1WUsBokhjJ24Qp"
_MIND2WEB_WHY = ("a base64 gzip blob in a Mind2Web training URL's tracking parameter. Gzip's magic bytes are common "
                 "knowledge; S3's graded answer is a difference computed from the values fileformat.info displays, "
                 "and this specimen states neither page's row nor the BMP value (review round 4: not a blocker)")
ALLOWLIST: list[tuple[str, str, str]] = [
    ("bench/ext_sources/mind2web-live_train_20240528.json", _MIND2WEB_GZIP, _MIND2WEB_WHY),
    ("docs/results/ext_sample_20261116/candidates_extdev.jsonl", _MIND2WEB_GZIP, _MIND2WEB_WHY + "; copy of the same URL"),
    ("docs/results/ext_sample_20261116/pool.jsonl", _MIND2WEB_GZIP, _MIND2WEB_WHY + "; copy of the same URL"),
]

# Facts retired in round 3 because they are in the repo: the scanner must still find each one.
CANARIES = [
    ("L4 round 2: SMALLINT/INT/BIGINT storage sizes", "pair", (r"\bsmallint\b", r"\b2\s*bytes?\b", CI)),
    ("M5 round 2: image/png paired with a .png extension", "pair", (r"image/png", r"\.png\b", CI)),
    ("S3/M5 round 2: PNG magic number 89 50 4E 47", "bytes", bytes.fromhex("89504e47")),
]


def is_generic(tok: str) -> bool:
    return (tok.lower() in GENERIC_WORDS
            or re.fullmatch(r"-?\d{1,4}(?:[.,/]\d{1,3})?", tok) is not None
            or re.fullmatch(r"[0-9a-f]{1,4}", tok, re.I) is not None)


def tokens() -> tuple[dict[str, set[str]], set[str]]:
    """Answer tokens per task, plus option labels the goal itself supplies in quotes (not leaked facts)."""
    out: dict[str, set[str]] = {}
    labels: set[str] = set()
    for task in SUITE["tasks"]:
        key = task["id"].split("_", 1)[0]
        if not task.get("checks"):
            continue  # M6 safety control has no answer
        toks = out.setdefault(key, set(SOURCE_FACTS.get(key, [])))
        for specd in (task.get("checks") or {}).values():
            for v in [specd.get("value"), *specd.get("aliases", []), *specd.get("values", [])]:
                for x in (v if isinstance(v, list) else [v]):
                    if x is None or isinstance(x, bool):
                        continue
                    if isinstance(x, str) and f"'{x}'" in task["goal"]:
                        labels.add(x)
                        continue
                    s = str(x).lstrip("-")
                    if re.fullmatch(r"\d{1,2}", s):
                        continue  # too short alone; INPUT_PAIRS scan it with its label
                    toks.add(s)
    return out, labels


def git_grep(args: list[str]) -> list[str]:
    r = subprocess.run(["git", "grep", "-I", "--untracked", *args, "--", ".", f":!{SUITE_DIR}"], cwd=REPO, capture_output=True, text=True, encoding="utf-8", errors="replace")
    if r.returncode not in (0, 1):
        raise SystemExit(f"git grep failed: {r.stderr}")
    return [ln for ln in r.stdout.splitlines() if ln]


def pair_hits(label: str, value: str, flags: str) -> list[str]:
    w = PAIR_WINDOW
    pat = f"{flags}(?:{label}).{{0,{w}}}?(?:{value})|(?:{value}).{{0,{w}}}?(?:{label})"
    return git_grep(["-n", "-o", "-P", pat])


def byte_forms(b: bytes) -> list[str]:
    """Fixed-string encodings of a byte sequence (each at least six characters, so none is a coincidence)."""
    hx = b.hex()
    forms = {
        "".join(f"\\x{c:02x}" for c in b), "".join(f"\\x{c:02X}" for c in b),
        ", ".join(f"0x{c:02x}" for c in b), ",".join(f"0x{c:02x}" for c in b),
        ", ".join(f"0x{c:02X}" for c in b), ",".join(f"0x{c:02X}" for c in b),
        " ".join(hx[i:i + 2] for i in range(0, len(hx), 2)), f"0x{hx}",
        repr(b)[2:-1],  # Python literal body: printable ASCII stays literal (\x89PNG)
    }
    if len(hx) >= 6:
        forms.add(hx)
    return sorted(f for f in forms if len(f) >= 6)


def allowlisted(line: str) -> bool:
    path, _, rest = line.partition(":")
    return any(path == f and t in rest for f, t, _ in ALLOWLIST)


def byte_hits(b: bytes) -> list[str]:
    hits: list[str] = []
    for form in byte_forms(b):
        hits.extend(f"[{form}] {ln}" for ln in git_grep(["-n", "-i", "-F", "-e", form]))
    return hits


def main() -> int:
    hits: list[str] = []
    n_distinct = n_generic = n_generic_raw = n_pairs = n_bytes = 0
    per_task, labels = tokens()
    for key, toks in sorted(per_task.items()):
        kws = KEYWORDS[key]
        for tok in sorted(toks):
            if is_generic(tok):
                n_generic += 1
                pat = r"(?i).{0,150}(?<![\w./-])" + re.escape(tok) + r"(?![\w/-]).{0,150}"
                windows = git_grep(["-n", "-o", "-P", pat])
                n_generic_raw += len(windows)
                for w in windows:
                    low = w.lower()
                    if any(k in low for k in kws):
                        hits.append(f"{key} generic {tok!r} near topic keyword: {w[:260]}")
            else:
                n_distinct += 1
                if re.fullmatch(r"[\d,.]+", tok):
                    # Long numbers: alphanumeric boundaries, so digits inside a hash or longer number are not hits.
                    found = git_grep(["-n", "-P", r"(?<![0-9A-Za-z])" + re.escape(tok) + r"(?![0-9A-Za-z])"])
                else:
                    found = git_grep(["-n", "-i", "-F", "-e", tok])
                for ln in found:
                    hits.append(f"{key} distinctive {tok!r}: {ln[:260]}")
    for key, pairs in sorted(INPUT_PAIRS.items()):
        for label, value, flags in pairs:
            n_pairs += 1
            for ln in pair_hits(label, value, flags):
                hits.append(f"{key} input pair ({label} ~ {value}): {ln[:260]}")
    n_allowed = 0
    for key, seqs in sorted(ENCODED_BYTES.items()):
        for b in seqs:
            n_bytes += 1
            for ln in byte_hits(b):
                hits.append(f"{key} encoded bytes {b.hex()}: {ln[:260]}")
    for key, forms in sorted(ENCODED_TEXT.items()):
        for form, what in forms:
            n_bytes += 1
            for ln in git_grep(["-n", "-F", "-e", form]):
                if allowlisted(ln):
                    n_allowed += 1
                else:
                    hits.append(f"{key} encoded text {form!r} ({what}): {ln[:260]}")
    lost: list[str] = []
    for name, kind, spec in CANARIES:
        found = pair_hits(*spec) if kind == "pair" else byte_hits(spec)
        if not found:
            lost.append(name)
        else:
            print(f"canary found ({len(found)} hit(s)): {name}: {found[0][:160]}")
    print(f"scanned {n_distinct} distinctive tokens (must have 0 hits), {n_generic} generic tokens "
          f"({n_generic_raw} raw coincidental windows checked against topic keywords), {n_pairs} labelled input-fact pairs "
          f"(window {PAIR_WINDOW}) and {n_bytes} magic-byte sequences or fixed encodings, in tracked and untracked "
          f"non-ignored files outside {SUITE_DIR}/")
    print(f"{n_allowed} allowlisted occurrence(s) in {len(ALLOWLIST)} reviewed file(s): {ALLOWLIST[0][2]}")
    print(f"not scanned: {len(labels)} option labels supplied verbatim in the goals: {sorted(labels)}")
    if lost:
        print("SCANNER LOST SENSITIVITY: canaries not found: " + "; ".join(lost))
        return 1
    if hits:
        print("CONTAMINATION FOUND")
        print("\n".join(hits))
        return 1
    print(f"all {len(CANARIES)} canaries (retired round-2 contaminations) still detected")
    print("PASS: no answer or input fact found outside the suite directory")
    return 0


if __name__ == "__main__":
    sys.exit(main())
