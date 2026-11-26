"""Ground truth for the Atlas eval, from a channel independent of the browser and of Atlas maps.

books.toscrape.com: httpx + regex over the raw HTML.
en.wikipedia.org: MediaWiki api.php / REST feed over httpx, at most 1 request per second.

Wikimedia rejects scripted clients whose User-Agent has no contact information (HTTP 403 "Please respect our
robot policy"). Set ATLAS_WIKI_UA to a descriptive UA *with contact info*, e.g.
    atlas-prototype/0.1 (research; contact: <you>) python-httpx/0.28
We deliberately do not fall back to a browser to get around that block.

compute_truth(task) -> {"value", "accept", "computed_at", ...}; grade(answer, truth) -> bool.
"""
from __future__ import annotations

import datetime as dt
import html
import json
import os
import re
import sys
import time
import unicodedata
from decimal import Decimal
from pathlib import Path
from urllib.parse import urljoin

import httpx

HERE = Path(__file__).parent
CACHE = HERE / "truth_cache.json"
BOOKS = "https://books.toscrape.com/"
WIKI_API = "https://en.wikipedia.org/w/api.php"
WIKI_UA = os.environ.get("ATLAS_WIKI_UA", "atlas-prototype/0.1 (research)")
BOOKS_UA = "atlas-prototype/0.1 (research)"
LIVE_FNS = {"wiki_featured_today"}  # truth changes daily: cached per UTC date

_last_wiki = 0.0


# ---------------------------------------------------------------- normalisation and grading

_DASHES = dict.fromkeys(map(ord, "‐‑‒–—―−﹘﹣－"), "-")
_QUOTES = dict.fromkeys(map(ord, "'\"`‘’‚‛“”„´"), None)


def norm(s) -> str:
    s = unicodedata.normalize("NFKC", str(s)).translate(_DASHES).translate(_QUOTES)
    s = s.replace("Â", "")  # mojibake from a latin-1 read of "£"
    s = s.lower()
    s = re.sub(r"[£$€¥]|\bgbp\b|\busd\b|\beur\b", " ", s)
    s = s.replace(",", "")  # thousands separators and "December 10, 1815" alike
    s = re.sub(r"\s+", " ", s).strip()
    return s.strip(" .;:!?")


def _num(s: str):
    try:
        return Decimal(s)
    except Exception:
        return None


def _contains(hay: str, needle: str) -> bool:
    """Needle in hay on token boundaries (so '3' is not found in '13' or '3.5')."""
    pat = r"(?<![a-z0-9])(?<![0-9]\.)" + re.escape(needle) + r"(?![a-z0-9])(?!\.[0-9])"
    return re.search(pat, hay) is not None


def _one(a: str, acc: str) -> bool:
    n = norm(acc)
    if not n:
        return False
    if a == n:
        return True
    na, nn = _num(a), _num(n)
    if na is not None and nn is not None:
        return na == nn
    # Accept string inside the answer, unless the answer is a dump far longer than the expected value.
    if len(a) <= max(120, 6 * len(n)) and _contains(a, n):
        return True
    if nn is not None:  # numeric truth: compare numbers found in a short answer
        nums = re.findall(r"-?\d+(?:\.\d+)?", a)
        if len(a) <= 120 and any(Decimal(x) == nn for x in nums):
            return True
    # Short answer inside the accept string (e.g. title without its series suffix).
    if len(a) >= 4 and len(a) >= 0.6 * len(n) and _contains(n, a):
        return True
    return False


def grade(answer, truth: dict) -> bool:
    if answer is None:
        return False
    a = norm(answer)
    if not a or not truth:
        return False
    if truth.get("all_of"):
        return all(any(_one(a, x) for x in group) for group in truth["all_of"])
    return any(_one(a, x) for x in truth.get("accept", []))


# ---------------------------------------------------------------- books.toscrape.com (raw HTML + regex)

