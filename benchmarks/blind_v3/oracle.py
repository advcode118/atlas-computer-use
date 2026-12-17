"""Independent live ground truth for the Compass blind_v3 benchmark.

20 public read-only sites that no earlier set in this repository used. Each site has two
question types. Truth comes from the site's own public API where one exists, otherwise from a
parse of the canonical page. Neither benchmark arm imports or sees this module.
The grader is the frozen blind_v2 grader, unchanged.
"""
from __future__ import annotations

import re
from datetime import datetime
from typing import Any

import httpx
from bs4 import BeautifulSoup

from benchmarks.blind_v2.oracle import _squash, grade_answer  # noqa: F401  (re-exported)

_HEADERS = {
    "User-Agent": "Mozilla/5.0 (compatible; CompassBenchOracle/3.0)",
    "Accept-Language": "en-US,en;q=0.9",
}


def _get(url: str) -> httpx.Response:
    last: Exception | None = None
    for _ in range(3):
        try:
            r = httpx.get(url, follow_redirects=True, timeout=45.0, headers=_HEADERS)
            r.raise_for_status()
            return r
        except httpx.HTTPError as exc:
            last = exc
    raise RuntimeError(f"oracle fetch failed for {url}: {last}")


def _date_aliases(iso: str) -> list[str]:
    dt = datetime.strptime(iso, "%Y-%m-%d")
    b, full = dt.strftime("%b"), dt.strftime("%B")
    return [
        iso,
        f"{dt.day} {b} {dt.year}", f"{dt.day:02d} {b} {dt.year}", f"{dt.day} {full} {dt.year}",
        f"{b} {dt.day}, {dt.year}", f"{full} {dt.day}, {dt.year}",
    ]


def page_url(o: dict[str, Any]) -> str:
    """Canonical human page showing the answer. Used only to validate keys before freezing."""
    k, key = o["site"], o["key"]
    return {
        "eol": lambda: f"https://endoflife.date/{key.split('/')[0]}",
        "luarocks": lambda: f"https://luarocks.org/modules/{key}",
        "clojars": lambda: f"https://clojars.org/{key}",
        "fdroid": lambda: f"https://f-droid.org/en/packages/{key}/",
        "openvsx": lambda: f"https://open-vsx.org/extension/{key}",
        "melpa": lambda: f"https://melpa.org/#/{key}",
        "uniprot": lambda: f"https://www.uniprot.org/uniprotkb/{key}/entry",
        "flathub": lambda: f"https://flathub.org/apps/{key}",
        "gradle": lambda: f"https://plugins.gradle.org/plugin/{key}",
        "iso639": lambda: f"https://iso639-3.sil.org/code/{key}",
        "boc": lambda: "https://www.bankofcanada.ca/rates/exchange/daily-exchange-rates/",
        "jpl": lambda: f"https://ssd.jpl.nasa.gov/tools/sbdb_lookup.html#/?sstr={key}",
        "jenkins": lambda: f"https://plugins.jenkins.io/{key}/",
        "terraform": lambda: f"https://registry.terraform.io/providers/{key}/latest",
        "cdnjs": lambda: f"https://cdnjs.com/libraries/{key}",
        "worldometer": lambda: "https://www.worldometers.info/world-population/population-by-country/",
        "opam": lambda: f"https://opam.ocaml.org/packages/{key}/",
        "vcpkg": lambda: f"https://vcpkg.io/en/package/{key}",
        "stackage": lambda: f"https://www.stackage.org/package/{key}",
        "anaconda": lambda: f"https://anaconda.org/conda-forge/{key}",
    }[k]()


