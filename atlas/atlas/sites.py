"""Per-site first-visit settings: where to start, what to stay inside, what to type into search boxes.

This is the only site-specific input. It mirrors Spider's `--input query=lamp`: a person (or an agent) says where
to start and gives a sample value. Everything else is discovered.
"""

import json as _json
import os as _os
import re as _re
from pathlib import Path as _Path
from urllib.parse import urlparse as _urlparse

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
_AUTO = _Path(__file__).resolve().parent.parent / "data" / "sites_auto.json"
GENERIC_PROBE_TERMS = ["getting started", "install", "test"]  # neutral, NOT taken from any task
_DEFAULT_DENY_CORE = (r"(?i)/(log-?in|log-?out|sign-?in|sign-?up|register|account|cart|checkout|admin|edit|delete|"
                      r"subscribe|unsubscribe|password)(/|$|\?)|[?&](action=edit|replytocom|share)=|"
                      r"\.(pdf|zip|gz|tgz|tar|exe|dmg|msi|deb|rpm|jpg|jpeg|png|gif|svg|webp|mp4|mp3|css|js|xml|json)(\?|$)|^mailto:")
DEFAULT_DENY = (r"(?i)/(log-?in|log-?out|sign-?in|sign-?up|register|account|cart|checkout|admin|edit|delete|"
                r"subscribe|unsubscribe|password)(/|$|\?)|[?&](action=edit|replytocom|share)=|"
                r"\.(pdf|zip|gz|tgz|tar|exe|dmg|msi|deb|rpm|jpg|jpeg|png|gif|svg|webp|mp4|mp3|css|js|xml|json|txt)(\?|$)|^mailto:")


def is_plain_text_url(url: str) -> bool:
    """True when the URL path explicitly names a .txt document."""
    try:
        return _urlparse(url).path.lower().endswith(".txt")
    except ValueError:
        return False


def seed_denied(cfg: dict, url: str) -> bool:
    """Apply cfg['deny'] to an explicit task start_url seed, exempting .txt documents from DEFAULT_DENY
    while still rejecting sensitive paths (/login, /admin, ...) and non-text binary extensions."""
    deny = cfg.get("deny") or ""
    if not deny:
        return False
    if deny == DEFAULT_DENY and is_plain_text_url(url):
        return bool(_re.search(_DEFAULT_DENY_CORE, url))
    return bool(_re.search(deny, url))


# --- Windows-safe file names for site keys -------------------------------------------------------
# A site key is a host[:port] plus an optional "#auth-state" qualifier. On Windows a ":" inside a
# file name does not name a file at all: everything after it is an NTFS alternate data stream, so
# "crawl_127.0.0.1:8080.json" would write a hidden stream of a file called "crawl_127.0.0.1".
# Percent-encoding is injective (unlike replacing ":" with "_"), and escaping uppercase ASCII keeps
# distinct keys distinct on a case-insensitive filesystem.
_WINDOWS_FORBIDDEN = '<>"/\\|?*'
_WIN_RESERVED = frozenset(x.upper() for x in {"con", "prn", "aux", "nul"} |
                          {f"com{i}" for i in range(1, 10)} | {f"lpt{i}" for i in range(1, 10)})
_HEX_DIGITS = set("0123456789abcdefABCDEF")


def _percent_encode(ch: str) -> str:
    return "".join(f"%{b:02x}" for b in ch.encode("utf-8"))


def safe_site_filename(site: str) -> str:
    """A Windows-safe, case-safe, reversible file-name stem for a site key.

    Lowercase printable ASCII characters Windows accepts pass through unchanged (so ordinary
    hostnames such as ``example.com`` are unchanged). ``%``, ``:``, Windows-forbidden characters,
    control characters, uppercase ASCII, non-ASCII characters, and a trailing dot or space are
    percent-encoded as UTF-8 bytes. Reserved device stems have their first character encoded.
    """
    out = []
    trailing_start = len(site.rstrip(". "))
    for i, ch in enumerate(site):
        code = ord(ch)
        trailing_dot_space = i >= trailing_start and ch in (".", " ")
        unsafe = (ch in ("%", ":") or ch in _WINDOWS_FORBIDDEN or "A" <= ch <= "Z"
                  or code < 32 or code == 127 or code > 126 or trailing_dot_space)
        out.append(_percent_encode(ch) if unsafe else ch)
    encoded = "".join(out)
    if encoded.split(".", 1)[0].upper() in _WIN_RESERVED:
        encoded = _percent_encode(encoded[0]) + encoded[1:]
    return encoded


