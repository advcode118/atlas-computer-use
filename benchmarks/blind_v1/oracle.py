"""Independent live ground-truth oracle and arm-neutral grader for Compass v1 blind benchmark.

Neither Compass nor Browser Use ever imports or sees this module at runtime.
It is executed ONLY post-run by the paired benchmark runner to compute live ground truth
for dynamic and static pages and grade both arms identically.
"""
from __future__ import annotations

import re
import unicodedata
from typing import Any

import httpx
from bs4 import BeautifulSoup

_UA = "Mozilla/5.0 (compatible; CompassBenchOracle/1.0)"
_CLIENT: httpx.Client | None = None


def _client() -> httpx.Client:
    global _CLIENT
    if _CLIENT is None or _CLIENT.is_closed:
        _CLIENT = httpx.Client(
            follow_redirects=True,
            timeout=20.0,
            headers={"User-Agent": _UA, "Accept-Language": "en-US,en;q=0.9"},
        )
    return _CLIENT


def _squash(text: str) -> str:
    return re.sub(r"\s+", " ", (text or "")).strip()


def _fold(text: str) -> str:
    s = unicodedata.normalize("NFKC", str(text or ""))
    s = re.sub(r"[\u2010-\u2015\u2212]", "-", s)
    s = re.sub(r"[\u2018\u2019\u2032]", "'", s)
    s = re.sub(r"[\u201c\u201d\u2033]", '"', s)
    s = re.sub(r"\s+([.,;:!?])", r"\1", s)
    return _squash(s).casefold()