def fetch_ground_truth(o: dict[str, Any], *, page_cache: dict[str, Any] | None = None) -> dict[str, Any]:
    site, field, key = o["site"], o["field"], o["key"]
    cache = page_cache if page_cache is not None else {}

    def js(url: str) -> Any:
        if url not in cache:
            cache[url] = _get(url).json()
        return cache[url]

    def soup(url: str) -> BeautifulSoup:
        if url not in cache:
            cache[url] = _get(url).text
        return BeautifulSoup(cache[url], "lxml")

    def tok(v: Any, *aliases: str) -> dict[str, Any]:
        s = _squash(str(v if v is not None else ""))
        if not s:
            raise ValueError(f"empty truth for {o}")
        return {"expected": s, "aliases": [a for a in aliases if a], "match": "token"}

    def txt(v: Any, *aliases: str) -> dict[str, Any]:
        return {**tok(v, *aliases), "match": "text"}

    if site == "eol":
        product, cycle = key.split("/")
        row = next(r for r in js(f"https://endoflife.date/api/{product}.json") if str(r["cycle"]) == cycle)
        if field == "latest":
            return tok(row["latest"])
        return {"expected": row["eol"], "aliases": _date_aliases(row["eol"]), "match": "text"}

    if site == "luarocks":
        s = soup(page_url(o))
        if field == "version":
            for a in s.select(".version_row a, .module_versions a"):
                v = _squash(a.get_text())
                if re.match(r"^v?\d", v):
                    return tok(v, v.rsplit("-", 1)[0])
            raise ValueError("no release version")
        m = re.search(r"License\s*(.+?)\s*(?:Uploader|Homepage|Labels|Downloads|$)",
                      _squash(s.select_one(".metadata_columns, .module_header, body").get_text(" ")))
        return txt(m.group(1) if m else "")

    if site == "clojars":
        d = js(f"https://clojars.org/api/artifacts/{key}")
        if field == "version":
            return tok(d["latest_version"])
        return txt(d["licenses"][0]["name"])

    if site == "fdroid":
        s = soup(page_url(o))
        if field == "version":
            m = re.search(r"Version\s+(\S+)\s+\(\d+\)\s+suggested", _squash(s.get_text(" ")), re.I)
            return tok(m.group(1) if m else "")
        a = s.select_one("li.package-link a[href*='spdx.org'], a[href*='spdx.org/licenses']")
        return txt(a.get_text() if a else "")

    if site == "openvsx":
        d = js(f"https://open-vsx.org/api/{key}")
        return tok(d["version"]) if field == "version" else txt(d["license"])

    if site == "melpa":
        d = js("https://melpa.org/archive.json")[key]
        if field == "version":
            return tok(".".join(str(x) for x in d["ver"]))
        return txt(d["desc"])

    if site == "uniprot":
        d = js(f"https://rest.uniprot.org/uniprotkb/{key}.json")
        if field == "length":
            return tok(d["sequence"]["length"], f"{d['sequence']['length']:,}")
        return tok(d["genes"][0]["geneName"]["value"])

    if site == "flathub":
        d = js(f"https://flathub.org/api/v2/appstream/{key}")
        if field == "developer":
            return txt(d["developer_name"])
        return tok(d["releases"][0]["version"])

    if site == "gradle":
        t = _squash(soup(page_url(o)).get_text(" "))
        m = re.search(r"Version\s+(\S+)\s+\(latest\)\s+(?:\S+\s+)?Created\s+(\d{1,2} \w+ \d{4})", t)
        if not m:
            raise ValueError(f"gradle page not parsed for {key}")
        if field == "version":
            return tok(m.group(1))
        iso = datetime.strptime(m.group(2), "%d %B %Y").strftime("%Y-%m-%d")
        return {"expected": m.group(2), "aliases": _date_aliases(iso), "match": "text"}

    if site == "iso639":
        t = _squash(soup(page_url(o)).get_text(" "))
        m = re.search(rf"Denotations\s+{key}\s+(.+?)\s+Active\s+639.*?\s(?:Individual|Macrolanguage)\s+"
                      r"(Living|Extinct|Ancient|Historical|Constructed)", t)
        if not m:
            raise ValueError(f"iso639 page not parsed for {key}")
        return txt(m.group(1) if field == "name" else m.group(2))

    if site == "boc":
        obs = js("https://www.bankofcanada.ca/valet/observations/group/FX_RATES_DAILY/json?recent=5")["observations"]
        obs = sorted((r for r in obs if f"FX{key}CAD" in r), key=lambda r: r["d"])
        row = obs[-1] if field == "latest" else obs[0]
        return tok(row[f"FX{key}CAD"]["v"])

    if site == "jpl":
        d = js(f"https://ssd-api.jpl.nasa.gov/sbdb.api?sstr={key}&phys-par=1")
        v = next(p["value"] for p in d["phys_par"] if p["name"] == field)
        return tok(v)

    if site == "jenkins":
        d = js(f"https://plugins.jenkins.io/api/plugin/{key}")
        return tok(d["version"] if field == "version" else d["requiredCore"])

    if site == "terraform":
        d = js(f"https://registry.terraform.io/v1/providers/{key}")
        if field == "version":
            return tok(d["version"])
        iso = d["published_at"][:10]
        return {"expected": iso, "aliases": _date_aliases(iso), "match": "text"}

    if site == "cdnjs":
        return tok(js(f"https://api.cdnjs.com/libraries/{key}?fields=version,license")[field])

    if site == "worldometer":
        s = soup(page_url(o))
        table = s.select_one("table")
        heads = [_squash(h.get_text(" ")).lower() for h in table.select("thead th")]
        col = next(i for i, h in enumerate(heads) if h.startswith({"age": "median age", "land": "land area"}[field]))
        for tr in table.select("tbody tr"):
            c = [_squash(td.get_text(" ")) for td in tr.select("td")]
            if len(c) > col and c[1].lower() == key.lower():
                return tok(c[col], c[col].replace(",", ""))
        raise ValueError(f"{key} not in table")

    if site == "opam":
        s = soup(page_url(o))
        if field == "version":
            m = re.search(rf"^opam - {re.escape(key)}(?:\s+([\w.~+-]+))?", _squash(s.title.get_text()))
            v = m.group(1) if m and m.group(1) else None
            if not v:
                el = s.select_one(".package-version, h2 .package-version, span.package-version")
                v = el.get_text() if el else ""
            return tok(v)
        for tr in s.select("tr"):
            c = [_squash(x.get_text(" ")) for x in tr.select("th,td")]
            if len(c) >= 2 and c[0].lower().startswith("license"):
                return txt(c[1])
        raise ValueError("no opam license")

    if site == "vcpkg":
        d = next(p for p in js("https://vcpkg.io/output.json")["Source"] if p["Name"] == key)
        if field == "version":
            return tok(d["Version"], f"{d['Version']}#{d.get('Port-Version', 0)}")
        return txt(d["License"])

    if site == "stackage":
        t = _squash(soup(page_url(o)).get_text(" "))
        pat = r"LTS Haskell [\d.]+\s*:\s*([\d.]+)" if field == "lts" else r"Latest on Hackage\s*:\s*([\d.]+)"
        m = re.search(pat, t)
        return tok(m.group(1) if m else "")

    if site == "anaconda":
        d = js(f"https://api.anaconda.org/package/conda-forge/{key}")
        return tok(d["latest_version"]) if field == "version" else txt(d["license"])

    raise ValueError(f"unknown oracle {o}")
