"""Build, validate and SHA-256 freeze blind_v3 (20 unseen sites x 10 tasks).

Harder than blind_v2 in two ways: every site mixes TWO question types, and some sites only show
the answer after client-side JavaScript has run. A task is frozen only if its canonical page,
opened in a real browser, visibly shows the expected answer. Run: python benchmarks/blind_v3/build_suite.py
"""
from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path

import httpx
from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from benchmarks.blind_v3.oracle import _HEADERS, _squash, fetch_ground_truth, page_url  # noqa: E402

# (site, name, start_url, dynamic,
#  (field, phrasing, reworded phrasing, 6 (key, label) pairs), (field, phrasing, reworded, 4 pairs))
# Order: learn = A1 A2 A3 B1 B2; sibling = reworded A1, A4, B3, reworded B4, reworded A5
L = "Return only"
SITES = [
    ("eol", "endoflife.date", "https://endoflife.date/", True,
     ("latest", "On endoflife.date, what is the latest release listed for {}? Return only the version number.",
      "Which release does endoflife.date currently show as the newest for {}? Just the version.",
      [("python/3.12", "the Python 3.12 cycle"), ("nodejs/24", "the Node.js 24 cycle"), ("postgresql/17", "the PostgreSQL 17 cycle"),
       ("django/5.2", "the Django 5.2 cycle"), ("go/1.26", "the Go 1.26 cycle")]),
     ("eol", "On endoflife.date, on what date does security support end for {}? Return only the date.",
      "When does {} stop getting security fixes, according to endoflife.date? Reply with the date only.",
      [("php/8.4", "PHP 8.4"), ("ruby/3.4", "Ruby 3.4"), ("php/8.3", "PHP 8.3"), ("ruby/3.3", "Ruby 3.3")])),
    ("luarocks", "luarocks.org", "https://luarocks.org/", False,
     ("version", "On LuaRocks (https://luarocks.org/), what is the latest non-scm version of the module '{}'? Return only the version.",
      "Find {} on luarocks.org and give just its newest released (non-scm) version.",
      [("lunarmodules/luasocket", "lunarmodules/luasocket"), ("hisham/luafilesystem", "hisham/luafilesystem"), ("gvvaughan/lpeg", "gvvaughan/lpeg"),
       ("kikito/middleclass", "kikito/middleclass"), ("lunarmodules/busted", "lunarmodules/busted")]),
     ("license", "On LuaRocks (https://luarocks.org/), what license is listed for the module '{}'? Return only the license.",
      "Under which license is {} published on luarocks.org? Only the license text as listed.",
      [("kikito/inspect", "kikito/inspect"), ("tieske/penlight", "tieske/penlight"), ("openresty/lua-cjson", "openresty/lua-cjson"), ("lunarmodules/luacheck", "lunarmodules/luacheck")])),
    ("clojars", "clojars.org", "https://clojars.org/", False,
     ("version", "On Clojars (https://clojars.org/), what is the current version of the '{}' jar? Return only the version number.",
      "What version of {} does clojars.org show right now? Version only.",
      [(k, k) for k in ("ring", "compojure", "hiccup", "cheshire", "re-frame")]),
     ("license", "On Clojars (https://clojars.org/), what license is listed for the '{}' jar? Return only the license name.",
      "Name the license clojars.org lists for {}. Nothing else.",
      [(k, k) for k in ("ring", "compojure", "reagent", "re-frame")])),
    ("fdroid", "f-droid.org", "https://f-droid.org/en/packages/", True,
     ("version", "On F-Droid (https://f-droid.org/), what is the suggested version of the app {}? Return only the version name.",
      "Which version of {} does F-Droid currently suggest? Just the version.",
      [("org.schabi.newpipe", "NewPipe (org.schabi.newpipe)"), ("de.danoeh.antennapod", "AntennaPod (de.danoeh.antennapod)"), ("org.videolan.vlc", "VLC (org.videolan.vlc)"),
       ("com.kunzisoft.keepass.libre", "KeePassDX (com.kunzisoft.keepass.libre)"), ("net.gsantner.markor", "Markor (net.gsantner.markor)")]),
     ("license", "On F-Droid (https://f-droid.org/), what license is listed for the app {}? Return only the license name.",
      "Look up {} on f-droid.org and reply with only its license.",
      [("de.danoeh.antennapod", "AntennaPod (de.danoeh.antennapod)"), ("org.videolan.vlc", "VLC (org.videolan.vlc)"), ("net.gsantner.markor", "Markor (net.gsantner.markor)"), ("com.termux", "Termux (com.termux)")])),
    ("openvsx", "open-vsx.org", "https://open-vsx.org/", True,
     ("version", "On the Open VSX Registry (https://open-vsx.org/), what version is shown for the extension {}? Return only the version number.",
      "Give only the current version of the {} extension from open-vsx.org.",
      [("golang/Go", "golang.Go"), ("esbenp/prettier-vscode", "esbenp.prettier-vscode"), ("dbaeumer/vscode-eslint", "dbaeumer.vscode-eslint"),
       ("vscodevim/vim", "vscodevim.vim"), ("PKief/material-icon-theme", "PKief.material-icon-theme")]),
     ("license", "On the Open VSX Registry (https://open-vsx.org/), what license is shown for the extension {}? Return only the license.",
      "What license does open-vsx.org show for {}? License only.",
      [("redhat/vscode-yaml", "redhat.vscode-yaml"), ("redhat/java", "redhat.java"), ("ms-python/python", "ms-python.python"), ("golang/Go", "golang.Go")])),
    ("melpa", "melpa.org", "https://melpa.org/", True,
     ("version", "On MELPA (https://melpa.org/), what is the current version of the Emacs package '{}'? Return only the version.",
      "Which version of {} is on melpa.org at the moment? Reply with the version only.",
      [(k, k) for k in ("magit", "helm", "flycheck", "yasnippet", "lsp-mode")]),
     ("summary", "On MELPA (https://melpa.org/), what is the one-line description of the Emacs package '{}'? Return only the description.",
      "Quote melpa.org's short description of {} and nothing else.",
      [(k, k) for k in ("projectile", "company", "avy", "multiple-cursors")])),
    ("uniprot", "uniprot.org", "https://www.uniprot.org/", False,
     ("length", "On UniProt (https://www.uniprot.org/), what is the canonical sequence length in amino acids of protein {}? Return only the number.",
      "How many amino acids long is UniProt entry {}? Number only.",
      [(k, k) for k in ("P01308", "P04637", "P69905", "P00533", "P38398")]),
     ("gene", "On UniProt (https://www.uniprot.org/), what is the primary gene name for entry {}? Return only the gene name.",
      "Which gene does uniprot.org list for accession {}? Gene symbol only.",
      [(k, k) for k in ("P02768", "P68871", "P01375", "P05067")])),
    ("flathub", "flathub.org", "https://flathub.org/", True,
     ("version", "On Flathub (https://flathub.org/), what is the latest version of {}? Return only the version number.",
      "What's the newest version of {} on flathub.org? Version only.",
      [("org.gimp.GIMP", "GIMP (org.gimp.GIMP)"), ("org.inkscape.Inkscape", "Inkscape (org.inkscape.Inkscape)"), ("org.audacityteam.Audacity", "Audacity (org.audacityteam.Audacity)"),
       ("org.kde.krita", "Krita (org.kde.krita)"), ("com.obsproject.Studio", "OBS Studio (com.obsproject.Studio)")]),
     ("developer", "On Flathub (https://flathub.org/), who is listed as the developer of {}? Return only the developer name.",
      "Who does flathub.org credit as the developer of {}? Name only.",
      [("org.videolan.VLC", "VLC (org.videolan.VLC)"), ("org.libreoffice.LibreOffice", "LibreOffice (org.libreoffice.LibreOffice)"), ("org.blender.Blender", "Blender (org.blender.Blender)"), ("org.mozilla.firefox", "Firefox (org.mozilla.firefox)")])),
    ("gradle", "plugins.gradle.org", "https://plugins.gradle.org/", True,
     ("version", "On the Gradle Plugin Portal (https://plugins.gradle.org/), what is the latest version of the plugin '{}'? Return only the version number.",
      "Give just the newest version of {} from plugins.gradle.org.",
      [(k, k) for k in ("com.gradleup.shadow", "com.diffplug.spotless", "org.springframework.boot", "org.sonarqube", "com.github.ben-manes.versions")]),
     ("created", "On the Gradle Plugin Portal (https://plugins.gradle.org/), on what date was the latest version of the plugin '{}' created? Return only the date.",
      "When was the most recent release of {} created on plugins.gradle.org? Date only.",
      [(k, k) for k in ("com.gradleup.shadow", "org.springframework.boot", "org.sonarqube", "com.google.protobuf")])),
    ("iso639", "iso639-3.sil.org", "https://iso639-3.sil.org/code_tables/639/data", False,
     ("name", "On the ISO 639-3 site (https://iso639-3.sil.org/), what language name is listed for the code '{}'? Return only the name.",
      "Which language has the ISO 639-3 code {} on iso639-3.sil.org? Language name only.",
      [(k, k) for k in ("xho", "wol", "quz", "ckt", "sjd")]),
     ("type", "On the ISO 639-3 site (https://iso639-3.sil.org/), what Language Type is listed for the code '{}'? Return only the type.",
      "What does iso639-3.sil.org give as the language type of code {}? Type only.",
      [(k, k) for k in ("lat", "epo", "akk", "xto")])),
    ("boc", "bankofcanada.ca", "https://www.bankofcanada.ca/rates/exchange/daily-exchange-rates/", True,
     ("latest", "On the Bank of Canada daily exchange rates page, what is the most recent daily rate shown for the {}? Return only the number.",
      "According to the Bank of Canada's daily table, what is the newest rate for the {}? Number only.",
      [("USD", "US dollar"), ("EUR", "European euro"), ("JPY", "Japanese yen"), ("CHF", "Swiss franc"), ("GBP", "UK pound sterling")]),
     ("oldest", "On the Bank of Canada daily exchange rates page, what rate is shown for the {} in the oldest (earliest) date column? Return only the number.",
      "In the Bank of Canada daily exchange rates table, give the earliest listed day's rate for the {}. Number only.",
      [("AUD", "Australian dollar"), ("SEK", "Swedish krona"), ("NOK", "Norwegian krone"), ("INR", "Indian rupee")])),
    ("jpl", "ssd.jpl.nasa.gov", "https://ssd.jpl.nasa.gov/tools/sbdb_lookup.html", False,
     ("diameter", "Using the JPL Small-Body Database Lookup, what diameter in km is listed for asteroid {}? Return only the number.",
      "What is the diameter (km) of {} in JPL's Small-Body Database Lookup? Number only.",
      [("433", "433 Eros"), ("1", "1 Ceres"), ("4", "4 Vesta"), ("16", "16 Psyche"), ("2", "2 Pallas")]),
     ("rot_per", "Using the JPL Small-Body Database Lookup, what rotation period in hours is listed for asteroid {}? Return only the number.",
      "How many hours is the rotation period of {} per JPL's Small-Body Database Lookup? Number only.",
      [("3", "3 Juno"), ("10", "10 Hygiea"), ("243", "243 Ida"), ("253", "253 Mathilde")])),
    ("jenkins", "plugins.jenkins.io", "https://plugins.jenkins.io/", True,
     ("version", "On the Jenkins plugin index (https://plugins.jenkins.io/), what is the current version of the plugin with ID '{}'? Return only the version.",
      "Reply with just the current version of the Jenkins plugin {} from plugins.jenkins.io.",
      [(k, k) for k in ("git", "matrix-auth", "mailer", "workflow-aggregator", "blueocean")]),
     ("core", "On the Jenkins plugin index (https://plugins.jenkins.io/), which minimum Jenkins version does the plugin with ID '{}' require? Return only the version.",
      "What Jenkins core version is needed for {}, per plugins.jenkins.io? Version only.",
      [(k, k) for k in ("docker-workflow", "git", "credentials", "kubernetes")])),
    ("terraform", "registry.terraform.io", "https://registry.terraform.io/", True,
     ("version", "On the Terraform Registry (https://registry.terraform.io/), what is the latest version of the provider '{}'? Return only the version number.",
      "Newest version of the {} provider on registry.terraform.io? Version only.",
      [(k, k) for k in ("hashicorp/aws", "hashicorp/google", "hashicorp/random", "cloudflare/cloudflare", "hashicorp/kubernetes")]),
     ("published", "On the Terraform Registry (https://registry.terraform.io/), on what date was the latest version of the provider '{}' published? Return only the date.",
      "When was the current release of the {} provider published on registry.terraform.io? Date only.",
      [(k, k) for k in ("hashicorp/random", "hashicorp/tls", "hashicorp/null", "integrations/github")])),
    ("cdnjs", "cdnjs.com", "https://cdnjs.com/libraries", False,
     ("version", "On cdnjs (https://cdnjs.com/), what is the current version of the library '{}'? Return only the version number.",
      "Just the version of {} that cdnjs.com shows, please.",
      [(k, k) for k in ("vue", "lodash.js", "three.js", "Chart.js", "axios")]),
     ("license", "On cdnjs (https://cdnjs.com/), what license is listed for the library '{}'? Return only the license.",
      "cdnjs.com lists which license for {}? License only.",
      [(k, k) for k in ("d3", "jquery", "video.js", "highlight.js")])),
    ("worldometer", "worldometers.info", "https://www.worldometers.info/world-population/population-by-country/", False,
     ("age", "In the Worldometer countries-by-population table, what median age is listed for {}? Return only the number.",
      "Worldometer's population-by-country table: median age of {}? Number only.",
      [(k, k) for k in ("Japan", "Niger", "Brazil", "Italy", "Egypt")]),
     ("land", "In the Worldometer countries-by-population table, what land area in km² is listed for {}? Return only the number.",
      "How many square km of land does Worldometer's population-by-country table give for {}? Number only.",
      [(k, k) for k in ("Kenya", "Sweden", "Peru", "Vietnam")])),
    ("opam", "opam.ocaml.org", "https://opam.ocaml.org/packages/", False,
     ("version", "On opam (https://opam.ocaml.org/), what is the latest version of the OCaml package '{}'? Return only the version.",
      "What's the current version of {} on opam.ocaml.org? Version only.",
      [(k, k) for k in ("dune", "lwt", "yojson", "menhir", "cmdliner")]),
     ("license", "On opam (https://opam.ocaml.org/), what license is listed for the OCaml package '{}'? Return only the license.",
      "Give only the license opam.ocaml.org lists for {}.",
      [(k, k) for k in ("lwt", "yojson", "cmdliner", "re")])),
    ("vcpkg", "vcpkg.io", "https://vcpkg.io/en/packages", False,
     ("version", "On vcpkg.io, what version is listed for the package '{}'? Return only the version.",
      "Which version of {} does vcpkg.io list? Version only.",
      [(k, k) for k in ("zlib", "fmt", "curl", "sqlite3", "spdlog")]),
     ("license", "On vcpkg.io, what license is listed for the package '{}'? Return only the license expression.",
      "State just the license vcpkg.io shows for {}.",
      [(k, k) for k in ("curl", "fmt", "catch2", "libpng")])),
    ("stackage", "stackage.org", "https://www.stackage.org/", True,
     ("lts", "On Stackage (https://www.stackage.org/), which version of the package '{}' is in the current LTS Haskell snapshot? Return only the version.",
      "Current LTS Haskell on stackage.org ships which version of {}? Version only.",
      [(k, k) for k in ("aeson", "text", "lens", "conduit", "warp")]),
     ("hackage", "On Stackage (https://www.stackage.org/), what does the package page for '{}' show as 'Latest on Hackage'? Return only the version.",
      "Per the stackage.org page of {}, what's the latest version on Hackage? Version only.",
      [(k, k) for k in ("aeson", "lens", "servant", "persistent")])),
    ("anaconda", "anaconda.org", "https://anaconda.org/conda-forge/repo", True,
     ("version", "On anaconda.org, what is the latest version of the conda-forge package '{}'? Return only the version number.",
      "conda-forge's newest {} according to anaconda.org? Version only.",
      [(k, k) for k in ("pandas", "requests", "flask", "seaborn", "click")]),
     ("license", "On anaconda.org, what license is listed for the conda-forge package '{}'? Return only the license.",
      "What license does anaconda.org list for conda-forge's {}? License only.",
      [(k, k) for k in ("pandas", "requests", "seaborn", "tqdm")])),
]


