"""Practice set for tuning Compass: 15 sites x 10 tasks, two question types per site.

This set is for development only. Nothing measured here is a claim. Its sites come from the retired
blind_v1/blind_v2 sets or are new; none of them may appear in a later blind set, and none is in blind_v3.
"""
from __future__ import annotations

import re
import sys
from pathlib import Path
from typing import Any

import httpx
from bs4 import BeautifulSoup

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT), str(ROOT / "atlas")]

from benchmarks.blind_v2.oracle import _squash  # noqa: E402

UA = {"User-Agent": "Mozilla/5.0 (compatible; CompassBenchOracle/3.0)", "Accept-Language": "en-US,en;q=0.9"}


def same(*ks: str) -> list[tuple[str, str]]:
    return [(k, k) for k in ks]


# (site, start_url, (field, wording, reworded, 5 pairs), (field, wording, reworded, 4 pairs))
SITES = [
    ("pypi", "https://pypi.org/",
     ("version", "On PyPI (https://pypi.org/), what is the latest version of the package '{}'? Return only the version.", "Which version of {} is newest on pypi.org? Version only.", same("requests", "flask", "numpy", "rich", "httpx")),
     ("python", "On PyPI (https://pypi.org/), which Python versions does the package '{}' require? Return only the version specifier.", "What Python requirement does pypi.org show for {}? Specifier only.", same("pandas", "django", "click", "attrs"))),
    ("rubygems", "https://rubygems.org/",
     ("version", "On RubyGems (https://rubygems.org/), what is the latest version of the '{}' gem? Return only the version.", "Newest {} gem version on rubygems.org? Version only.", same("rails", "puma", "nokogiri", "sidekiq", "rack")),
     ("license", "On RubyGems (https://rubygems.org/), what license is listed for the '{}' gem? Return only the license.", "Under which license does rubygems.org list {}? License only.", same("devise", "puma", "rspec", "rake"))),
    ("brew", "https://formulae.brew.sh/",
     ("version", "On Homebrew Formulae (https://formulae.brew.sh/), what is the current stable version of '{}'? Return only the version.", "What stable version of {} does formulae.brew.sh list? Version only.", same("git", "wget", "jq", "ripgrep", "tmux")),
     ("license", "On Homebrew Formulae (https://formulae.brew.sh/), what license is listed for '{}'? Return only the license.", "Give just the license formulae.brew.sh shows for {}.", same("curl", "tree", "htop", "fzf"))),
    ("arch", "https://archlinux.org/packages/",
     ("version", "On Arch Linux Packages (https://archlinux.org/packages/), what is the current version (including the release number) of the x86_64 package '{}' in the Extra repository? Return only the version.", "Which version of Extra's {} (x86_64) is on archlinux.org/packages now? Include the pkgrel, version only.", same("git", "vim", "firefox", "htop", "nginx")),
     ("desc", "On Arch Linux Packages (https://archlinux.org/packages/), what is the description of the x86_64 package '{}' in the Extra repository? Return only the description.", "Quote the archlinux.org/packages description for Extra's {} (x86_64), nothing else.", same("tmux", "rsync", "wget", "jq"))),
    ("crates", "https://crates.io/",
     ("version", "On crates.io, what is the latest stable version of the crate '{}'? Return only the version.", "Newest stable {} on crates.io? Version only.", same("serde", "tokio", "rand", "clap", "regex")),
     ("license", "On crates.io, what license is listed for the crate '{}'? Return only the license.", "Which license does crates.io show for {}? License only.", same("serde", "tokio", "ring", "hyper"))),
    ("hex", "https://hex.pm/",
     ("version", "On Hex.pm (https://hex.pm/), what is the latest stable version of the package '{}'? Return only the version.", "What's the newest stable {} on hex.pm? Version only.", same("phoenix", "ecto", "plug", "jason", "absinthe")),
     ("license", "On Hex.pm (https://hex.pm/), what license is listed for the package '{}'? Return only the license.", "hex.pm lists {} under which license? License only.", same("phoenix", "ecto", "oban", "jason"))),
    ("pub", "https://pub.dev/",
     ("version", "On pub.dev, what is the latest stable version of the package '{}'? Return only the version.", "Which stable version of {} is current on pub.dev? Version only.", same("http", "provider", "dio", "bloc", "path")),
     ("publisher", "On pub.dev, who is the verified publisher of the package '{}'? Return only the publisher.", "Name the verified publisher pub.dev shows for {}. Publisher only.", same("http", "provider", "bloc", "go_router"))),
    ("cran", "https://cran.r-project.org/web/packages/",
     ("version", "On CRAN (https://cran.r-project.org/), what is the current version of the R package '{}'? Return only the version.", "CRAN's current version of {}? Version only.", same("ggplot2", "dplyr", "shiny", "Rcpp", "tidyr")),
     ("license", "On CRAN (https://cran.r-project.org/), what license is listed for the R package '{}'? Return only the license as listed.", "Which license does cran.r-project.org list for {}? Exactly as listed.", same("data.table", "dplyr", "knitr", "lme4"))),
    ("hackage", "https://hackage.haskell.org/packages/",
     ("version", "On Hackage (https://hackage.haskell.org/), what is the latest version of the package '{}'? Return only the version.", "Latest {} on hackage.haskell.org? Version only.", same("mtl", "vector", "parsec", "hashable", "random")),
     ("license", "On Hackage (https://hackage.haskell.org/), what license is listed for the package '{}'? Return only the license.", "What license does hackage.haskell.org show for {}? License only.", same("pandoc", "mtl", "warp", "QuickCheck"))),
    ("packagist", "https://packagist.org/",
     ("version", "On Packagist (https://packagist.org/), what is the latest stable version of '{}'? Return only the version.", "Newest stable release of {} on packagist.org? Version only.", same("monolog/monolog", "guzzlehttp/guzzle", "twig/twig", "doctrine/orm", "nesbot/carbon")),
     ("license", "On Packagist (https://packagist.org/), what license is listed for '{}'? Return only the license.", "packagist.org shows which license for {}? License only.", same("phpunit/phpunit", "monolog/monolog", "symfony/console", "twig/twig"))),
    ("gutenberg", "https://www.gutenberg.org/",
     ("author", "On Project Gutenberg (https://www.gutenberg.org/), who is the author of eBook #{}? Return only the author as listed.", "Who wrote Gutenberg ebook {}? Give the Author field from gutenberg.org only.", same("1342", "84", "11", "2701", "1661")),
     ("released", "On Project Gutenberg (https://www.gutenberg.org/), what is the release date of eBook #{}? Return only the date.", "When was gutenberg.org ebook {} released? Date only.", same("98", "1952", "345", "174"))),
    ("iana", "https://www.iana.org/domains/root/db",
     ("type", "In the IANA Root Zone Database, what type is listed for the '{}' domain? Return only the type.", "IANA's root database lists {} as which type? Type only.", same(".museum", ".uk", ".arpa", ".jobs", ".edu")),
     ("manager", "In the IANA Root Zone Database, who is the TLD Manager for '{}'? Return only the manager name.", "Which organisation manages {} per IANA's root zone database? Name only.", same(".com", ".org", ".de", ".jp"))),
    ("ietf", "https://datatracker.ietf.org/",
     ("title", "On IETF Datatracker (https://datatracker.ietf.org/), what is the title of RFC {}? Return only the title.", "Title of RFC {} on datatracker.ietf.org? Title only.", same("8446", "7231", "6749", "3986", "5321")),
     ("pages", "On IETF Datatracker (https://datatracker.ietf.org/), how many pages does RFC {} have? Return only the number.", "How long is RFC {} in pages, per datatracker.ietf.org? Number only.", same("8259", "6455", "2616", "7519"))),
    ("depsdev", "https://deps.dev/",
     ("license", "On deps.dev, what license is shown for the npm package '{}'? Return only the license.", "deps.dev: which license does npm's {} have? License only.", same("react", "typescript", "glob", "rxjs", "semver")),
     ("published", "On deps.dev, on what date was version {} published? Return only the date.", "When was {} published according to deps.dev? Date only.", [("react@18.2.0", "18.2.0 of the npm package react"), ("lodash@4.17.21", "4.17.21 of the npm package lodash"), ("express@4.18.2", "4.18.2 of the npm package express"), ("vue@3.3.4", "3.3.4 of the npm package vue")])),
    ("jsdelivr", "https://www.jsdelivr.com/",
     ("version", "On jsDelivr (https://www.jsdelivr.com/), what is the current version of the npm package '{}'? Return only the version.", "jsdelivr.com's current version of npm {}? Version only.", same("bootstrap", "jquery", "swiper", "dayjs", "htmx.org")),
     ("license", "On jsDelivr (https://www.jsdelivr.com/), what license is shown for the npm package '{}'? Return only the license.", "Under which license does jsdelivr.com list npm's {}? License only.", same("jquery", "d3", "bootstrap", "leaflet"))),
]


