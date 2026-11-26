"""Per-site first-visit settings: where to start, what to stay inside, what to type into search boxes.

This is the only site-specific input. It mirrors Spider's `--input query=lamp`: a person (or an agent) says where
to start and gives a sample value. Everything else is discovered.
"""
from __future__ import annotations

import ipaddress
import json
import os
import re
import tempfile
from pathlib import Path
from urllib.parse import quote, urlparse, urlunparse

from .store import DATA_ROOT, data_root

SITES = {
    "books.toscrape.com": {
        "base_url": "https://books.toscrape.com/",
        "seeds": ["https://books.toscrape.com/index.html"],
        "allow": r"^https://books\.toscrape\.com/",
        "deny": r"\.(jpg|png|css|js)$",
        "max_pages": 34,
        "per_shape": 5,
        "probe_terms": [],
        "delay_s": 0.5,
    },
    "en.wikipedia.org": {
        "base_url": "https://en.wikipedia.org/",
        "seeds": [
            "https://en.wikipedia.org/wiki/Main_Page",
            "https://en.wikipedia.org/wiki/Ada_Lovelace",
            "https://en.wikipedia.org/wiki/Category:English_mathematicians",
            "https://en.wikipedia.org/wiki/Python_(programming_language)",
            "https://en.wikipedia.org/wiki/Tokyo",
        ],
        "allow": r"^https://en\.wikipedia\.org/wiki/",
        # Keep articles, categories and the main page; skip meta namespaces, talk pages and file pages.
        "deny": r"/wiki/(Special|Talk|User|User_talk|Wikipedia|Wikipedia_talk|File|File_talk|Help|Help_talk|Template|Template_talk|Portal|Portal_talk|Module|Draft|MediaWiki|Category_talk|TimedText)[:]|[?&](action|oldid|diff|printable)=",
        "max_pages": 30,
        "per_shape": 12,
        # one exact title (redirects to the article) + two free-text queries (land on a results page)
        "probe_terms": ["Alan Turing", "history of chess openings", "largest desert lakes"],
        "delay_s": 1.0,
    },
}


# --- Generic sites (e.g. the CU dev3 set): config derived from a start URL, no site-specific hints. ---
GENERIC_PROBE_TERMS = ["getting started", "install", "test"]  # neutral, NOT taken from any task
DEFAULT_DENY = (r"(?i)/(log-?in|log-?out|sign-?in|sign-?up|register|account|cart|checkout|admin|edit|delete|"
                r"subscribe|unsubscribe|password)(/|$|\?)|[?&](action=edit|replytocom|share)=|"
                r"\.(pdf|zip|gz|tgz|tar|exe|dmg|msi|deb|rpm|jpg|jpeg|png|gif|svg|webp|mp4|mp3|css|js|xml|json|txt)(\?|$)|^mailto:")
_AUTO_DIR = DATA_ROOT / "data" / "sites_auto"
_AUTO_DIR_AT_IMPORT = _AUTO_DIR
_SITE_KEY_RE = re.compile(r"^[A-Za-z0-9._:#@\[\]-]+$")


def _auto_dir() -> Path:
    return Path(_AUTO_DIR) if _AUTO_DIR != _AUTO_DIR_AT_IMPORT else data_root() / "data" / "sites_auto"


def _host_without_port(host_or_netloc: str) -> str:
    host = (host_or_netloc or "").strip().lower().rsplit("@", 1)[-1]
    try:
        ipaddress.ip_address(host.strip("[]"))
        return host.strip("[]")
    except ValueError:
        pass
    if host.startswith("[") and "]" in host:
        return host[1:host.find("]")]
    if host.count(":") == 1:
        name, port = host.rsplit(":", 1)
        if port.isdigit():
            return name
    return host


def registrable(host: str) -> str:
    """Best-effort registrable domain. IP addresses are atomic hosts, never dotted suffixes."""
    host = _host_without_port(host)
    try:
        ipaddress.ip_address(host)
        return host
    except ValueError:
        pass
    parts = [p for p in host.split(".") if p]
    if len(parts) <= 2:
        return ".".join(parts)
    two_level = {"co.uk", "ac.uk", "org.uk", "gov.uk", "com.au", "co.jp", "co.nz"}
    return ".".join(parts[-3:]) if ".".join(parts[-2:]) in two_level else ".".join(parts[-2:])


def _host_port(netloc: str) -> tuple[str, str | None, str]:
    """(host, port, host as written in a URL) for a userinfo-free netloc."""
    netloc = (netloc or "").lower()
    if netloc.startswith("[") and "]" in netloc:
        end = netloc.find("]")
        host, rest = netloc[1:end], netloc[end + 1:]
        port = rest[1:] if rest.startswith(":") and rest[1:].isdigit() else None
        return host, port, f"[{host}]"
    if netloc.count(":") == 1:
        host, port = netloc.rsplit(":", 1)
        if port.isdigit():
            return host, port, host
    return _host_without_port(netloc), None, _host_without_port(netloc)


def _netloc_pattern(netloc: str) -> str:
    host, port, written = _host_port(netloc)
    try:
        ipaddress.ip_address(host)
        host_pat = re.escape(written)
    except ValueError:
        reg = registrable(host)
        host_pat = re.escape(reg) if "." not in reg else rf"([a-z0-9-]+\.)*{re.escape(reg)}"
    return host_pat + (re.escape(f":{port}") if port else "")


def site_key(start_url: str) -> str:
    """Host[:port] for a start URL, with any credentials in the userinfo part removed."""
    return urlparse(start_url).netloc.rsplit("@", 1)[-1].lower()


def auto_config(start_url: str, max_pages: int = 60) -> dict:
    p = urlparse(start_url)
    key = site_key(start_url)
    host = _netloc_pattern(key)
    seed = urlunparse((p.scheme, key, p.path, p.params, p.query, p.fragment))
    return {
        "base_url": f"{p.scheme}://{key}/",
        "seeds": [seed],
        "allow": rf"^https?://{host}(/|$)",
        "deny": DEFAULT_DENY,
        "max_pages": max_pages,
        "per_shape": 10,
        "probe_terms": GENERIC_PROBE_TERMS,
        "delay_s": 0.7,
        "auto": True,
    }


def validate_site_key(site: str) -> str:
    """Return a safe site key, or reject names that are unsafe as one filename component."""
    if (not isinstance(site, str) or not site or ".." in site or "\x00" in site
            or not _SITE_KEY_RE.fullmatch(site)):
        raise ValueError(f"unsafe site key: {site!r}")
    return site


def safe_site_filename(site: str) -> str:
    """Reversible Windows-safe filename form of a validated site key."""
    return quote(validate_site_key(site), safe="")


def _site_file(site: str) -> Path:
    return _auto_dir() / f"{safe_site_filename(site)}.json"


def _atomic_write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=path.name + ".", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
        os.replace(tmp, path)
    finally:
        try:
            os.remove(tmp)
        except FileNotFoundError:
            pass


def register(site: str, cfg: dict):
    """One file per site: parallel mappers must not race on a shared file."""
    validate_site_key(site)
    SITES[site] = cfg
    _atomic_write(_site_file(site), json.dumps({**cfg, "_site": site}, indent=1))


if _AUTO_DIR.exists():
    for _f in _AUTO_DIR.glob("*.json"):
        try:
            _cfg = json.loads(_f.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError):
            continue
        if isinstance(_cfg, dict):
            _cfg = dict(_cfg)
            _site = _cfg.pop("_site", _f.stem)
            SITES.setdefault(_site, _cfg)
