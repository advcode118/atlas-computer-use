"""Independent live ground-truth oracle and arm-neutral grader for Compass v1 blind_v2 benchmark.

20 fresh public read-only sites with ZERO overlap with blind_v1, v10-v12, or pypi.org dev smoke.
Neither Compass nor Browser Use ever imports or sees this module at runtime.
"""
from __future__ import annotations

import re
import unicodedata
from datetime import datetime
from typing import Any

import httpx
from bs4 import BeautifulSoup

_UA = "Mozilla/5.0 (compatible; CompassBenchOracle/2.0)"
_CLIENT: httpx.Client | None = None

_DATE_FMTS = (
    "%Y-%m-%d",
    "%B %d, %Y",
    "%b %d, %Y",
    "%b. %d, %Y",
    "%d %B %Y",
    "%d %b %Y",
)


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


def _date_aliases(text: str) -> list[str]:
    clean = _squash(text).replace("Sept.", "Sep.").replace("Sept ", "Sep ")
    out = [text]
    for fmt in _DATE_FMTS:
        try:
            dt = datetime.strptime(clean, fmt)
            out.extend([
                dt.strftime("%Y-%m-%d"),
                f"{dt.strftime('%B')} {dt.day}, {dt.year}",
                f"{dt.strftime('%b')} {dt.day}, {dt.year}",
                f"{dt.strftime('%b')}. {dt.day}, {dt.year}",
                f"{dt.day} {dt.strftime('%B')} {dt.year}",
            ])
            break
        except ValueError:
            continue
    return list(dict.fromkeys(out))


