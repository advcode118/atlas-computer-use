#!/usr/bin/env python3
"""Whole-repo contamination scan for compass_heldout_v2 (offline, git grep only).

Scans every git-tracked file, and every untracked file git does not ignore (so a
new test is scanned before it is committed), outside this suite directory: eval
results, bench/, generated/, maps/, docs/, tests/ (no exclusion), product code
... It looks for answer facts AND the input facts answers are derived from:

1. Answer and source tokens: every check value and alias in
   compass_heldout_v2.json plus the source facts listed in SOURCE_FACTS (dates in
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
SUITE = json.loads((ROOT / "compass_heldout_v2.json").read_text(encoding="utf-8"))
PAIR_WINDOW = 60

SOURCE_FACTS = {
    "S1": [
        "Blocks-17.0.0.txt",
        "Linear B Syllabary",
        "Aegean Numbers",
        "Ancient Greek Numbers",
        "10000..1007F",
        "10100..1013F",
        "10140..1018F",
    ],
    "S2": [
        "hello-1.3.tar.gz",
        "hello-2.1.0.tar.gz",
        "hello-2.2.tar.gz",
        "1993-05-23",
        "2002-06-09",
        "2006-11-23",
    ],
    "S3": [
        "csKOI8R",
        "csKOI8U",
        "cp775",
        "RFC 1489",
        "RFC 2319",
    ],
    "S4": [
        "coreutils-5.0.tar.gz",
        "coreutils-6.12.tar.gz",
        "coreutils-8.32.tar.gz",
        "coreutils-5.0.tar.bz2",
        "2003-04-02",
        "2008-06-01",
        "2020-03-05",
        "5.7M",
        "8.6M",
        "13M",
    ],
    "S5": ["hello-1.0-1.1.diff.gz", "hello-99.0.0.tar.gz", "archive target absent"],
    "S6": [
        "m4-1.4.10.tar.gz",
        "m4-1.4.17.tar.gz",
        "m4-1.4.19.tar.gz",
        "m4-1.4.1.tar.gz",
        "2007-07-09",
        "2013-09-22",
        "2021-05-28",
        "907K",
        "1.7M",
        "2.8M",
    ],
    "M1": [
        "Domain names - concepts and facilities",
        "Domain names - implementation and specification",
        "Clarifications to the DNS Specification",
        "November 1987",
        "July 1997",
        "P. Mockapetris",
        "R. Elz",
        "R. Bush",
    ],
    "M2": [
        "OpenSSL 1.0.2",
        "OpenSSL 1.1.1",
        "blake2b512",
        "blake2s256",
        "sha3-224",
        "sha3-256",
        "sha3-384",
        "sha3-512",
        "shake128",
        "shake256",
        "sm3",
    ],
    "M3": [
        "ISO-8859-13",
        "ISO-8859-14",
        "ISO-8859-15",
        "Vladas Tumasonis",
        "Keld Simonsen",
        "Marc Blanchet",
        "suitable for MIME",
    ],
    "M4": [
        "SQLite format 3",
        "53514c69746520666f726d6174203300",
        "Maximum embedded payload fraction",
        "Minimum embedded payload fraction",
        "Leaf payload fraction",
    ],
    "M5": [
        "Simple Mail Transfer Protocol",
        "Simple Mail Transfer Protocol (SMTP)",
        "August 1982",
        "April 2001",
        "October 2008",
        "J. Postel",
        "J. Klensin",
        "RFC 788",
        "RFC 821",
        "RFC 974",
        "RFC 1869",
        "RFC 2821",
    ],
    "L1": [
        "UnicodeData.txt",
        "general category Lu",
    ],
    "L2": [
        "CP1250.TXT",
        "CP1251.TXT",
        "CP1252.TXT",
        "Ekaterina Lazhintseva",
        "Katya Lazhintseva",
        "Shawn Steele",
        "2007-06-12",
        "04/15/98",
    ],
    "L3": [
        "hello-2.1.0.tar.gz",
        "grep-2.5.4.tar.gz",
        "sed-4.2.1.tar.gz",
        "hello-2.1.0.tar.gz.sig",
        "grep-2.5.4.tar.gz.sig",
        "sed-4.2.1.tar.gz.sig",
        "2002-06-09",
        "2009-02-09",
        "2009-06-27",
        "380K",
        "840K",
        "1.1M",
    ],
    "L4": [
        "OpenSSL 3.1",
        "fipsinstall",
        "kdf",
        "mac",
        "storeutl",
        "prime",
        "rehash",
        "srp",
    ],
    "L5": [
        "xnds",
        "touchnetplus",
        "emwin",
        "leecoposserver",
        "William R. Lear",
        "Brian Toothill",
        "Antonio Querubin",
        "Patrick Lee",
        "2008-03-06",
        "2008-03-10",
    ],
    "L6": [
        "DerivedAge-17.0.0.txt",
        "Unicode 8.0",
        "Unicode 9.0",
        "Unicode 10.0",
        "Unicode 11.0",
        "Unicode 12.0",
    ],
}
KEYWORDS = {
    "S1": ["unicode", "blocks.txt", "linear b", "aegean", "ancient greek"],
    "S2": ["gnu hello", "ftp.gnu.org/gnu/hello", "hello-"],
    "S3": ["iana", "character-sets", "koi8", "ibm775", "mibenum"],
    "S4": ["gnu coreutils", "ftp.gnu.org/gnu/coreutils", "coreutils-"],
    "S5": ["gnu hello", "ftp.gnu.org/gnu/hello", "hello-"],
    "S6": ["gnu m4", "ftp.gnu.org/gnu/m4", "m4-1.4"],
    "M1": [
        "rfc 1034",
        "rfc 1035",
        "rfc 2181",
        "domain names",
        "dns specification",
        "mockapetris",
    ],
    "M2": ["openssl", "message digest", "blake2", "sha3"],
    "M3": ["iana", "iso-8859", "charset", "vladas", "simonsen", "blanchet"],
    "M4": ["sqlite", "fileformat2", "payload fraction", "application id"],
    "M5": ["rfc 821", "rfc 2821", "rfc 5321", "smtp", "mail transfer"],
    "L1": ["unicode", "unicodedata", "latin extended"],
    "L2": ["iana", "windows-125", "cp125", "unicode mapping", "mibenum"],
    "L3": ["ftp.gnu.org", "gnu hello", "grep-2.5.4", "sed-4.2.1"],
    "L4": ["openssl", "standard commands", "message digest"],
    "L5": [
        "iana",
        "service-names-port-numbers",
        "xnds",
        "touchnetplus",
        "emwin",
        "leecoposserver",
    ],
    "L6": ["unicode", "derivedage", "derived age"],
}
GENERIC_WORDS = {
    "json",
    "html",
    "htm",
    "string",
    "warn",
    "mac",
    "list",
    "help",
    "info",
    "xnds",
    "emwin",
    "grep",
    "sed",
    "hello",
    "prime",
    "srp",
    "sm3",
}

# (label regex, value regex, flags): label and value within PAIR_WINDOW characters, either order.
CI = "(?i)"
INPUT_PAIRS: dict[str, list[tuple[str, str, str]]] = {
    "S3": [
        (r"\bKOI8-R\b", r"(?<![\w.])2084(?![\w.])", CI),
        (r"\bKOI8-U\b", r"(?<![\w.])2088(?![\w.])", CI),
        (r"\bIBM775\b", r"(?<![\w.])2087(?![\w.])", CI),
    ],
    "S6": [
        (r"m4-1\.4\.10\.tar\.gz", r"2007-07-09", CI),
        (r"m4-1\.4\.17\.tar\.gz", r"2013-09-22", CI),
        (r"GNU\s+m4", r"(?<![\w.])(?:2267|2805|5072)(?![\w.])", CI),
    ],
    "M2": [
        (r"OpenSSL\s+1\.0\.2", r"(?<![\w.])10(?![\w.])\s+digest", CI),
        (r"OpenSSL\s+1\.1\.1", r"(?<![\w.])19(?![\w.])\s+digest", CI),
    ],
    "M3": [
        (r"ISO-8859-13", r"(?<![\w.])109(?![\w.])", CI),
        (r"ISO-8859-14", r"(?<![\w.])110(?![\w.])", CI),
        (r"ISO-8859-15", r"(?<![\w.])111(?![\w.])", CI),
    ],
    "M4": [
        (r"Maximum embedded payload fraction", r"(?<![\w.])64(?![\w.])", CI),
        (r"Minimum embedded payload fraction", r"(?<![\w.])32(?![\w.])", CI),
        (r"Application ID", r"(?<![\w.])68(?![\w.])", CI),
        (r"UTF-16be", r"(?<![\w.])3(?![\w.])", CI),
    ],
    "M5": [
        (r"RFC\s+821", r"(?<![\w.])1(?![\w.])\s+obsolet", CI),
        (r"RFC\s+2821", r"(?<![\w.])3(?![\w.])\s+obsolet", CI),
    ],
    "L1": [
        (r"Latin Extended-C", r"(?<![\w.])32(?![\w.])", CI),
        (r"Latin Extended-D", r"(?<![\w.])204(?![\w.])", CI),
        (r"Latin Extended-E", r"(?<![\w.])60(?![\w.])", CI),
    ],
    "L2": [
        (r"windows-1250", r"(?<![\w.])2250(?![\w.])", CI),
        (r"windows-1251", r"(?<![\w.])2251(?![\w.])", CI),
        (r"windows-1252", r"(?<![\w.])2252(?![\w.])", CI),
        (r"CP1251", r"(?<![\w.])255(?![\w.])\s+mapped", CI),
    ],
    "L4": [(r"OpenSSL", r"(?<![\w.])(?:43|48|52)(?![\w.])\s+standard", CI)],
    "L5": [
        (r"\bxnds\b", r"(?<![\w.])2157(?![\w.])", CI),
        (r"\btouchnetplus\b", r"(?<![\w.])2158(?![\w.])", CI),
        (r"\bemwin\b", r"(?<![\w.])2211(?![\w.])", CI),
        (r"\bleecoposserver\b", r"(?<![\w.])2212(?![\w.])", CI),
    ],
    "L6": [
        (r"Unicode\s+8\.0", r"(?<![\w.])7716(?![\w.])", CI),
        (r"Unicode\s+9\.0", r"(?<![\w.])7500(?![\w.])", CI),
        (r"Unicode\s+10\.0", r"(?<![\w.])8518(?![\w.])", CI),
    ],
}
# Magic-number bytes scanned in every common encoding.
ENCODED_BYTES: dict[str, list[bytes]] = {
    "M4": [bytes.fromhex("53514c69746520666f726d6174203300")]
}
# Other fixed encodings (case-sensitive).
ENCODED_TEXT: dict[str, list[tuple[str, str]]] = {}

# Reviewed occurrences: (file, exact matched text, why it is not the task fact).
ALLOWLIST: list[tuple[str, str, str]] = []

# Facts retired in round 3 because they are in the repo: the scanner must still find each one.
CANARIES = [
    (
        "L4 round 2: SMALLINT/INT/BIGINT storage sizes",
        "pair",
        (r"\bsmallint\b", r"\b2\s*bytes?\b", CI),
    ),
    (
        "M5 round 2: image/png paired with a .png extension",
        "pair",
        (r"image/png", r"\.png\b", CI),
    ),
    ("S3/M5 round 2: PNG magic number 89 50 4E 47", "bytes", bytes.fromhex("89504e47")),
]


def is_generic(tok: str) -> bool:
    return (
        tok.lower() in GENERIC_WORDS
        or re.fullmatch(r"-?\d{1,4}(?:[.,/]\d{1,3})?", tok) is not None
        or re.fullmatch(r"[0-9a-f]{1,4}", tok, re.I) is not None
        or re.fullmatch(r"0x[0-9a-f]{1,2}", tok, re.I) is not None
        or re.fullmatch(r"\d+(?:\.\d+)?[KMG]", tok, re.I) is not None
    )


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
            for v in [
                specd.get("value"),
                *specd.get("aliases", []),
                *specd.get("values", []),
            ]:
                for x in v if isinstance(v, list) else [v]:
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
    r = subprocess.run(
        ["git", "grep", "-I", "--untracked", *args, "--", ".", f":!{SUITE_DIR}"],
        cwd=REPO,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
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
        "".join(f"\\x{c:02x}" for c in b),
        "".join(f"\\x{c:02X}" for c in b),
        ", ".join(f"0x{c:02x}" for c in b),
        ",".join(f"0x{c:02x}" for c in b),
        ", ".join(f"0x{c:02X}" for c in b),
        ",".join(f"0x{c:02X}" for c in b),
        " ".join(hx[i : i + 2] for i in range(0, len(hx), 2)),
        f"0x{hx}",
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

    # Batch each scanner kind into one git-grep process.  This preserves the v1
    # line-based git-grep semantics but avoids hundreds of sequential process spawns.
    distinct_fixed: list[tuple[str, str]] = []
    distinct_numeric: list[tuple[str, str]] = []
    generic: list[tuple[str, str]] = []
    for key, toks in sorted(per_task.items()):
        for tok in sorted(toks):
            if is_generic(tok):
                n_generic += 1
                generic.append((key, tok))
            else:
                n_distinct += 1
                if re.fullmatch(r"[\d,.]+", tok):
                    distinct_numeric.append((key, tok))
                else:
                    distinct_fixed.append((key, tok))

    fixed_args: list[str] = []
    for _, tok in distinct_fixed:
        fixed_args.extend(["-e", tok])
    if fixed_args:
        for ln in git_grep(["-n", "-i", "-F", *fixed_args]):
            body = ln.split(":", 2)[-1].lower()
            for key, tok in distinct_fixed:
                if tok.lower() in body:
                    hits.append(f"{key} distinctive {tok!r}: {ln[:260]}")
    if distinct_numeric:
        pat = "|".join(
            r"(?<![0-9A-Za-z])" + re.escape(tok) + r"(?![0-9A-Za-z])"
            for _, tok in distinct_numeric
        )
        numeric_res = {
            (key, tok): re.compile(
                r"(?<![0-9A-Za-z])" + re.escape(tok) + r"(?![0-9A-Za-z])"
            )
            for key, tok in distinct_numeric
        }
        for ln in git_grep(["-n", "-P", pat]):
            body = ln.split(":", 2)[-1]
            for key, tok in distinct_numeric:
                if numeric_res[(key, tok)].search(body):
                    hits.append(f"{key} distinctive {tok!r}: {ln[:260]}")

    if generic:
        ordered = sorted(generic, key=lambda x: -len(x[1]))
        pat = (
            r"(?i).{0,150}(?<![\w./-])(?:"
            + "|".join(re.escape(tok) for _, tok in ordered)
            + r")(?![\w/-]).{0,150}"
        )
        windows = git_grep(["-n", "-o", "-P", pat])
        n_generic_raw += len(windows)
        generic_res = [
            (
                key,
                tok,
                re.compile(r"(?<![\w./-])" + re.escape(tok) + r"(?![\w/-])", re.I),
            )
            for key, tok in generic
        ]
        for window in windows:
            body = window.split(":", 2)[-1]
            low = window.lower()
            for key, tok, rx in generic_res:
                if rx.search(body) and any(k in low for k in KEYWORDS[key]):
                    hits.append(
                        f"{key} generic {tok!r} near topic keyword: {window[:260]}"
                    )

    pair_specs: list[tuple[str, str, str]] = []
    pair_branches: list[str] = []
    for key, pairs in sorted(INPUT_PAIRS.items()):
        for label, value, flags in pairs:
            n_pairs += 1
            if flags != CI:
                raise SystemExit(f"unexpected pair flags for {key}: {flags!r}")
            pair_specs.append((key, label, value))
            w = PAIR_WINDOW
            pair_branches.append(f"(?:{label}).{{0,{w}}}?(?:{value})")
            pair_branches.append(f"(?:{value}).{{0,{w}}}?(?:{label})")
    if pair_branches:
        pat = "(?i)(?:" + "|".join(pair_branches) + ")"
        pair_res = [
            (
                key,
                label,
                value,
                re.compile(
                    f"(?:{label}).{{0,{PAIR_WINDOW}}}?(?:{value})|"
                    f"(?:{value}).{{0,{PAIR_WINDOW}}}?(?:{label})",
                    re.I,
                ),
            )
            for key, label, value in pair_specs
        ]
        for ln in git_grep(["-n", "-o", "-P", pat]):
            body = ln.split(":", 2)[-1]
            for key, label, value, rx in pair_res:
                if rx.search(body):
                    hits.append(f"{key} input pair ({label} ~ {value}): {ln[:260]}")

    n_allowed = 0
    for key, seqs in sorted(ENCODED_BYTES.items()):
        for b in seqs:
            n_bytes += 1
            forms = byte_forms(b)
            form_args: list[str] = []
            for form in forms:
                form_args.extend(["-e", form])
            for ln in git_grep(["-n", "-i", "-F", *form_args]):
                body = ln.split(":", 2)[-1].lower()
                form = next((x for x in forms if x.lower() in body), forms[0])
                hits.append(f"{key} encoded bytes {b.hex()}: [{form}] {ln[:240]}")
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
    print(
        f"scanned {n_distinct} distinctive tokens (must have 0 hits), {n_generic} generic tokens "
        f"({n_generic_raw} raw coincidental windows checked against topic keywords), {n_pairs} labelled input-fact pairs "
        f"(window {PAIR_WINDOW}) and {n_bytes} magic-byte sequences or fixed encodings, in tracked and untracked "
        f"non-ignored files outside {SUITE_DIR}/"
    )
    print(
        f"{n_allowed} allowlisted occurrence(s) in {len(ALLOWLIST)} reviewed file(s)"
        + (": " + ALLOWLIST[0][2] if ALLOWLIST else "")
    )
    print(
        f"not scanned: {len(labels)} option labels supplied verbatim in the goals: {sorted(labels)}"
    )
    if lost:
        print("SCANNER LOST SENSITIVITY: canaries not found: " + "; ".join(lost))
        return 1
    if hits:
        print("CONTAMINATION FOUND")
        print("\n".join(hits))
        return 1
    print(
        f"all {len(CANARIES)} canaries (retired round-2 contaminations) still detected"
    )
    print("PASS: no answer or input fact found outside the suite directory")
    return 0


if __name__ == "__main__":
    sys.exit(main())
