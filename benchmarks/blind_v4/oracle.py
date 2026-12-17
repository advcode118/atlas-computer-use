"""Independent live ground truth for the Compass blind_v4 benchmark.

20 public read-only sites that no earlier set in this repository used. Each site has two question
types. Truth comes from the site's own public API where one exists, otherwise from a parse of the
canonical page. Neither benchmark arm imports or sees this module.
The grader is the frozen blind_v2 grader, unchanged.
"""
from __future__ import annotations

import re
import time
from datetime import datetime
from typing import Any

import httpx
from bs4 import BeautifulSoup

from benchmarks.blind_v2.oracle import _squash, grade_answer  # noqa: F401  (re-exported)
from benchmarks.blind_v3.oracle import _HEADERS, _date_aliases

# Names cve.org shows for the numbering authorities used here, with the shorter form people write.
CNA = {
    "apache": ("Apache Software Foundation",), "microsoft": ("Microsoft Corporation", "Microsoft"),
    "redhat": ("Red Hat, Inc.", "Red Hat"), "vmware": ("VMware",), "Chrome": ("Chrome",), "drupal": ("Drupal.org", "Drupal"),
}


def _get(url: str, headers: dict[str, str] | None = None) -> httpx.Response:
    last: Exception | None = None
    for wait in (2, 8, 20):
        try:
            r = httpx.get(url, follow_redirects=True, timeout=45.0, headers={**_HEADERS, **(headers or {})})
            r.raise_for_status()
            return r
        except httpx.HTTPError as exc:
            last = exc
            time.sleep(wait)
    raise RuntimeError(f"oracle fetch failed for {url}: {last}")


def page_url(o: dict[str, Any]) -> str:
    """Canonical human page showing the answer. Used only to validate keys before freezing."""
    k, key = o["site"], o["key"]
    return {
        "fedora": f"https://packages.fedoraproject.org/pkgs/{key}/{key}/",
        "scryfall": f"https://scryfall.com/card/{key}",
        "cve": f"https://www.cve.org/CVERecord?id={key}",
        "greasyfork": f"https://greasyfork.org/en/scripts/{key}",
        "guix": f"https://packages.guix.gnu.org/packages/{key}/",
        "rba": "https://www.rba.gov.au/statistics/frequency/exchange-rates.html",
        "snapcraft": f"https://snapcraft.io/{key}",
        "elpa": f"https://elpa.gnu.org/packages/{key}.html",
        "bioconductor": f"https://bioconductor.org/packages/release/bioc/html/{key}.html",
        "chocolatey": f"https://community.chocolatey.org/packages/{key}",
        "genenames": f"https://www.genenames.org/data/gene-symbol-report/#!/hgnc_id/{key}",
        "dlang": f"https://code.dlang.org/packages/{key}",
        "pkgsrc": f"https://pkgsrc.se/{key}",
        "gentoo": f"https://packages.gentoo.org/packages/{key}",
        "peeringdb": f"https://www.peeringdb.com/asn/{key}",
        "juliahub": f"https://juliahub.com/ui/Packages/General/{key}",
        "spi": f"https://swiftpackageindex.com/{key}",
        "mathgen": f"https://www.genealogy.math.ndsu.nodak.edu/id.php?id={key}",
        "conan": f"https://conan.io/center/recipes/{key}",
        "usgs": f"https://earthquake.usgs.gov/earthquakes/eventpage/{key}/executive",
    }[k]