def build_tasks() -> list[dict[str, Any]]:
    out = []
    for n, (site, start, a, b) in enumerate(SITES, 1):
        sid = f"d4_{n:02d}_{site}"
        plan = [("learn", "learn", a, 0), ("learn", "learn", a, 1), ("learn", "learn", a, 2), ("learn", "learn", b, 0), ("learn", "learn", b, 1),
                ("sibling", "reworded", a, 0), ("sibling", "sibling", a, 3), ("sibling", "sibling", b, 2), ("sibling", "reworded_sibling", b, 3), ("sibling", "reworded_sibling", a, 4)]
        for i, (phase, kind, (field, plain, reworded, pairs), k) in enumerate(plan):
            key, label = pairs[k]
            out.append({"id": f"{sid}_{i + 1:02d}_{kind}", "site_id": sid, "site_host": httpx.URL(start).host, "start_url": start, "phase": phase, "kind": kind,
                        "dynamic": False, "task": (reworded if "reworded" in kind else plain).format(label), "oracle": {"site": site, "field": field, "key": key}})
    return out


def fetch_ground_truth(o: dict[str, Any], **_: Any) -> dict[str, Any]:
    site, field, key = o["site"], o["field"], o["key"]

    def get(url: str) -> httpx.Response:
        for n in range(3):
            try:
                r = httpx.get(url, headers=UA, follow_redirects=True, timeout=45)
                r.raise_for_status()
                return r
            except httpx.HTTPError:
                if n == 2:
                    raise
        raise AssertionError

    def soup(url: str) -> BeautifulSoup:
        return BeautifulSoup(get(url).text, "lxml")

    def ok(v: Any, *aliases: str, match: str = "token") -> dict[str, Any]:
        v = _squash(str(v or ""))
        if not v:
            raise ValueError(f"empty truth {o}")
        return {"expected": v, "aliases": [x for x in aliases if x], "match": match}

    def txt(v: Any, *aliases: str) -> dict[str, Any]:
        return ok(v, *aliases, match="text")

    def lic(v: list[str]) -> dict[str, Any]:
        v = [x for x in v if x]
        return txt(", ".join(v), " OR ".join(v), "/".join(v), " or ".join(v), " and ".join(v))

    def dates(iso: str) -> dict[str, Any]:
        from benchmarks.blind_v3.oracle import _date_aliases
        return txt(iso, *_date_aliases(iso))

    if site == "pypi":
        d = get(f"https://pypi.org/pypi/{key}/json").json()["info"]
        return ok(d["version"]) if field == "version" else txt(d["requires_python"], "Python " + d["requires_python"])
    if site == "rubygems":
        d = get(f"https://rubygems.org/api/v1/gems/{key}.json").json()
        return ok(d["version"]) if field == "version" else lic(d["licenses"])
    if site == "brew":
        d = get(f"https://formulae.brew.sh/api/formula/{key}.json").json()
        return ok(d["versions"]["stable"]) if field == "version" else txt(d["license"])
    if site == "arch":
        d = next(x for x in get(f"https://archlinux.org/packages/search/json/?name={key}&repo=Extra&arch=x86_64").json()["results"])
        full = f"{d['pkgver']}-{d['pkgrel']}"
        return ok(f"{d['epoch']}:{full}" if d["epoch"] else full) if field == "version" else txt(d["pkgdesc"])
    if site == "crates":
        d = get(f"https://crates.io/api/v1/crates/{key}").json()
        return ok(d["crate"]["max_stable_version"]) if field == "version" else txt(d["versions"][0]["license"])
    if site == "hex":
        d = get(f"https://hex.pm/api/packages/{key}").json()
        return ok(d["latest_stable_version"]) if field == "version" else lic(d["meta"]["licenses"])
    if site == "pub":
        return (ok(get(f"https://pub.dev/api/packages/{key}").json()["latest"]["version"]) if field == "version"
                else txt(get(f"https://pub.dev/api/packages/{key}/publisher").json()["publisherId"]))
    if site == "cran":
        for tr in soup(f"https://cran.r-project.org/web/packages/{key}/index.html").select("tr"):
            c = [_squash(x.get_text(" ")) for x in tr.select("td")]
            if len(c) > 1 and c[0].lower() == f"{field}:":
                return ok(c[1]) if field == "version" else txt(c[1])
    if site == "hackage":
        s = soup(f"https://hackage.haskell.org/package/{key}")
        if field == "version":
            return ok(get(f"https://hackage.haskell.org/package/{key}/preferred.json").json()["normal-version"][0])
        for tr in s.select("tr"):
            if tr.th and tr.th.get_text().strip() == "License":
                return txt(tr.td.get_text(" "))
    if site == "packagist":
        d = get(f"https://repo.packagist.org/p2/{key}.json").json()["packages"][key]
        d = {**d[0], **next(x for x in d if re.fullmatch(r"v?[\d.]+", x["version"]))}  # newest stable; later entries are diffs
        v = d["version"]
        return ok(v, v.lstrip("v")) if field == "version" else lic(d["license"])
    if site == "gutenberg":
        want = {"author": "Author", "released": "Release Date"}[field]
        for tr in soup(f"https://www.gutenberg.org/ebooks/{key}").select("tr"):
            if tr.th and _squash(tr.th.get_text()) == want:
                v = _squash(tr.td.get_text(" "))
                if field == "author":
                    return txt(v, re.sub(r",\s*\d.*$", "", v))
                from datetime import datetime
                return dates(datetime.strptime(v, "%b %d, %Y").strftime("%Y-%m-%d"))
    if site == "iana":
        for tr in soup("https://www.iana.org/domains/root/db").select("tr"):
            c = [_squash(x.get_text(" ")) for x in tr.select("td")]
            if c and c[0].strip("\u200f\u200e ") == key:
                return txt(c[2] if field == "type" else c[3])
    if site == "ietf":
        d = get(f"https://datatracker.ietf.org/doc/rfc{key}/doc.json").json()
        return txt(d["title"]) if field == "title" else ok(d["pages"])
    if site == "depsdev":
        name, _, v = key.partition("@")
        if not v:
            vs = get(f"https://api.deps.dev/v3/systems/npm/packages/{name}").json()["versions"]
            v = next(x["versionKey"]["version"] for x in vs if x.get("isDefault"))
        d = get(f"https://api.deps.dev/v3/systems/npm/packages/{name}/versions/{v}").json()
        return lic(d["licenses"]) if field == "license" else dates(d["publishedAt"][:10])
    if site == "jsdelivr":
        d = get(f"https://registry.npmjs.org/{key}/latest").json()
        return ok(d["version"]) if field == "version" else txt(d["license"])
    raise ValueError(f"no truth for {o}")


if __name__ == "__main__":
    for t in build_tasks():
        try:
            print(t["id"], "|", fetch_ground_truth(t["oracle"])["expected"][:70])
        except Exception as exc:  # noqa: BLE001
            print("BAD", t["id"], type(exc).__name__, str(exc)[:120])