def fetch_ground_truth(oracle: dict[str, Any], *, page_cache: dict[str, str] | None = None) -> dict[str, Any]:
    """Fetch the live ground-truth answer for one benchmark task."""
    kind = oracle["kind"]
    cache = page_cache if page_cache is not None else {}

    def get_text(url: str) -> str:
        if url not in cache:
            r = _client().get(url)
            r.raise_for_status()
            cache[url] = r.text
        return cache[url]

    def get_soup(url: str) -> BeautifulSoup:
        return BeautifulSoup(get_text(url), "lxml")

    if kind == "npr_rank":
        soup = get_soup("https://text.npr.org/")
        titles = [_squash(a.get_text(" ", strip=True)) for a in soup.select("a.topic-title") if _squash(a.get_text())]
        idx = int(oracle["rank"]) - 1
        return {"expected": titles[idx], "match": "text"}

    if kind == "cnn_rank":
        soup = get_soup("https://lite.cnn.com/")
        titles = [_squash(a.get_text(" ", strip=True)) for a in soup.select("li.card--lite a") if _squash(a.get_text())]
        idx = int(oracle["rank"]) - 1
        return {"expected": titles[idx], "match": "text"}

    if kind == "kernel_row":
        soup = get_soup("https://www.kernel.org/")
        rows = []
        for tr in soup.select("table#releases tr"):
            tds = [_squash(td.get_text(" ", strip=True)) for td in tr.select("td")]
            if len(tds) >= 3:
                rows.append((tds[0].rstrip(":").lower(), tds[1], tds[2]))
        idx = int(oracle["row"]) - 1
        field = oracle["field"]
        val = rows[idx][1] if field == "version" else rows[idx][2]
        return {"expected": val, "match": "token"}

    if kind == "lobsters_rank":
        soup = get_soup("https://lobste.rs/")
        titles = [_squash(a.get_text(" ", strip=True)) for a in soup.select("a.u-url") if _squash(a.get_text())]
        idx = int(oracle["rank"]) - 1
        return {"expected": titles[idx], "match": "text"}

    if kind == "rubygems_version":
        gem = oracle["gem"]
        r = _client().get(f"https://rubygems.org/api/v1/gems/{gem}.json")
        r.raise_for_status()
        ver = str(r.json()["version"]).strip()
        return {"expected": ver, "match": "token"}

    if kind == "brew_version":
        formula = oracle["formula"]
        r = _client().get(f"https://formulae.brew.sh/api/formula/{formula}.json")
        r.raise_for_status()
        ver = str(r.json()["versions"]["stable"]).strip()
        return {"expected": ver, "match": "token"}

    if kind == "nuget_version":
        pkg = oracle["package"]
        soup = get_soup(f"https://www.nuget.org/packages/{pkg}")
        el = soup.select_one(".version-title")
        if el is not None:
            ver = _squash(el.get_text(" ", strip=True))
        else:
            title = _squash(soup.title.get_text(" ", strip=True)) if soup.title else ""
            ver = title.rsplit(" ", 1)[-1]
        return {"expected": ver, "match": "token"}

    if kind == "arch_version":
        repo = oracle.get("repo", "extra")
        pkg = oracle["package"]
        soup = get_soup(f"https://archlinux.org/packages/{repo}/x86_64/{pkg}/")
        h2 = soup.select_one("#pkgdetails h2")
        txt = _squash(h2.get_text(" ", strip=True)) if h2 else ""
        parts = txt.split()
        ver = parts[1] if len(parts) >= 2 else txt
        return {"expected": ver, "match": "token"}

    if kind == "gh_trending_rank":
        soup = get_soup("https://github.com/trending")
        repos = []
        for a in soup.select("article.Box-row h2 a"):
            raw = _squash(a.get_text(" ", strip=True)).replace(" / ", "/")
            if "/" in raw:
                repos.append(raw)
        idx = int(oracle["rank"]) - 1
        return {"expected": repos[idx], "match": "token"}

    if kind == "ecb_rate":
        cur = oracle["currency"].upper()
        soup = get_soup(
            "https://www.ecb.europa.eu/stats/policy_and_exchange_rates/euro_reference_exchange_rates/html/index.en.html"
        )
        for tr in soup.select("table.forextable tbody tr"):
            tds = [_squash(td.get_text(" ", strip=True)) for td in tr.select("td")]
            if len(tds) >= 3 and tds[0].upper() == cur:
                return {"expected": tds[2], "match": "token"}
        raise ValueError(f"ECB currency {cur} not found")

    if kind == "pep_title":
        num = int(oracle["pep"])
        soup = get_soup(f"https://peps.python.org/pep-{num:04d}/")
        title = _squash(soup.title.get_text(" ", strip=True)) if soup.title else ""
        # Format: "PEP 8 – Style Guide for Python Code | peps.python.org"
        main = title.split("|", 1)[0].strip()
        m = re.match(r"^PEP\s+\d+\s*[–—\-:]\s*(.+)$", main)
        clean = m.group(1).strip() if m else main
        return {"expected": clean, "match": "text"}

    if kind == "git_name":
        cmd = oracle["cmd"]
        soup = get_soup(f"https://git-scm.com/docs/{cmd}")
        p = soup.select_one(".sectionbody p")
        line = _squash(p.get_text(" ", strip=True)) if p else ""
        # "git-commit - Record changes to the repository" -> accept full or part after " - "
        desc = line.split(" - ", 1)[1].strip() if " - " in line else line
        return {"expected": desc, "aliases": [line], "match": "text"}

    if kind == "man7_name":
        call = oracle["syscall"]
        soup = get_soup(f"https://man7.org/linux/man-pages/man2/{call}.2.html")
        pres = soup.select("pre")
        if len(pres) < 2:
            raise ValueError(f"man7 page missing NAME pre for {call}")
        line = _squash(pres[1].get_text(" ", strip=True))
        desc = line.split(" - ", 1)[1].strip() if " - " in line else line
        return {"expected": desc, "aliases": [line], "match": "text"}

    if kind == "iana_manager":
        tld = oracle["tld"].lstrip(".").lower()
        db_soup = get_soup("https://www.iana.org/domains/root/db")
        for tr in db_soup.select("table tbody tr"):
            tds = [_squash(td.get_text(" ", strip=True)) for td in tr.select("td")]
            if len(tds) >= 4 and tds[0].lstrip(".").lower() == tld:
                return {"expected": tds[3], "match": "text"}
        raise ValueError(f"IANA TLD {tld} not found in table")

    if kind == "gutenberg_author":
        ebook_id = int(oracle["ebook_id"])
        soup = get_soup(f"https://www.gutenberg.org/ebooks/{ebook_id}")
        for tr in soup.select("table.bibrec tr"):
            th, td = tr.find("th"), tr.find("td")
            if th and td and _squash(th.get_text()).lower() == "author":
                raw = _squash(td.get_text(" ", strip=True))
                # e.g. "Austen, Jane, 1775-1817" -> also accept "Jane Austen" and "Austen, Jane"
                no_dates = re.sub(r",?\s*\d{4}-(?:\d{4})?$", "", raw).strip(" ,")
                aliases = [raw, no_dates]
                if "," in no_dates:
                    parts = [p.strip() for p in no_dates.split(",", 1)]
                    aliases.append(f"{parts[1]} {parts[0]}")
                return {"expected": no_dates, "aliases": aliases, "match": "text"}
        raise ValueError(f"Gutenberg author not found for {ebook_id}")

    if kind == "pkggo_synopsis":
        pkg = oracle["package"]
        soup = get_soup(f"https://pkg.go.dev/{pkg}")
        p = soup.select_one("#section-documentation p, .Documentation-overview p")
        if p is None:
            raise ValueError(f"pkg.go.dev overview not found for {pkg}")
        txt = _squash(p.get_text(" ", strip=True))
        first_sentence = txt.split(". ", 1)[0].rstrip(".") + "."
        return {"expected": first_sentence, "aliases": [txt], "match": "text"}

    if kind == "pg_sql_purpose":
        slug = oracle["slug"]
        soup = get_soup(f"https://www.postgresql.org/docs/current/sql-{slug}.html")
        p = soup.select_one(".refnamediv p")
        if p is None:
            raise ValueError(f"PostgreSQL refnamediv not found for {slug}")
        line = _squash(p.get_text(" ", strip=True))
        desc = re.split(r"\s+[—–-]\s+", line, maxsplit=1)[1].strip() if re.search(r"\s+[—–-]\s+", line) else line
        return {"expected": desc, "aliases": [line], "match": "text"}

    if kind == "rust_std_summary":
        mod = oracle["module"]
        soup = get_soup(f"https://doc.rust-lang.org/std/{mod}/index.html")
        p = soup.select_one(".docblock p")
        if p is None:
            raise ValueError(f"Rust std docblock not found for {mod}")
        txt = _squash(p.get_text(" ", strip=True))
        first_sentence = txt.split(". ", 1)[0].rstrip(".") + "."
        return {"expected": first_sentence, "aliases": [txt], "match": "text"}

    if kind == "sqlite_release_date":
        ver = oracle["version"]
        soup = get_soup("https://www.sqlite.org/changes.html")
        for h3 in soup.select("h3"):
            txt = _squash(h3.get_text(" ", strip=True))
            m = re.match(r"^(\d{4}-\d{2}-\d{2})\s*\(([^)]+)\)", txt)
            if m and m.group(2).strip() == ver:
                return {"expected": m.group(1), "match": "token"}
        raise ValueError(f"SQLite version {ver} not found in changes.html")

    if kind == "httpwg_rfc_title":
        rfc = str(oracle["rfc"]).strip()
        soup = get_soup("https://httpwg.org/specs/")
        for a in soup.select("a[href]"):
            href = str(a.get("href") or "").lower()
            if f"rfc{rfc}.html" in href and "#" not in href:
                txt = _squash(a.get_text(" ", strip=True))
                if txt and txt.lower() not in {"more info", f"rfc {rfc}", f"rfc{rfc}"}:
                    return {"expected": txt, "match": "text"}
        raise ValueError(f"HTTPWG RFC {rfc} title not found")

    raise ValueError(f"Unknown oracle kind: {kind}")


