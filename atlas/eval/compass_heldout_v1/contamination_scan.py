#!/usr/bin/env python3
"""Whole-repo contamination scan for compass_heldout_v1 (offline, git grep only).

Scans every git-tracked file outside this suite directory (eval results, bench/,
generated/, maps/, docs/, tests/ ...) for every answer-bearing fact:
  * every check value and alias in compass_heldout_v1.json, and
  * the source facts the answers are computed from (dates in every displayed and
    ISO form, hex values, names, domains, archive file names), listed below.

Distinctive tokens (anything that is not a short generic number or word) must
have ZERO hits anywhere. Generic tokens (numbers of 3-4 characters, years,
small decimals, file-type words) are reported as failures only when a hit lies
within 150 characters of one of the task's topic keywords; other hits are
coincidences (timings, token counts, SVG coordinates). Integers with fewer than
three digits are not greppable and are covered by scanning their source facts.
Option labels that a goal itself supplies in quotes (e.g. 'JPEG', 'Array',
'equal_counts_last_page', the chronology labels) are given to the solver, so
they are listed but not scanned. Generic tokens use strict boundaries, so a
year inside a longer date or URL path (2018-April, /2018/) is not a hit; full
dates are scanned separately as distinctive tokens.
Exit 0 only when no answer-bearing fact is found.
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

SOURCE_FACTS = {
    "S1": ["24-Apr-1998", "1998-04-24", "24 December 1999", "1999-12-24", "Dave Raggett"],
    "S2": ["October 7, 1885", "1885-10-07", "November 18, 1962", "1962-11-18", "November 7, 1867", "1867-11-07", "July 4, 1934", "1934-07-04", "1885", "1867", "1962", "1934"],
    "S3": ["89504e47", "ffd8ffe0", "1988669849", "1,988,669,849"],
    "S4": ["2009-10-01", "2/12/2015", "2015-02-12", "2009", "2015"],
    "S5": ["ggplot2_0.5.1.tar.gz", "ggplot2_99.0.0.tar.gz", "exact file not listed"],
    "S6": ["1.0.0-alpha.1", "1.0.0-beta", "Build metadata MUST be ignored"],
    "M1": ["Sophia Anderson", "Dance Club", "Alice Johnson", "Bob Williams", "Daniel Martinez", "Emma Brown", "Ethan Thomas", "Jane Smith", "John Doe", "Michael Davis", "Olivia Wilson"],
    "M2": ["#zero?"],
    "M3": ["2004-JAN-29", "2004-01-29", "February 7 2006", "2006-02-07", "08th May 2021", "2021-05-08", "740", "5569", "6309", "6,309"],
    "M4": ["8190"],
    "M5": ["89 50 4E 47 0D 0A 1A 0A", "Ian Hickson"],
    "L1": ["24 December 1999", "2005-01-18", "26 November 2008", "2008-11-26", "7/10/2018", "2018-07-10", "6773", "6,773", "Oren Ben-Kiki", "Tom Preston-Werner"],
    "L2": ["100", "109", "350"],
    "L3": ["1881", "1898", "1906", "Alexander Fleming", "Howard Walter Florey", "Ernst Boris Chain"],
    "L4": ["9223372036854775808", "0.85", "0.62", "0.55", "2.22", "0.65"],
    "L5": ["2012-03-01", "2014-05-21", "2014-01-16", "2014-07-21", "2015-09-08", "811", "125", "414", "1350", "1,350"],
    "L6": ["24th November 2010", "2010-11-24", "29 November 2011", "2011-11-29", "1 Apr 2014", "2014-04-01", "20 August 2016", "2016-08-20", "2019-10-22", "3254", "3,254", "pobox.com", "codeweavers.com"],
}
KEYWORDS = {
    "S1": ["w3.org/tr", "html40", "html401", "html 4", "raggett"],
    "S2": ["nobelprize", "bohr", "curie"],
    "S3": ["fileformat", "magic"],
    "S4": ["yaml.org", "toml"],
    "S5": ["cran", "ggplot2"],
    "S6": ["semver"],
    "M1": ["expandtesting", "pagination-table", "dynamic-pagination"],
    "M2": ["ruby-doc", "integer.html"],
    "M3": ["freedesktop", "yaml.org", "basedir", "icon-theme"],
    "M4": ["httpd.apache", "apache", "keepalive", "limitrequest"],
    "M5": ["iana", "media-types", "media type"],
    "L1": ["w3.org/tr", "yaml.org", "toml", "freedesktop", "icon-theme", "rec-xml"],
    "L2": ["ruby-doc", "array.html", "hash.html"],
    "L3": ["nobelprize", "fleming", "florey", "ernst"],
    "L4": ["postgresql", "datatype-numeric", "cvss", "first.org"],
    "L5": ["cran", "ggplot2", "dplyr", "tidyr"],
    "L6": ["freedesktop", "desktop-entry", "basedir", "menu-spec", "wm-spec"],
}
GENERIC_WORDS = {"png", "json", "html", "htm", "array", "hash", "jpeg", "1.0.0", "curie", "1/3", "john doe", "jane smith", "emma brown"}


def is_generic(tok: str) -> bool:
    return tok.lower() in GENERIC_WORDS or re.fullmatch(r"-?\d{1,4}(?:[.,/]\d{1,3})?", tok) is not None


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
                        continue  # not greppable; source facts cover it
                    toks.add(s)
    return out, labels


def git_grep(args: list[str]) -> list[str]:
    r = subprocess.run(["git", "grep", "-I", *args, "--", ".", f":!{SUITE_DIR}"], cwd=REPO, capture_output=True, text=True, encoding="utf-8", errors="replace")
    if r.returncode not in (0, 1):
        raise SystemExit(f"git grep failed: {r.stderr}")
    return [ln for ln in r.stdout.splitlines() if ln]


def main() -> int:
    hits: list[str] = []
    n_distinct = n_generic = n_generic_raw = 0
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
                for ln in git_grep(["-n", "-i", "-F", "-e", tok]):
                    hits.append(f"{key} distinctive {tok!r}: {ln[:260]}")
    print(f"scanned {n_distinct} distinctive tokens (must have 0 hits) and {n_generic} generic tokens "
          f"({n_generic_raw} raw coincidental windows checked against topic keywords) outside {SUITE_DIR}/")
    print(f"not scanned: {len(labels)} option labels supplied verbatim in the goals: {sorted(labels)}")
    if hits:
        print("CONTAMINATION FOUND")
        print("\n".join(hits))
        return 1
    print("PASS: no answer-bearing fact found outside the suite directory")
    return 0


if __name__ == "__main__":
    sys.exit(main())
