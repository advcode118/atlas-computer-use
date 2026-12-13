"""Host-only registration of a new, deliberately narrow documentation navigation panel.

Before running any model, draw three different linked sections per root by
SHA256 order. A gold task is an ordinary public document whose section name
is both its menu label and its HTML H1. No model, browser, route matcher or
runtime result is consulted. Never substitute failed tasks after registration.
Only public task definitions (not page contents) go in the host manifest.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
from urllib.parse import urljoin

import httpx
from bs4 import BeautifulSoup

from atlas.compass.discovery import public_link
from atlas.compass.pageweb import _http_client

ROOTS = {
    "requests": "https://requests.readthedocs.io/en/latest/",
    "urllib3": "https://urllib3.readthedocs.io/en/stable/",
    "click": "https://click.palletsprojects.com/en/stable/",
    "flask": "https://flask.palletsprojects.com/en/stable/",
    "jinja": "https://jinja.palletsprojects.com/en/stable/",
    "sphinx": "https://www.sphinx-doc.org/en/master/",
    "pytest": "https://docs.pytest.org/en/stable/",
    "pip": "https://pip.pypa.io/en/stable/",
    "packaging": "https://packaging.python.org/en/latest/",
    # Original registration URL docs.pydantic.dev/latest/ returns HTTP 301.
    "pydantic": "https://pydantic.dev/docs/validation/latest/get-started/",
}
MANIFEST = Path(__file__).with_name("docs_panel_v1.json")


def html(url):
    client = _http_client()
    try:
        response = client.send(httpx.Request("GET", url, headers={"Accept": "text/html"}), follow_redirects=False)
        if (response.status_code == 200 and response.headers.get("content-type", "").startswith("text/html")
                and len(response.content) <= 2_000_000 and "refresh" not in response.headers):
            return BeautifulSoup(response.content, "html.parser")
    except httpx.HTTPError:
        pass
    finally:
        client.cookies.clear()
    return None


def label(tag):
    return " ".join(tag.get_text().split()).rstrip("\u00b6").strip()


def register(root):
    index = html(root)
    links = {}
    if index:
        for a in index.select("a[href]:not([download])"):
            url = urljoin(root, a["href"])
            if url != root and public_link(root, url) and label(a):
                links.setdefault(url, set()).add(label(a).casefold())
    cases = []
    examined = 0
    for url in sorted(links, key=lambda x: hashlib.sha256(x.encode()).digest())[:20]:
        examined += 1
        doc = html(url)
        if not doc or len(doc.select("h1")) != 1:
            continue
        title = label(doc.h1)
        if title.casefold() in links[url] and title not in [case[0] for case in cases]:
            cases.append([title, url, title])
            if len(cases) == 3:
                break
    return {"eligible_links": len(links), "examined": examined, "cases": cases}


def workload():
    manifest = json.loads(MANIFEST.read_text(encoding="utf8"))
    if set(manifest) != set(ROOTS) or any(len(v["cases"]) != 3 for v in manifest.values()):
        raise ValueError("Incomplete registration: do not run a selected subset")
    for name, root in ROOTS.items():
        yield name, root, "Open documentation for {}", manifest[name]["cases"]


if __name__ == "__main__":
    if MANIFEST.exists():
        raise SystemExit("Panel already registered")
    panel = {}
    for site, root in ROOTS.items():
        panel[site] = register(root)
        print(site, panel[site]["examined"], len(panel[site]["cases"]), flush=True)
    with MANIFEST.open("x", encoding="utf8") as f:
        json.dump(panel, f, ensure_ascii=True, indent=2)
        f.write("\n")