def build_tasks() -> list[dict]:
    tasks: list[dict] = []
    for n, (site, host, start, dynamic, a, b) in enumerate(SITES, 1):
        sid = f"v3_{n:02d}_{site}"

        def add(phase: str, i: int, kind: str, spec: tuple, idx: int) -> None:
            field, plain, reworded, pairs = spec
            key, label = pairs[idx]
            prompt = (reworded if "reworded" in kind else plain).format(label)
            tasks.append({
                "id": f"{sid}_{'learn' if phase == 'learn' else 'sib'}_{i}", "site_id": sid, "site_host": host,
                "start_url": start, "phase": phase, "kind": kind, "dynamic": dynamic, "task": prompt,
                "oracle": {"site": site, "field": field, "key": key},
            })

        for i, (spec, idx) in enumerate([(a, 0), (a, 1), (a, 2), (b, 0), (b, 1)], 1):
            add("learn", i, "learn", spec, idx)
        for i, (kind, spec, idx) in enumerate([
            ("reworded", a, 0), ("sibling", a, 3), ("sibling", b, 2),
            ("reworded_sibling", b, 3), ("reworded_sibling", a, 4),
        ], 1):
            add("sibling", i, kind, spec, idx)
    assert len(tasks) == 200 and len({t["id"] for t in tasks}) == 200
    return tasks