def _books_get(url: str) -> str:
    time.sleep(0.25)
    r = httpx.get(url, headers={"User-Agent": BOOKS_UA}, timeout=30, follow_redirects=True)
    r.raise_for_status()
    return r.content.decode("utf-8")


def _cat_url(category: str) -> str:
    home = _books_get(BOOKS + "index.html")
    for href, name in re.findall(r'<a href="(catalogue/category/books/[^"]+)">\s*([^<]+?)\s*</a>', home):
        if html.unescape(name).strip().lower() == category.lower():
            return BOOKS + href
    raise ValueError(f"category not found: {category}")


_POD = re.compile(r'<article class="product_pod">.*?<p class="star-rating (\w+)">.*?<h3><a href="([^"]+)" title="([^"]+)"'
                  r'.*?<p class="price_color">[^0-9]*([0-9.]+)</p>', re.S)
_RATING = {"One": 1, "Two": 2, "Three": 3, "Four": 4, "Five": 5}


def _list_page(url: str):
    t = _books_get(url)
    items = [{"title": html.unescape(m[2]), "rating": _RATING[m[0]], "price": m[3], "url": urljoin(url, m[1])}
             for m in _POD.findall(t)]
    nxt = re.search(r'<li class="next"><a href="([^"]+)"', t)
    total = re.search(r"<strong>(\d+)</strong> results", t)
    return items, (urljoin(url, nxt.group(1)) if nxt else None), (int(total.group(1)) if total else None)


def _list_url(category: str | None, list_url: str | None) -> str:
    if list_url:
        return list_url
    if category:
        return _cat_url(category)
    return BOOKS + "catalogue/page-1.html"


def _find_book(title: str, category=None, list_url=None, max_pages=60) -> str:
    url = _list_url(category, list_url)
    for _ in range(max_pages):
        items, nxt, _ = _list_page(url)
        for it in items:
            if it["title"] == title:
                return it["url"]
        if not nxt:
            break
        url = nxt
    raise ValueError(f"book not found: {title}")


def _product(url: str) -> dict:
    t = _books_get(url)
    rows = {html.unescape(k): html.unescape(v).strip()
            for k, v in re.findall(r"<th>([^<]+)</th>\s*<td>([^<]*)</td>", t)}
    crumbs = re.findall(r'<ul class="breadcrumb">(.*?)</ul>', t, re.S)[0]
    cats = [html.unescape(x) for x in re.findall(r'<a href="[^"]+">([^<]+)</a>', crumbs)]
    title = html.unescape(re.search(r'<li class="active">([^<]+)</li>', crumbs).group(1))
    price = re.search(r'<p class="price_color">[^0-9]*([0-9.]+)</p>', t).group(1)
    rating = re.search(r'<p class="star-rating (\w+)">', t).group(1)
    avail = re.search(r"\((\d+) available\)", rows.get("Availability", ""))
    return {"title": title, "price": price, "upc": rows.get("UPC"), "rating": _RATING[rating],
            "availability": avail.group(1) if avail else rows.get("Availability"),
            "category": cats[-1] if cats else None, "product_type": rows.get("Product Type"),
            "num_reviews": rows.get("Number of reviews")}


def _title_variants(title: str) -> list[str]:
    out = [title]
    short = re.sub(r"\s*\([^)]*#[^)]*\)\s*$", "", title).strip()  # drop "(Series #3)"
    if short and short != title:
        out.append(short)
    return out


_WORDS = {1: "one", 2: "two", 3: "three", 4: "four", 5: "five"}


def _accept_field(field: str, value) -> list[str]:
    v = str(value)
    if field == "rating":
        return [v, _WORDS[int(v)]]
    if field == "price":
        return [v]
    return [v]


def books_book_field(title: str, field: str, category: str | None = None, list_url: str | None = None,
                     product_url: str | None = None):
    """A field of one book's product page (price, upc, availability, rating, category)."""
    url = product_url or _find_book(title, category, list_url)
    p = _product(url)
    return p[field], _accept_field(field, p[field]), {"product_url": url}