def site_key_from_filename(name: str) -> str:
    """The inverse of :func:`safe_site_filename`."""
    data = bytearray()
    i = 0
    while i < len(name):
        if (name[i] == "%" and i + 2 < len(name)
                and name[i + 1] in _HEX_DIGITS and name[i + 2] in _HEX_DIGITS):
            data.append(int(name[i + 1:i + 3], 16))
            i += 3
        else:
            data.extend(name[i].encode("utf-8"))
            i += 1
    return bytes(data).decode("utf-8")


def registrable(host: str) -> str:
    parts = host.split(".")
    two_level = {"co.uk", "ac.uk", "org.uk", "gov.uk", "com.au", "co.jp", "co.nz"}
    return ".".join(parts[-3:]) if ".".join(parts[-2:]) in two_level else ".".join(parts[-2:])


def spa_url_key(url: str) -> str:
    """URL identity with ordinary fragments stripped, preserving #/route and #!route as SPA locations."""
    p = _urlparse(url)
    fragment = p.fragment if p.fragment.startswith(("/", "!")) else ""
    return p._replace(fragment=fragment).geturl()


def host_parts(url_or_netloc: str) -> tuple[str, int | None] | None:
    """(hostname, explicit port), with one leading www. treated as the same host spelling."""
    text = (url_or_netloc or "").split("#", 1)[0].strip()
    if not text:
        return None
    p = _urlparse(text if "://" in text else "//" + text)
    try:
        port = p.port
    except ValueError:
        return None
    host = (p.hostname or "").lower().rstrip(".")
    if not host:
        return None
    if host.startswith("www."):
        host = host[4:]
    return host, port


def same_host(url: str, configured: str) -> bool:
    """Exact configured host plus its www./non-www. alias. An explicit configured port must match;
    when the configured host has no port, only the ordinary http/https default ports are the same site."""
    u, c = host_parts(url), host_parts(configured)
    if not u or not c or u[0] != c[0]:
        return False
    url_port, cfg_port = u[1], c[1]
    if url_port is None:
        scheme = _urlparse(url).scheme
        url_port = {"http": 80, "https": 443}.get(scheme)
    if cfg_port is None:
        return url_port in (80, 443)
    return url_port == cfg_port


def site_key(start_url: str) -> str:
    return _urlparse(start_url).netloc.lower()


def auto_config(start_url: str, max_pages: int = 60) -> dict:
    p = _urlparse(start_url)
    reg = _re.escape(registrable(p.netloc.lower()))
    return {
        "base_url": f"{p.scheme}://{p.netloc}/",
        "seeds": [start_url],
        "allow": rf"^https?://([a-z0-9-]+\.)*{reg}(/|$)",
        "deny": DEFAULT_DENY,
        "max_pages": max_pages,
        "per_shape": 10,
        "probe_terms": GENERIC_PROBE_TERMS,
        "delay_s": 0.7,
        "auto": True,
    }


def register(site: str, cfg: dict):
    """One file per site: parallel mappers must not race on a shared file."""
    SITES[site] = cfg
    _AUTO_DIR.mkdir(parents=True, exist_ok=True)
    (_AUTO_DIR / f"{safe_site_filename(site)}.json").write_text(_json.dumps(cfg, indent=1), encoding="utf-8")


_AUTO_DIR = _Path(_os.environ.get("ATLAS_SITES_AUTO") or str(_AUTO.parent / "sites_auto"))


def load_auto_sites():
    """Register the persisted per-site configs under their original site keys."""
    if _AUTO_DIR.exists():
        for _f in _AUTO_DIR.glob("*.json"):
            SITES.setdefault(site_key_from_filename(_f.stem), _json.loads(_f.read_text(encoding="utf-8")))


load_auto_sites()