def fetch_ground_truth(oracle: dict[str, Any], *, page_cache: dict[str, str] | None = None) -> dict[str, Any]:
    """Fetch live ground truth for one blind_v2 task."""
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

    if kind == "hn_rank":
        soup = get_soup("https://news.ycombinator.com/")
        titles = [_squash(a.get_text(" ", strip=True)) for a in soup.select("span.titleline > a") if _squash(a.get_text())]
        return {"expected": titles[int(oracle["rank"]) - 1], "match": "text"}

    if kind == "books_category_count":
        cat = oracle["category"]
        soup = get_soup("https://books.toscrape.com/")
        href = ""
        for a in soup.select("ul.nav-list ul li a"):
            if _squash(a.get_text()).lower() == cat.lower():
                href = str(a.get("href") or "")
                break
        if not href:
            raise ValueError(f"Books category {cat!r} not found")
        cat_soup = get_soup(f"https://books.toscrape.com/{href.lstrip('/')}")
        strong = cat_soup.select_one("form.form-horizontal strong")
        if strong is None:
            raise ValueError(f"Books count not found for {cat!r}")
        return {"expected": _squash(strong.get_text()), "match": "token"}

    if kind == "hackage_version":
        pkg = oracle["package"]
        soup = get_soup(f"https://hackage.haskell.org/package/{pkg}")
        # Current/latest version is the bold strong tag in the Versions row of table.properties
        for tr in soup.select("table.properties tr"):
            th = tr.find("th")
            if th and "version" in th.get_text().lower():
                strong = tr.select_one("td strong")
                if strong:
                    return {"expected": _squash(strong.get_text()), "match": "token"}
                # Fallback: last numeric version link
                vers = [
                    _squash(a.get_text())
                    for a in tr.select("td a")
                    if re.fullmatch(r"\d+(?:\.\d+)+", _squash(a.get_text()))
                ]
                if vers:
                    return {"expected": vers[-1], "match": "token"}
        raise ValueError(f"Hackage version not found for {pkg}")

    if kind == "cran_version":
        pkg = oracle["package"]
        soup = get_soup(f"https://cran.r-project.org/web/packages/{pkg}/index.html")
        for tr in soup.select("table tr"):
            tds = [_squash(td.get_text(" ", strip=True)) for td in tr.select("td")]
            if len(tds) >= 2 and tds[0].lower().startswith("version"):
                return {"expected": tds[1], "match": "token"}
        raise ValueError(f"CRAN version not found for {pkg}")

    if kind == "hex_version":
        pkg = oracle["package"]
        r = _client().get(f"https://hex.pm/api/packages/{pkg}")
        r.raise_for_status()
        ver = str(r.json()["latest_stable_version"]).strip()
        return {"expected": ver, "match": "token"}

    if kind == "pub_version":
        pkg = oracle["package"]
        soup = get_soup(f"https://pub.dev/packages/{pkg}")
        h1 = soup.select_one("h1.title")
        txt = _squash(h1.get_text(" ", strip=True)) if h1 else ""
        # "http 1.7.0 http: ^1.7.0 copied to clipboard"
        m = re.match(rf"^{re.escape(pkg)}\s+([^\s]+)", txt, re.I)
        if not m:
            raise ValueError(f"pub.dev version not parsed from {txt!r}")
        return {"expected": m.group(1), "match": "token"}

    if kind == "arxiv_rank":
        soup = get_soup("https://arxiv.org/list/cs.LG/recent")
        titles = [
            _squash(re.sub(r"^Title:\s*", "", el.get_text(" ", strip=True)))
            for el in soup.select("div.list-title")
            if _squash(el.get_text())
        ]
        return {"expected": titles[int(oracle["rank"]) - 1], "match": "text"}

    if kind == "fed_h10_rate":
        country = oracle["country"].upper()
        soup = get_soup("https://www.federalreserve.gov/releases/h10/current/")
        for tr in soup.select("table.statistics tr"):
            cells = [_squash(c.get_text(" ", strip=True)) for c in tr.select("th, td")]
            if len(cells) >= 3 and country in cells[0].upper():
                # Most recent trading day rate is the last non-ND numeric cell in the row
                nums = [c for c in cells[2:] if re.fullmatch(r"\d+(?:\.\d+)?", c)]
                if nums:
                    return {"expected": nums[-1], "match": "token"}
        raise ValueError(f"Fed H.10 country {country} not found")

    if kind == "python_release_date":
        ver = oracle["version"]
        soup = get_soup("https://www.python.org/downloads/")
        for li in soup.select("ol.list-row-container li"):
            num_el = li.select_one("span.release-number")
            date_el = li.select_one("span.release-date")
            if num_el and date_el and _squash(num_el.get_text()).lower() == f"python {ver}".lower():
                raw = _squash(date_el.get_text(" ", strip=True))
                return {"expected": raw, "aliases": _date_aliases(raw), "match": "text"}
        raise ValueError(f"Python release {ver} not found on downloads page")

    if kind == "docsrs_version":
        crate = oracle["crate"]
        soup = get_soup(f"https://docs.rs/crate/{crate}/latest")
        h1 = soup.select_one("#crate-title, h1")
        txt = _squash(h1.get_text(" ", strip=True)) if h1 else ""
        m = re.match(rf"^{re.escape(crate)}\s+([^\s]+)", txt, re.I)
        if not m:
            raise ValueError(f"docs.rs version not parsed from {txt!r}")
        return {"expected": m.group(1), "match": "token"}

    if kind == "pydocs_title":
        mod = oracle["module"]
        soup = get_soup(f"https://docs.python.org/3/library/{mod}.html")
        h1 = soup.select_one("h1")
        txt = _squash(h1.get_text(" ", strip=True)).rstrip("¶").strip() if h1 else ""
        desc = re.split(r"\s+[—–-]\s+", txt, maxsplit=1)[1].strip() if re.search(r"\s+[—–-]\s+", txt) else txt
        return {"expected": desc, "aliases": [txt], "match": "text"}

    if kind == "mdn_status":
        code = str(oracle["code"]).strip()
        soup = get_soup("https://developer.mozilla.org/en-US/docs/Web/HTTP/Reference/Status")
        for el in soup.select("dt a code, dt a"):
            txt = _squash(el.get_text(" ", strip=True))
            m = re.match(rf"^{re.escape(code)}\s+(.+)$", txt)
            if m:
                phrase = m.group(1).strip()
                return {"expected": phrase, "aliases": [txt], "match": "text"}
        raise ValueError(f"MDN HTTP status {code} not found")

    if kind == "ietf_title":
        rfc = str(oracle["rfc"]).strip()
        soup = get_soup(f"https://datatracker.ietf.org/doc/rfc{rfc}/")
        title = _squash(soup.title.get_text(" ", strip=True)) if soup.title else ""
        # "RFC 9110 - HTTP Semantics"
        m = re.match(rf"^RFC\s+{re.escape(rfc)}\s*[–—\-:]\s*(.+)$", title, re.I)
        if not m:
            raise ValueError(f"IETF RFC {rfc} title not parsed from {title!r}")
        return {"expected": m.group(1).strip(), "aliases": [title], "match": "text"}

    if kind == "unicode_block":
        block = oracle["block"]
        text = get_text("https://www.unicode.org/Public/UCD/latest/ucd/Blocks.txt")
        for line in text.splitlines():
            if not line or line.startswith("#") or ";" not in line:
                continue
            rng, name = [p.strip() for p in line.split(";", 1)]
            if name.lower() == block.lower():
                return {"expected": rng, "match": "token"}
        raise ValueError(f"Unicode block {block!r} not found")

    if kind == "go_release_date":
        ver = oracle["version"]
        soup = get_soup("https://go.dev/doc/devel/release")
        text = soup.get_text("\n")
        m = re.search(rf"\b{re.escape(ver)}\s*\(released\s+(\d{{4}}-\d{{2}}-\d{{2}})\)", text, re.I)
        if not m:
            raise ValueError(f"Go release {ver} not found")
        return {"expected": m.group(1), "aliases": _date_aliases(m.group(1)), "match": "token"}

    if kind == "quotes_tag_first_author":
        tag = oracle["tag"]
        soup = get_soup(f"https://quotes.toscrape.com/tag/{tag}/")
        el = soup.select_one("div.quote small.author")
        if el is None:
            raise ValueError(f"Quotes author not found for tag {tag!r}")
        return {"expected": _squash(el.get_text(" ", strip=True)), "match": "text"}

    if kind == "node_codename":
        major = str(oracle["major"]).lstrip("v").strip()
        soup = get_soup("https://nodejs.org/en/about/previous-releases")
        for tr in soup.select("table tr"):
            tds = [_squash(td.get_text(" ", strip=True)) for td in tr.select("td")]
            if len(tds) >= 2 and re.fullmatch(rf"v\s*{re.escape(major)}", tds[0], re.I):
                return {"expected": tds[1], "match": "token"}
        raise ValueError(f"Node.js codename not found for v{major}")

    if kind == "openbsd_man":
        cmd = oracle["cmd"]
        soup = get_soup(f"https://man.openbsd.org/{cmd}.1")
        nd = soup.select_one("span.Nd, .Nd")
        if nd is None:
            raise ValueError(f"OpenBSD Nd not found for {cmd}")
        desc = _squash(nd.get_text(" ", strip=True))
        return {"expected": desc, "match": "text"}

    if kind == "php_func_desc":
        func = oracle["func"]
        slug = func.replace("_", "-")
        soup = get_soup(f"https://www.php.net/manual/en/function.{slug}.php")
        el = soup.select_one(".dc-title")
        if el is None:
            raise ValueError(f"PHP dc-title not found for {func}")
        desc = _squash(el.get_text(" ", strip=True))
        full_el = soup.select_one(".refpurpose")
        aliases = [_squash(full_el.get_text(" ", strip=True))] if full_el else []
        return {"expected": desc, "aliases": aliases, "match": "text"}

    if kind == "country_capital":
        country = oracle["country"]
        soup = get_soup("https://www.scrapethissite.com/pages/simple/")
        for div in soup.select("div.country"):
            name_el = div.select_one("h3.country-name")
            cap_el = div.select_one("span.country-capital")
            if name_el and cap_el and _squash(name_el.get_text()).lower() == country.lower():
                return {"expected": _squash(cap_el.get_text(" ", strip=True)), "match": "text"}
        raise ValueError(f"Country {country!r} not found")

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
            if len(low) <= max(180, len(exp) * 5):
                pat = rf"(?<![a-z0-9._/-]){re.escape(exp)}(?![a-z0-9._/-])"
                if re.search(pat, low):
                    return "correct"
        else:
            low_clean = low.strip(" .\"'`")
            exp_clean = exp.strip(" .\"'`")
            if low_clean == exp_clean:
                return "correct"
            if len(low_clean) <= max(260, len(exp_clean) * 3) and exp_clean in low_clean:
                return "correct"
            if re.sub(r"[^\w\s]", "", low_clean) == re.sub(r"[^\w\s]", "", exp_clean):
                return "correct"
    return "wrong"