def books_category_count(category: str):
    _, _, total = _list_page(_cat_url(category))
    return str(total), [str(total)], {}


def books_category_first(category: str):
    items, _, _ = _list_page(_cat_url(category))
    t = items[0]["title"]
    return t, _title_variants(t), {}


def books_cheapest(category: str | None = None, list_url: str | None = None, all_pages: bool = False):
    url = _list_url(category, list_url)
    items = []
    while url:
        page, nxt, _ = _list_page(url)
        items += page
        url = nxt if all_pages else None
    low = min(Decimal(i["price"]) for i in items)
    best = [i for i in items if Decimal(i["price"]) == low]
    if len(best) != 1:
        raise ValueError(f"tie for cheapest: {[b['title'] for b in best]}")
    return best[0]["title"], _title_variants(best[0]["title"]), {"price": str(low)}


def books_sum_prices(category: str | None = None, list_url: str | None = None, all_pages: bool = True):
    url = _list_url(category, list_url)
    total, n = Decimal(0), 0
    while url:
        page, nxt, _ = _list_page(url)
        total += sum(Decimal(i["price"]) for i in page)
        n += len(page)
        url = nxt if all_pages else None
    return str(total), [str(total)], {"n_books": n}


def books_count_rating(rating: int, category: str | None = None, list_url: str | None = None):
    items, _, _ = _list_page(_list_url(category, list_url))
    n = sum(1 for i in items if i["rating"] == rating)
    return str(n), [str(n), _WORDS.get(n, str(n))], {"n_on_page": len(items)}


# ---------------------------------------------------------------- en.wikipedia.org (api.php / REST feed)

def _wiki_get(url: str, params: dict | None = None) -> dict:
    global _last_wiki
    wait = 1.05 - (time.monotonic() - _last_wiki)
    if wait > 0:
        time.sleep(wait)
    _last_wiki = time.monotonic()
    r = httpx.get(url, params=params, headers={"User-Agent": WIKI_UA}, timeout=30, follow_redirects=True)
    if r.status_code == 403 and "robot policy" in r.text:
        raise PermissionError("Wikimedia rejected the User-Agent (needs contact info): set ATLAS_WIKI_UA, see truth.py")
    r.raise_for_status()
    return r.json()


def _api(**params) -> dict:
    return _wiki_get(WIKI_API, {"format": "json", "formatversion": 2, **params})


def wikitext(title: str) -> str:
    d = _api(action="query", prop="revisions", rvprop="content", rvslots="main", titles=title, redirects=1)
    return d["query"]["pages"][0]["revisions"][0]["slots"]["main"]["content"]


def template_param(wt: str, field: str) -> str | None:
    """Raw value of `| field = ...` (first occurrence), up to the next top-level `|` or `}}`."""
    m = re.search(r"\|\s*" + re.escape(field) + r"\s*=", wt)
    if not m:
        return None
    i, depth, out = m.end(), 0, []
    while i < len(wt):
        two = wt[i:i + 2]
        if two in ("{{", "[["):
            depth += 1
            out.append(two)
            i += 2
            continue
        if two in ("}}", "]]"):
            if depth == 0:
                break
            depth -= 1
            out.append(two)
            i += 2
            continue
        if wt[i] == "|" and depth == 0:
            break
        out.append(wt[i])
        i += 1
    return "".join(out).strip()


_MONTHS = ["January", "February", "March", "April", "May", "June", "July", "August", "September", "October",
           "November", "December"]