def main() -> None:
    out = Path(__file__).resolve().parent
    tasks = build_tasks()
    cache: dict = {}
    bad: list[str] = []
    with sync_playwright() as p:
        browser = p.chromium.launch()
        rendered: dict[str, str] = {}
        raw: dict[str, str] = {}
        for t in tasks:
            o = t["oracle"]
            try:
                truth = fetch_ground_truth(o, page_cache=cache)
                url = page_url(o)
                shown = [str(x).lower() for x in (truth["expected"], *truth["aliases"])]
                if url not in rendered:
                    page = browser.new_page()
                    page.goto(url, wait_until="domcontentloaded", timeout=45000)
                    for _ in range(12):
                        page.wait_for_timeout(1000)
                        text = _squash(page.inner_text("body")).lower()
                        if any(s in text for s in shown):
                            break
                    rendered[url] = text
                    page.close()
                    raw[url] = _squash(httpx.get(url, follow_redirects=True, timeout=45, headers=_HEADERS).text).lower()
                if not any(s in rendered[url] for s in shown):
                    bad.append(f"{t['id']}: {truth['expected']!r} not visible on {url}")
                t["client_rendered"] = not any(s in raw[url] for s in shown)
                print(f"{t['id']:26s} js={int(t['client_rendered'])} {truth['expected'][:60]!r}", flush=True)
            except Exception as exc:  # noqa: BLE001
                bad.append(f"{t['id']}: {type(exc).__name__}: {str(exc)[:160]}")
        browser.close()
    js_sites = {t["site_id"] for t in tasks if sum(u.get("client_rendered", False) for u in tasks if u["site_id"] == t["site_id"]) > 5}
    for t in tasks:
        t["client_rendered"] = t["site_id"] in js_sites  # whole-site flag, so reports can slice by it
    if bad:
        print(f"\nNOT FROZEN, {len(bad)} bad task(s):", *bad, sep="\n  ")
        sys.exit(1)
    (out / "tasks.json").write_bytes((json.dumps(tasks, indent=2, ensure_ascii=False) + "\n").encode("utf-8"))
    lines = [f"{hashlib.sha256((out / f).read_bytes()).hexdigest()}  {f}" for f in ("tasks.json", "oracle.py")]
    (out / "MANIFEST.sha256").write_bytes(("\n".join(lines) + "\n").encode())
    print("\nFROZEN", *lines, sep="\n")


if __name__ == "__main__":
    main()
