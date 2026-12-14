"""Host-only registration of a new, deliberately narrow documentation navigation panel.

Before running any model, draw three different linked sections per root by
SHA256 order. A gold task is an ordinary public document whose section name
is both its menu label and its HTML H1. No model, browser, route matcher or
runtime result is consulted. Never substitute failed tasks after registration.
Only public task definitions (not page contents) go in the host manifest.
"""
from __future__ import annotations

import argparse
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

# Second, disjoint cohort. Stop after ten qualifying roots, in this order.
# Retain the registration counts for every rejected index. No runtime outcome,
# route availability, heading accessibility or site timing enters selection.
EXTERNAL = {
    "aiohttp": "https://docs.aiohttp.org/en/stable/",
    "attrs": "https://www.attrs.org/en/stable/",
    "black": "https://black.readthedocs.io/en/stable/",
    "celery": "https://docs.celeryq.dev/en/stable/",
    "coverage": "https://coverage.readthedocs.io/en/latest/",
    "mypy": "https://mypy.readthedocs.io/en/stable/",
    "pillow": "https://pillow.readthedocs.io/en/stable/",
    "rich": "https://rich.readthedocs.io/en/stable/",
    "scrapy": "https://docs.scrapy.org/en/latest/",
    "setuptools": "https://setuptools.pypa.io/en/latest/",
    "sqlalchemy": "https://docs.sqlalchemy.org/en/20/",
    "virtualenv": "https://virtualenv.pypa.io/en/latest/",
    "werkzeug": "https://werkzeug.palletsprojects.com/en/stable/",
    "wheel": "https://wheel.readthedocs.io/en/stable/",
    "wtforms": "https://wtforms.readthedocs.io/en/stable/",
}
SECOND = MANIFEST.with_name("docs_panel_v2.json")

# Final confirmation cohort: same draw, distinct projects. Do not redraw it
# or select a different cohort based on model performance.
CONFIRMATION = {
    "aiosqlite": "https://aiosqlite.omnilib.dev/en/stable/",
    "alembic": "https://alembic.sqlalchemy.org/en/latest/",
    "arrow": "https://arrow.readthedocs.io/en/latest/",
    "babel": "https://babel.pocoo.org/en/latest/",
    "blinker": "https://blinker.readthedocs.io/en/stable/",
    "cachetools": "https://cachetools.readthedocs.io/en/latest/",
    "charset_normalizer": "https://charset-normalizer.readthedocs.io/en/latest/",
    "cryptography": "https://cryptography.io/en/latest/",
    "dateutil": "https://dateutil.readthedocs.io/en/stable/",
    "filelock": "https://py-filelock.readthedocs.io/en/latest/",
    "h11": "https://h11.readthedocs.io/en/latest/",
    "html5lib": "https://html5lib.readthedocs.io/en/latest/",
    "hypothesis": "https://hypothesis.readthedocs.io/en/latest/",
    "importlib_metadata": "https://importlib-metadata.readthedocs.io/en/latest/",
    "more_itertools": "https://more-itertools.readthedocs.io/en/stable/",
    "networkx": "https://networkx.org/documentation/stable/",
    "paramiko": "https://docs.paramiko.org/en/stable/",
    "pygments": "https://pygments.org/docs/",
    "redis": "https://redis.readthedocs.io/en/stable/",
    "tornado": "https://www.tornadoweb.org/en/stable/",
    "traitlets": "https://traitlets.readthedocs.io/en/stable/",
    # Pre-model reserve extension: the original 21 contained only eight
    # qualifying directories. Their full registration is frozen at 71d1de94.
    "ansible_lint": "https://ansible.readthedocs.io/projects/lint/",
    "anyio": "https://anyio.readthedocs.io/en/stable/",
    "boto3": "https://boto3.amazonaws.com/v1/documentation/api/latest/",
    "cffi": "https://cffi.readthedocs.io/en/latest/",
    "flask_sqlalchemy": "https://flask-sqlalchemy.palletsprojects.com/en/stable/",
    "fsspec": "https://filesystem-spec.readthedocs.io/en/latest/",
    "marshmallow": "https://marshmallow.readthedocs.io/en/stable/",
    "packaging_api": "https://packaging.pypa.io/en/stable/",
    "pyinstaller": "https://pyinstaller.org/en/stable/",
    "readthedocs": "https://docs.readthedocs.io/en/stable/",
    "tox": "https://tox.wiki/en/latest/",
    "websockets": "https://websockets.readthedocs.io/en/stable/",
}
PANELS = {
    "v1": (ROOTS, MANIFEST),
    "v2": (EXTERNAL, SECOND),
    "v3": (CONFIRMATION, MANIFEST.with_name("docs_panel_v3.json")),
}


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


def workload(version="v1"):
    roots, path = PANELS[version]
    manifest = json.loads(path.read_text(encoding="utf8"))
    ready = [name for name in manifest if len(manifest[name]["cases"]) == 3]
    if list(manifest) != list(roots)[:len(manifest)] or len(ready) != 10:
        raise ValueError("Incomplete registration: do not run a selected subset")
    for name in ready:
        yield name, roots[name], "Open documentation for {}", manifest[name]["cases"]


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--version", choices=PANELS, required=True)
    args = parser.parse_args()
    roots, path = PANELS[args.version]
    if path.exists():
        raise SystemExit("Panel already registered")
    panel = {}
    for site, root in roots.items():
        panel[site] = register(root)
        print(site, panel[site]["examined"], len(panel[site]["cases"]), flush=True)
        if sum(len(v["cases"]) == 3 for v in panel.values()) == 10:
            break
    with path.open("x", encoding="utf8") as f:
        json.dump(panel, f, ensure_ascii=True, indent=2)
        f.write("\n")