def parse_date(raw: str, which: str = "first") -> dt.date | None:
    """Date from {{birth date|Y|M|D}}, {{death date and age|Y|M|D|...}} or plain '10 December 1815'."""
    m = re.search(r"\{\{\s*(?:birth|death|start|end)[ _-]?date(?:[ _]and[ _]age)?\s*\|([^}]*)\}\}", raw, re.I)
    if m:
        nums = [p.strip() for p in m.group(1).split("|") if re.fullmatch(r"\s*\d+\s*", p)]
        if len(nums) >= 3:
            return dt.date(int(nums[0]), int(nums[1]), int(nums[2]))
    clean = clean_wikitext(raw)
    m = re.search(r"(\d{1,2}) (" + "|".join(_MONTHS) + r") (\d{3,4})", clean)
    if m:
        return dt.date(int(m.group(3)), _MONTHS.index(m.group(2)) + 1, int(m.group(1)))
    m = re.search(r"(" + "|".join(_MONTHS) + r") (\d{1,2}),? (\d{3,4})", clean)
    if m:
        return dt.date(int(m.group(3)), _MONTHS.index(m.group(1)) + 1, int(m.group(2)))
    return None


def date_accepts(d: dt.date) -> list[str]:
    mon = _MONTHS[d.month - 1]
    return [f"{d.day} {mon} {d.year}", f"{mon} {d.day}, {d.year}", d.isoformat(), f"{d.day:02d} {mon} {d.year}"]


def clean_wikitext(raw: str) -> str:
    s = re.sub(r"<!--.*?-->", "", raw, flags=re.S)
    s = re.sub(r"<ref[^>]*/>", "", s)
    s = re.sub(r"<ref[^>]*>.*?</ref>", "", s, flags=re.S)
    s = re.sub(r"\{\{\s*(?:efn|sfn|refn|cn|citation needed|nbsp)[^{}]*\}\}", "", s, flags=re.I)
    s = re.sub(r"\{\{\s*convert\s*\|\s*([\d.,]+)\s*\|\s*([^|}]+)[^{}]*\}\}", r"\1 \2", s, flags=re.I)
    s = re.sub(r"\{\{\s*(?:nowrap|nobr)\s*\|([^{}]*)\}\}", r"\1", s, flags=re.I)
    # list templates: {{ubl|a|b}}, {{plainlist|* a * b}}, {{hlist|a|b}}
    s = re.sub(r"\{\{\s*(?:ubl|unbulleted list|hlist|flatlist|plainlist|plain list)\s*\|(.*?)\}\}",
               lambda m: ", ".join(x.strip(" *\n") for x in re.split(r"\||\n\s*\*", m.group(1)) if x.strip(" *\n")),
               s, flags=re.I | re.S)
    s = re.sub(r"\[\[(?:[^\]|]*\|)?([^\]]*)\]\]", r"\1", s)
    s = re.sub(r"\{\{[^{}]*\}\}", "", s)
    s = re.sub(r"'''?|<[^>]+>", "", s)
    s = s.replace("&nbsp;", " ")
    return re.sub(r"\s+", " ", s).strip(" ,;")


def wiki_infobox(title: str, field: str, kind: str = "text"):
    raw = template_param(wikitext(title), field)
    if raw is None:
        raise ValueError(f"{title}: no infobox field {field}")
    if kind == "date":
        d = parse_date(raw)
        if not d:
            raise ValueError(f"{title}.{field}: unparsed date {raw[:80]!r}")
        return d.isoformat(), date_accepts(d), {"raw": raw[:200]}
    val = clean_wikitext(raw)
    if kind == "number":
        num = re.search(r"\d[\d,]*(?:\.\d+)?", val).group(0).replace(",", "")
        return num, [num], {"raw": raw[:200]}
    parts = [p.strip() for p in re.split(r",|\band\b", val) if p.strip()]
    return val, parts if len(parts) > 1 else [val], {"raw": raw[:200]}


def wiki_age_at_death(title: str):
    wt = wikitext(title)
    b, d = parse_date(template_param(wt, "birth_date") or ""), parse_date(template_param(wt, "death_date") or "")
    if not (b and d):
        raise ValueError(f"{title}: missing dates")
    age = d.year - b.year - ((d.month, d.day) < (b.month, b.day))
    return str(age), [str(age)], {"birth": b.isoformat(), "death": d.isoformat()}


