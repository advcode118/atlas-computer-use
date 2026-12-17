"""Build, validate and SHA-256 freeze blind_v4 (20 unseen sites x 10 tasks).

Same shape and freeze check as blind_v3: two question types per site, and a task is frozen only if its
canonical page, opened in a real browser, visibly shows the expected answer.
Run: python benchmarks/blind_v4/build_suite.py [--check site,site]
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

from benchmarks.blind_v4.oracle import _HEADERS, _squash, fetch_ground_truth, page_url  # noqa: E402


def same(*ks: str) -> list[tuple[str, str]]:
    return [(k, k) for k in ks]


# (site, host, start_url, (field, phrasing, reworded phrasing, 5 (key, label) pairs), (field, phrasing, reworded, 4 pairs))
# Order: learn = A1 A2 A3 B1 B2; sibling = reworded A1, A4, B3, reworded B4, reworded A5
SITES = [
    ("fedora", "packages.fedoraproject.org", "https://packages.fedoraproject.org/",
     ("version", "On Fedora Packages (https://packages.fedoraproject.org/), what is the stable version of the package '{}' in Fedora 44? Include the release part. Return only the version.",
      "Which {} build is stable in Fedora 44, according to packages.fedoraproject.org? Full version string only.", same("bash", "nano", "tmux", "rsync", "zsh")),
     ("license", "On Fedora Packages (https://packages.fedoraproject.org/), what license is listed for the package '{}'? Return only the license.",
      "State the license packages.fedoraproject.org gives for {}, nothing more.", same("wget2", "nano", "jq", "htop"))),
    ("scryfall", "scryfall.com", "https://scryfall.com/",
     ("artist", "On Scryfall (https://scryfall.com/), who illustrated the Magic card {}? Return only the artist's name.",
      "Name the artist Scryfall credits for {}. Name only.",
      [("lea/161/lightning-bolt", "Lightning Bolt from Limited Edition Alpha (LEA #161)"), ("lea/47/ancestral-recall", "Ancestral Recall from Limited Edition Alpha (LEA #47)"),
       ("lea/210/llanowar-elves", "Llanowar Elves from Limited Edition Alpha (LEA #210)"), ("lea/54/counterspell", "Counterspell from Limited Edition Alpha (LEA #54)"),
       ("lea/40/swords-to-plowshares", "Swords to Plowshares from Limited Edition Alpha (LEA #40)")]),
     ("type", "On Scryfall (https://scryfall.com/), what is the full type line of the Magic card {}? Return only the type line.",
      "Type line of {}, as scryfall.com shows it? Type line only.",
      [("lea/174/shivan-dragon", "Shivan Dragon from Limited Edition Alpha (LEA #174)"), ("lea/39/serra-angel", "Serra Angel from Limited Edition Alpha (LEA #39)"),
       ("lea/232/black-lotus", "Black Lotus from Limited Edition Alpha (LEA #232)"), ("lea/161/lightning-bolt", "Lightning Bolt from Limited Edition Alpha (LEA #161)")])),
    ("greasyfork", "greasyfork.org", "https://greasyfork.org/en",
     ("version", "On Greasy Fork (https://greasyfork.org/), what is the current version of the script with ID {}? Return only the version.",
      "Script {} on greasyfork.org: which version is up now? Version only.", same("1682", "23772", "438684", "4881", "24204")),
     ("license", "On Greasy Fork (https://greasyfork.org/), what license is listed for the script with ID {}? Return only the license as listed.",
      "greasyfork.org script {} is under which license? As listed, nothing else.", same("438684", "1682", "12179", "27520"))),
    ("cve", "cve.org", "https://www.cve.org/",
     ("published", "On CVE.org (https://www.cve.org/), on what date was the record {} published? Return only the date.",
      "When did cve.org publish {}? Date only.", same("CVE-2021-44228", "CVE-2014-0160", "CVE-2019-0708", "CVE-2017-5638", "CVE-2018-7600")),
     ("cna", "On CVE.org (https://www.cve.org/), which organisation is the CNA for the record {}? Return only the name.",
      "Name the CNA behind {} on cve.org. Name only.", same("CVE-2021-34527", "CVE-2021-44228", "CVE-2022-22965", "CVE-2014-0160"))),
    ("guix", "packages.guix.gnu.org", "https://packages.guix.gnu.org/",
     ("version", "On the GNU Guix package browser (https://packages.guix.gnu.org/), what version of the package '{}' is listed? Return only the version.",
      "packages.guix.gnu.org has {} at which version? Version only.", same("emacs", "htop", "nano", "tmux", "jq")),
     ("license", "On the GNU Guix package browser (https://packages.guix.gnu.org/), what license is listed for the package '{}'? Return only the license.",
      "Tell me just the license packages.guix.gnu.org lists for {}.", same("wget", "tmux", "ripgrep", "htop"))),
    ("rba", "rba.gov.au", "https://www.rba.gov.au/statistics/frequency/exchange-rates.html",
     ("latest", "On the Reserve Bank of Australia exchange rates page, what is the most recent rate shown for the {} (units per Australian dollar)? Return only the number.",
      "RBA exchange rates table: newest listed value for the {}? Number only.",
      same("United States dollar", "Japanese yen", "European euro", "Swiss franc", "Indian rupee")),
     ("oldest", "On the Reserve Bank of Australia exchange rates page, what rate is shown for the {} in the earliest date column of the table? Return only the number.",
      "In the RBA exchange rates table, what did the {} stand at on the first date listed? Number only.",
      same("New Zealand dollar", "Thai baht", "Singapore dollar", "South Korean won"))),
    ("snapcraft", "snapcraft.io", "https://snapcraft.io/",
     ("version", "On Snapcraft (https://snapcraft.io/), what version of the snap '{}' is in the latest/stable channel for amd64? Return only the version.",
      "Which version of {} does snapcraft.io serve from latest/stable (amd64)? Version only.", same("firefox", "vlc", "blender", "gimp", "thunderbird")),
     ("license", "On Snapcraft (https://snapcraft.io/), what license is shown for the snap '{}'? Return only the license.",
      "snapcraft.io lists {} under what license? License only.", same("firefox", "gimp", "juju", "lxd"))),
    ("elpa", "elpa.gnu.org", "https://elpa.gnu.org/packages/",
     ("version", "On GNU ELPA (https://elpa.gnu.org/packages/), what is the latest version of the package '{}'? Return only the version.",
      "Latest {} on GNU ELPA (elpa.gnu.org)? Version only.", same("org", "vertico", "consult", "marginalia", "corfu")),
     ("released", "On GNU ELPA (https://elpa.gnu.org/packages/), on what date was the latest version of the package '{}' released? Return only the date.",
      "When did {}'s newest release land on elpa.gnu.org? Date only.", same("eglot", "cape", "ef-themes", "denote"))),
    ("bioconductor", "bioconductor.org", "https://bioconductor.org/packages/release/bioc/",
     ("version", "On Bioconductor (https://bioconductor.org/), what is the version of the package '{}' in the current release? Return only the version.",
      "Bioconductor's current release ships which version of {}? Version only.", same("DESeq2", "limma", "edgeR", "GenomicRanges", "Biobase")),
     ("license", "On Bioconductor (https://bioconductor.org/), what license is listed for the package '{}' in the current release? Return only the license.",
      "Give the license shown for {} on bioconductor.org (release), nothing else.", same("ggtree", "IRanges", "clusterProfiler", "Biostrings"))),
    ("chocolatey", "community.chocolatey.org", "https://community.chocolatey.org/packages",
     ("version", "On the Chocolatey Community Repository (https://community.chocolatey.org/), what is the current version of the package '{}'? Return only the version.",
      "Current {} package version at community.chocolatey.org? Version only.", same("git", "7zip", "vlc", "putty", "winscp")),
     ("author", "On the Chocolatey Community Repository (https://community.chocolatey.org/), who is listed as the Software Author of the package '{}'? Return only the author.",
      "Who does community.chocolatey.org name as software author for {}? Author only.", same("git", "7zip", "putty", "winscp"))),
    ("genenames", "genenames.org", "https://www.genenames.org/",
     ("location", "On the HGNC site (https://www.genenames.org/), what is the chromosomal location of the human gene {}? Return only the location.",
      "Where on the chromosomes does genenames.org place {}? Cytogenetic location only.",
      [("HGNC:1100", "BRCA1 (HGNC:1100)"), ("HGNC:11998", "TP53 (HGNC:11998)"), ("HGNC:3236", "EGFR (HGNC:3236)"), ("HGNC:7553", "MYC (HGNC:7553)"), ("HGNC:6407", "KRAS (HGNC:6407)")]),
     ("name", "On the HGNC site (https://www.genenames.org/), what is the approved name of the human gene {}? Return only the name.",
      "What full approved name does genenames.org give {}? Name only.",
      [("HGNC:1884", "CFTR (HGNC:1884)"), ("HGNC:613", "APOE (HGNC:613)"), ("HGNC:6081", "INS (HGNC:6081)"), ("HGNC:4851", "HTT (HGNC:4851)")])),
    ("dlang", "code.dlang.org", "https://code.dlang.org/",
     ("version", "On the D package registry (https://code.dlang.org/), what is the latest version of the package '{}'? Return only the version.",
      "code.dlang.org's newest {}? Version only.", same("vibe-d", "mir-algorithm", "dpp", "dub", "unit-threaded")),
     ("license", "On the D package registry (https://code.dlang.org/), what license is listed for the package '{}'? Return only the license.",
      "Which license is on {}'s code.dlang.org page? License only.", same("vibe-d", "dpp", "mir-ion", "silly"))),
    ("pkgsrc", "pkgsrc.se", "https://pkgsrc.se/",
     ("version", "On pkgsrc.se, what is the current version of the package {}? Return only the version.",
      "pkgsrc.se shows {} at what version? Version only.", same("editors/vim", "editors/nano", "www/curl", "net/rsync", "shells/zsh")),
     ("maintainer", "On pkgsrc.se, who is listed as the maintainer of the package {}? Return only the maintainer.",
      "Per pkgsrc.se, who maintains {}? Maintainer only.", same("editors/vim", "www/nginx", "lang/ruby", "www/firefox"))),
    ("gentoo", "packages.gentoo.org", "https://packages.gentoo.org/",
     ("description", "On Gentoo Packages (https://packages.gentoo.org/), what is the short description of the package {}? Return only the description.",
      "Quote the one-line description packages.gentoo.org shows for {}. Nothing else.", same("app-editors/vim", "app-misc/tmux", "sys-process/htop", "app-misc/jq", "net-misc/rsync")),
     ("homepage", "On Gentoo Packages (https://packages.gentoo.org/), what homepage URL is shown for the package {}? Return only the URL.",
      "Which homepage does packages.gentoo.org link for {}? URL only.", same("app-editors/nano", "app-shells/fish", "sys-apps/ripgrep", "app-misc/jq"))),
    ("peeringdb", "peeringdb.com", "https://www.peeringdb.com/",
     ("prefixes", "On PeeringDB (https://www.peeringdb.com/), how many IPv4 prefixes are listed for the network with ASN {}? Return only the number.",
      "AS{} on peeringdb.com: what is its IPv4 prefix count? Number only.", same("15169", "13335", "32934", "2906", "8075")),
     ("ratio", "On PeeringDB (https://www.peeringdb.com/), what traffic ratio is listed for the network with ASN {}? Return only the ratio as listed.",
      "peeringdb.com describes AS{}'s traffic ratio as what? As listed, nothing else.", same("6939", "16509", "20940", "54113"))),
    ("juliahub", "juliahub.com", "https://juliahub.com/ui/Packages",
     ("version", "On JuliaHub (https://juliahub.com/ui/Packages), what is the current version of the Julia package '{}' in the General registry? Return only the version.",
      "Which version of {} (General registry) does juliahub.com show? Version only.", same("DataFrames", "Plots", "Flux", "JuMP", "CSV")),
     ("license", "On JuliaHub (https://juliahub.com/ui/Packages), what license is shown for the Julia package '{}' in the General registry? Return only the license.",
      "What license does juliahub.com display for {} (General registry)? License only.", same("JuMP", "Plots", "HTTP", "Graphs"))),
    ("spi", "swiftpackageindex.com", "https://swiftpackageindex.com/",
     ("release", "On the Swift Package Index (https://swiftpackageindex.com/), what is the latest release of {}? Return only the version.",
      "Latest release of {} per swiftpackageindex.com? Version only.", same("apple/swift-nio", "apple/swift-collections", "Alamofire/Alamofire", "vapor/vapor", "apple/swift-log")),
     ("license", "On the Swift Package Index (https://swiftpackageindex.com/), what license is shown for {}? Return only the license.",
      "swiftpackageindex.com says {} is under which license? License only.", same("vapor/vapor", "apple/swift-nio", "Alamofire/Alamofire", "pointfreeco/swift-composable-architecture"))),
    ("mathgen", "genealogy.math.ndsu.nodak.edu", "https://www.genealogy.math.ndsu.nodak.edu/",
     ("year", "On the Mathematics Genealogy Project (https://www.genealogy.math.ndsu.nodak.edu/), in what year did the mathematician with ID {} receive their doctorate? Return only the year.",
      "Mathematics Genealogy Project, ID {}: what year was the doctorate? Year only.", same("18231", "7298", "6967", "8014", "18232")),
     ("advisor", "On the Mathematics Genealogy Project (https://www.genealogy.math.ndsu.nodak.edu/), who is listed as the first advisor of the mathematician with ID {}? Return only the name.",
      "Who was the first advisor of Mathematics Genealogy Project ID {}? Name only.", same("7298", "18231", "8014", "6967"))),
    ("conan", "conan.io", "https://conan.io/center",
     ("version", "On ConanCenter (https://conan.io/center), what is the latest version of the recipe '{}'? Return only the version.",
      "ConanCenter (conan.io) has {} at which version? Version only.", same("fmt", "spdlog", "boost", "openssl", "catch2")),
     ("license", "On ConanCenter (https://conan.io/center), what license is shown for the recipe '{}'? Return only the license.",
      "Which license does conan.io/center show for {}? License only.", same("boost", "fmt", "gtest", "openssl"))),
    ("usgs", "earthquake.usgs.gov", "https://earthquake.usgs.gov/earthquakes/",
     ("magnitude", "On the USGS earthquake site (https://earthquake.usgs.gov/), what magnitude is shown for the event with ID {}? Return only the number.",
      "earthquake.usgs.gov event {}: what magnitude? Number only.", same("us6000jllz", "ci38457511", "us2000ahv0", "us6000m0xl", "us7000pn9s")),
     ("depth", "On the USGS earthquake site (https://earthquake.usgs.gov/), what depth in km is shown for the event with ID {}? Return only the number.",
      "How deep (km) was event {} according to earthquake.usgs.gov? Number only.", same("us20002926", "us2000ahv0", "us6000f65h", "ci38457511"))),
]


def build_tasks() -> list[dict]:
    tasks: list[dict] = []
    for n, (site, host, start, a, b) in enumerate(SITES, 1):
        sid = f"v4_{n:02d}_{site}"

        def add(phase: str, i: int, kind: str, spec: tuple, idx: int) -> None:
            field, plain, reworded, pairs = spec
            key, label = pairs[idx]
            tasks.append({
                "id": f"{sid}_{'learn' if phase == 'learn' else 'sib'}_{i}", "site_id": sid, "site_host": host,
                "start_url": start, "phase": phase, "kind": kind, "task": (reworded if "reworded" in kind else plain).format(label),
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
    only = set(sys.argv[2].split(",")) if sys.argv[1:2] == ["--check"] else None
    tasks = [t for t in build_tasks() if only is None or t["oracle"]["site"] in only]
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
                print(f"{t['id']:30s} js={int(t['client_rendered'])} {o['key'][:24]:24s} {truth['expected'][:70]!r}", flush=True)
            except Exception as exc:  # noqa: BLE001
                bad.append(f"{t['id']}: {type(exc).__name__}: {str(exc)[:160]}")
        browser.close()
    js_sites = {t["site_id"] for t in tasks if sum(u.get("client_rendered", False) for u in tasks if u["site_id"] == t["site_id"]) > 5}
    for t in tasks:
        t["client_rendered"] = t["dynamic"] = t["site_id"] in js_sites  # whole-site flag, so reports can slice by it
    print("\nclient-rendered sites:", sorted(js_sites))
    if bad or only:
        print(f"\nNOT FROZEN, {len(bad)} bad task(s):", *bad, sep="\n  ")
        sys.exit(1)
    (out / "tasks.json").write_bytes((json.dumps(tasks, indent=2, ensure_ascii=False) + "\n").encode("utf-8"))
    lines = [f"{hashlib.sha256((out / f).read_bytes()).hexdigest()}  {f}" for f in ("tasks.json", "oracle.py")]
    (out / "MANIFEST.sha256").write_bytes(("\n".join(lines) + "\n").encode())
    print("\nFROZEN", *lines, sep="\n")


if __name__ == "__main__":
    main()