def _unwrap_predicted(raw: Any) -> str:
    if raw is None:
        return ""
    if isinstance(raw, dict):
        if len(raw) == 1:
            return _unwrap_predicted(next(iter(raw.values())))
        if "answer" in raw:
            return _unwrap_predicted(raw["answer"])
        return _squash(" ".join(str(v) for v in raw.values() if v is not None))
    if isinstance(raw, (list, tuple)):
        return _squash(", ".join(str(x) for x in raw if x is not None))
    return _squash(str(raw))


def grade_answer(predicted: Any, truth: dict[str, Any], *, status: str = "") -> str:
    """Arm-neutral grader returning 'correct', 'wrong', or 'unsure'."""
    if status in {"unsure", "abstained", "timeout", "error", "approval_required"}:
        return "unsure"
    pred = _unwrap_predicted(predicted)
    if not pred:
        return "unsure"
    low = _fold(pred)
    if low in {"unsure", "unknown", "cannot answer", "unable to determine", "none", "null", "n/a"}:
        return "unsure"

    candidates = [truth["expected"], *(truth.get("aliases") or [])]
    match_mode = truth.get("match", "text")

    for cand in candidates:
        exp = _fold(cand)
        if not exp:
            continue
        if low == exp:
            return "correct"
        if match_mode == "token":
            # Token-bounded match inside a concise prose answer (e.g. "The latest version is 8.1.4.")
            if len(low) <= max(180, len(exp) * 5):
                pat = rf"(?<![a-z0-9._/-]){re.escape(exp)}(?![a-z0-9._/-])"
                if re.search(pat, low):
                    return "correct"
        else:
            # Strip trailing punctuation differences (e.g., period at end of title/description)
            low_clean = low.strip(" .\"'`")
            exp_clean = exp.strip(" .\"'`")
            if low_clean == exp_clean:
                return "correct"
            if len(low_clean) <= max(260, len(exp_clean) * 3) and exp_clean in low_clean:
                return "correct"
            # For author names like "Jane Austen" vs "Austen, Jane, 1775-1817", check exact match without punctuation
            if re.sub(r"[^\w\s]", "", low_clean) == re.sub(r"[^\w\s]", "", exp_clean):
                return "correct"
    return "wrong"