def wiki_linked_infobox(title: str, link_field: str, field: str, kind: str = "text"):
    """Follow the first [[link]] in one infobox field to its article, then read another field there."""
    raw = template_param(wikitext(title), link_field) or ""
    m = re.search(r"\[\[([^\]|#]+)", raw)
    if not m:
        raise ValueError(f"{title}.{link_field}: no link in {raw[:80]!r}")
    v, acc, extra = wiki_infobox(m.group(1).strip(), field, kind)
    return v, acc, {**extra, "via": m.group(1).strip()}


def wiki_search_first(query: str):
    d = _api(action="query", list="search", srsearch=query, srlimit=3, srprop="")
    hits = [h["title"] for h in d["query"]["search"]]
    if not hits:
        raise ValueError(f"no search results for {query!r}")
    return hits[0], [hits[0]], {"top3": hits}


def wiki_category_count(category: str):
    title = category if category.startswith("Category:") else "Category:" + category
    d = _api(action="query", prop="categoryinfo", titles=title)
    ci = d["query"]["pages"][0].get("categoryinfo")
    if not ci:
        raise ValueError(f"no categoryinfo for {title}")
    return str(ci["pages"]), [str(ci["pages"])], {"subcats": ci.get("subcats"), "files": ci.get("files")}


def wiki_first_section(title: str):
    d = _api(action="parse", page=title, prop="sections", redirects=1)
    secs = [s for s in d["parse"]["sections"] if str(s.get("toclevel")) == "1"]
    line = re.sub(r"<[^>]+>", "", secs[0]["line"]).strip()
    return line, [line], {"next": [re.sub(r"<[^>]+>", "", s["line"]) for s in secs[1:3]]}


def wiki_featured_today():
    today = dt.datetime.now(dt.timezone.utc).date()
    d = _wiki_get(f"https://en.wikipedia.org/api/rest_v1/feed/featured/{today:%Y/%m/%d}")
    tfa = d["tfa"]
    names = {tfa["titles"]["normalized"], re.sub(r"<[^>]+>", "", tfa["titles"].get("display", ""))} - {""}
    return tfa["titles"]["normalized"], sorted(names), {"utc_date": today.isoformat()}


# ---------------------------------------------------------------- cache + entry points

def _key(task: dict) -> str:
    k = task["id"] + "|" + json.dumps(task.get("truth_args", {}), sort_keys=True)
    if task["truth_fn"] in LIVE_FNS:
        k += "|" + dt.datetime.now(dt.timezone.utc).date().isoformat()
    return k


def _load_cache() -> dict:
    return json.loads(CACHE.read_text(encoding="utf-8")) if CACHE.exists() else {}


def compute_truth(task: dict, refresh: bool = False) -> dict:
    cache = _load_cache()
    k = _key(task)
    if not refresh and k in cache:
        return cache[k]
    fn = globals()[task["truth_fn"]]
    value, accept, extra = fn(**task.get("truth_args", {}))
    t = {"value": value, "accept": accept, "computed_at": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
         **({"extra": extra} if extra else {})}
    cache = _load_cache()
    cache[k] = t
    CACHE.write_text(json.dumps(cache, indent=1, ensure_ascii=False), encoding="utf-8")
    return t


def load_tasks(site: str | None = None) -> list[dict]:
    out = []
    for f in ("tasks_books.json", "tasks_wiki.json"):
        out += json.loads((HERE / f).read_text(encoding="utf-8"))
    return [t for t in out if site is None or t["site"] == site]


if __name__ == "__main__":  # python atlas/eval/truth.py [site] [--refresh]
    site = next((a for a in sys.argv[1:] if not a.startswith("--")), None)
    for t in load_tasks(site):
        try:
            tr = compute_truth(t, refresh="--refresh" in sys.argv)
            print(f"{t['id']:<5} {tr['value']!s:<60} accept={tr['accept']}")
        except Exception as e:
            print(f"{t['id']:<5} ERROR {type(e).__name__}: {str(e)[:150]}")