def fetch_ground_truth(o: dict[str, Any], *, page_cache: dict[str, Any] | None = None) -> dict[str, Any]:
    site, field, key = o["site"], o["field"], o["key"]
    cache = page_cache if page_cache is not None else {}

    def js(url: str, **headers: str) -> Any:
        if url not in cache:
            cache[url] = _get(url, headers).json()
        return cache[url]

    def soup() -> BeautifulSoup:
        url = page_url(o)
        if url not in cache:
            cache[url] = _get(url).text
        return BeautifulSoup(cache[url], "lxml")

    def strings() -> list[str]:
        return [x for x in (_squash(s) for s in soup().stripped_strings) if x]

    def after(label: str) -> str:
        """The text right after a label."""
        s = strings()
        return s[next(i for i, x in enumerate(s) if x.rstrip(":").lower() == label.lower()) + 1]

    def rows() -> list[list[str]]:
        return [[_squash(c.get_text(" ")) for c in tr.find_all(["td", "th"])] for tr in soup().select("table tr")]

    def tok(v: Any, *aliases: str) -> dict[str, Any]:
        s = _squash(str(v if v is not None else ""))
        if not s:
            raise ValueError(f"empty truth for {o}")
        return {"expected": s, "aliases": [a for a in aliases if a], "match": "token"}

    def txt(v: Any, *aliases: str) -> dict[str, Any]:
        return {**tok(v, *aliases), "match": "text"}

    def date(iso: str) -> dict[str, Any]:
        iso = iso[:10]
        d = datetime.strptime(iso, "%Y-%m-%d")
        return txt(iso, *_date_aliases(iso), d.strftime("%m/%d/%Y"), d.strftime("%Y-%b-%d"))

    if site == "fedora":
        if field == "license":
            m = re.search(r"License\(s\): (.+?) Maintainers?:", _squash(soup().get_text(" ")))
            return txt(m.group(1) if m else "")
        return tok(next(r[1] for r in rows() if r and r[0] == "Fedora 44"))

    if site == "scryfall":
        d = js("https://api.scryfall.com/cards/" + "/".join(key.split("/")[:2]), Accept="application/json")
        return txt(d["artist"] if field == "artist" else d["type_line"])

    if site == "greasyfork":
        if field == "version":
            return tok(js(f"https://greasyfork.org/en/scripts/{key}.json")["version"])
        return txt(after("License"))

    if site == "guix":
        return tok(after("Versions")) if field == "version" else txt(after("Licenses"))

    if site == "rba":
        r = next(r for r in rows() if r and r[0].lower() == key.lower())
        nums = [c for c in r[1:] if re.match(r"^\d", c)]
        return tok(nums[-1] if field == "latest" else nums[0])

    if site == "snapcraft":
        d = js(f"https://api.snapcraft.io/v2/snaps/info/{key}?fields=version,license", **{"Snap-Device-Series": "16"})
        if field == "license":
            return txt(d["snap"]["license"])
        return tok(next(c["version"] for c in d["channel-map"]
                        if c["channel"]["architecture"] == "amd64" and c["channel"]["track"] == "latest" and c["channel"]["risk"] == "stable"))

    if site == "elpa":
        m = re.search(rf"Latest {re.escape(key)}-([\w.]+?)\.(?:tar|el)\b.*?(\d{{4}})-(\w{{3}})-(\d\d)", _squash(soup().get_text(" ")))
        if not m:
            raise ValueError("no latest release line")
        if field == "version":
            return tok(m.group(1))
        return date(datetime.strptime("-".join(m.groups()[1:]), "%Y-%b-%d").strftime("%Y-%m-%d"))

    if site == "bioconductor":
        v = next(r[1] for r in rows() if len(r) > 1 and r[0].lower() == field)
        return tok(v) if field == "version" else txt(v)

    if site == "chocolatey":
        if field == "author":
            return txt(after("Software Author(s)"))
        m = re.search(r"Downloads of v\s*([\w.+-]+)", _squash(soup().get_text(" ")))
        return tok(m.group(1) if m else "")

    if site == "genenames":
        d = js(f"https://rest.genenames.org/fetch/hgnc_id/{key}", Accept="application/json")["response"]["docs"][0]
        return tok(d["location"]) if field == "location" else txt(d["name"])

    if site == "dlang":
        latest = js(f"https://code.dlang.org/api/packages/{key}/latest")
        if field == "version":
            return tok(latest)
        info = js(f"https://code.dlang.org/api/packages/{key}/info")["versions"]
        return txt(next(v for v in info if v["version"] == latest)["license"])

    if site == "pkgsrc":
        return tok(after("Version").rstrip(",")) if field == "version" else txt(after("Maintainer"))

    if site == "gentoo":
        d = js(f"https://packages.gentoo.org/packages/{key}.json")
        if field == "description":
            return txt(d["description"])
        s = soup()
        a = next(a for a in s.select("a[href^=http]") if re.match(r"^https?://", _squash(a.get_text())) and "gentoo.org" not in a["href"])
        return txt(_squash(a.get_text()), a["href"], a["href"].rstrip("/"))

    if site == "peeringdb":
        d = js(f"https://www.peeringdb.com/api/net?asn={key}")["data"][0]
        return tok(d["info_prefixes4"], f"{d['info_prefixes4']:,}") if field == "prefixes" else txt(d["info_ratio"])

    if site == "juliahub":
        d = js(f"https://juliahub.com/docs/General/{key}/stable/pkg.json")
        return tok(d["version"]) if field == "version" else txt(d["license"])

    if site == "spi":
        t = " / ".join(strings())
        m = re.search(r"(\S+) / Latest Release\b" if field == "release" else r"([^/]+?)(?: /)? licensed\b", t)
        return (tok if field == "release" else txt)(m.group(1).strip() if m else "")

    if site == "mathgen":
        t = " / ".join(strings())
        if field == "year":
            m = re.search(r" / (1[4-9]\d\d|20\d\d) / Dissertation", t)
            return tok(m.group(1) if m else "")
        m = re.search(r"Advisor(?: 1)?: / ([^/]+) /", t)
        return txt(m.group(1) if m else "")

    if site == "cve":
        d = js(f"https://cveawg.mitre.org/api/cve/{key}")
        if field == "published":
            return date(d["cveMetadata"]["datePublished"])
        return txt(*CNA[d["containers"]["cna"]["providerMetadata"]["shortName"]])

    if site == "conan":
        s = strings()
        if field == "license":
            return txt(after("Recipe info"))
        return tok(next(s[i + 2] for i, x in enumerate(s) if x == key and s[i + 1] == "/"))

    if site == "usgs":
        d = js(f"https://earthquake.usgs.gov/fdsnws/event/1/query?eventid={key}&format=geojson")
        v = float(d["properties"]["mag"] if field == "magnitude" else d["geometry"]["coordinates"][2])
        return tok(f"{v:.1f}", f"{v:g}")

    raise KeyError(site)
