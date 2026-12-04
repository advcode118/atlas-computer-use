"""Pages → templates (URL shape × DOM skeleton), URL patterns, fingerprints, connectors, endpoints. No model."""
from __future__ import annotations

import os
import re
from collections import Counter, defaultdict
from urllib.parse import urlparse, parse_qsl, unquote

SPLIT_T = float(os.environ.get("ATLAS_SPLIT_T", "0.45"))   # skeleton similarity to join a cluster
MERGE_T = float(os.environ.get("ATLAS_MERGE_T", "0.80"))   # cross-shape merge (e.g. page 1 vs page 2 of a list)
CONTAIN_T = float(os.environ.get("ATLAS_CONTAIN_T", "0.90"))  # share of a template's core a page must hold
SUBSET_T = float(os.environ.get("ATLAS_SUBSET_T", "0.92"))   # page tokens inside the core → optional parts missing
CORE_SHARE = 0.7  # a token is template skeleton if 70% of instances have it
STABLE = 0.8                                                # share of instances a selector must match


def jacc(a: set, b: set) -> float:
    return len(a & b) / max(1, len(a | b))


def core(skel_sets: list[set], share=0.5) -> set:
    c = Counter(t for s in skel_sets for t in s)
    need = max(1, int(round(share * len(skel_sets))))
    return {t for t, n in c.items() if n >= need}


BASE_HOST = None  # legacy compatibility constant; build() passes the host explicitly and never mutates this


def _path(url, base_host: str = ""):
    p = urlparse(url)
    path = unquote(p.path) or "/"
    if p.fragment.startswith(("/", "!")):
        path += "#" + unquote(p.fragment)
    host = (base_host or "").lower()
    if host and p.netloc and p.netloc.lower() != host:
        path = "//" + p.netloc.lower() + path
    return path, p.query


def derive_pattern(urls: list[str], base_host: str = "") -> tuple[str, str]:
    """Generalise a list of same-depth URLs into a pattern and a regex. Segments equal in all URLs stay literal,
    others keep their common prefix/suffix (e.g. 'Category:' or '_0/index.html') and get a named slot."""
    paths = [_path(u, base_host) for u in urls]
    segs = [[s for s in p.split("/")] for p, _ in paths]
    depth = len(segs[0])
    if any(len(s) != depth for s in segs):
        return None, None
    pat, rx = [], []
    slot = 0
    for i in range(depth):
        vals = [s[i] for s in segs]
        if len(set(vals)) == 1:
            pat.append(vals[0])
            rx.append(re.escape(vals[0]))
            continue
        pre = os.path.commonprefix(vals)
        suf = os.path.commonprefix([v[::-1] for v in vals])[::-1]
        # Keep only "word boundary" prefixes/suffixes (namespace colons, separators), not shared letters.
        # Shared affixes are kept only at separators, and (except namespace colons) only with >= 3 examples:
        # two pages ending "_Day" must not become a "{p}_Day" template.
        many = len(set(vals)) >= 3
        pre = pre[: (max(pre.rfind(":"), pre.rfind("_"), pre.rfind("-")) if many else pre.rfind(":")) + 1] if pre else ""
        suf = suf[min([suf.find(c) for c in "_-." if c in suf] or [len(suf)]):] if suf and many else ""
        mids = [v[len(pre): len(v) - len(suf) if suf else None] for v in vals]
        numeric = all(m.isdigit() for m in mids)
        name = ("n" if numeric else "p") + (str(slot) if slot else "")  # unique group names per pattern
        slot += 1
        pat.append(f"{pre}{{{name}}}{suf}")
        body = r"\d+" if numeric else (r"[^/:]+" if not pre.endswith(":") else r"[^/]+")
        rx.append(re.escape(pre) + f"(?P<{name}>{body})" + re.escape(suf))
    q = [dict(parse_qsl(qs)) for _, qs in paths]
    qkeys = sorted(set(q[0]))
    qpat = ""
    if qkeys and all(set(x) == set(qkeys) for x in q):
        parts = []
        for k in qkeys:
            vs = {x[k] for x in q}
            parts.append(f"{k}={next(iter(vs))}" if len(vs) == 1 else f"{k}={{{k}}}")
        qpat = "?" + "&".join(parts)
    pattern = "/".join(pat) + qpat
    regex = "^" + "/".join(rx) + (r"(\?.*)?$" if not qpat else r"\?.*$")
    return pattern, regex


def literal(url, base_host: str = ""):
    path, q = _path(url, base_host)
    pattern = path + (f"?{q}" if q else "")
    return pattern, "^" + re.escape(path) + (r"\?" + re.escape(q) if q else r"(\?.*)?") + "$"


def specificity(pattern: str) -> int:
    return len(re.sub(r"\{[^}]+\}", "", pattern))


def name_for(pattern: str, used: set) -> str:
    words = [re.sub(r"[^a-z0-9]+", "_", s.lower()).strip("_") for s in pattern.split("/") if s and "{" not in s]
    words = [w for w in words if w and w not in ("index_html", "html")]
    base = (words[-1] if words else "page")[:24] or "page"
    if "{" in pattern.split("/")[-1] or (pattern.endswith("index.html") and "{" in pattern):
        base = (words[-1] + "_item") if words else "item"
    n, i = base, 2
    while n in used:
        n, i = f"{base}_{i}", i + 1
    used.add(n)
    return n


def build(crawl: dict) -> dict:
    base_host = crawl["site"].split("#")[0].lower()  # "<site>#<state>" keys: the host is the site
    pages = [p for p in crawl["pages"] if p.get("status") == 200]
    sk = [set(p["skeleton"]) for p in pages]
    # 1. Split by URL shape, then by DOM skeleton inside each shape.
    by_shape = defaultdict(list)
    for i, p in enumerate(pages):
        by_shape[p["shape"]].append(i)
    clusters = []

    def split(idx):
        """A page stays in the template if it holds >= CONTAIN_T of the template's core tokens; the rest are
        split off and clustered again. Containment, not Jaccard: an article with a huge navbox has many EXTRA
        tokens (content) but still has the article skeleton; the main page lacks a chunk of it."""
        if len(idx) <= 2:
            if len(idx) == 2 and jacc(sk[idx[0]], sk[idx[1]]) < SPLIT_T:
                return [[idx[0]], [idx[1]]]
            return [idx]
        cr = core([sk[k] for k in idx], CORE_SHARE)
        # Stay if the page holds most of the core, OR the page is (almost) a subset of the core: then it only
        # lacks OPTIONAL sections (e.g. a "recently viewed" strip some product pages have and others don't).
        out = [k for k in idx if len(sk[k] & cr) / max(1, len(cr)) < CONTAIN_T
               and len(sk[k] & cr) / max(1, len(sk[k])) < SUBSET_T]
        if not out or len(out) == len(idx):
            return [idx]
        stay = [k for k in idx if k not in out]
        return [stay] + split(out)  # never re-split the kept group: its tighter core would push good pages out

    for shp, idx in by_shape.items():
        clusters += [{"members": c, "shapes": {shp}} for c in split(idx)]
    # 2. Merge clusters of different shapes whose skeletons are near-identical (page 1 vs page N of a listing).
    merged = True
    while merged:
        merged = False
        for a in range(len(clusters)):
            for b in range(a + 1, len(clusters)):
                ca, cb = clusters[a], clusters[b]
                if jacc(core([sk[k] for k in ca["members"]]), core([sk[k] for k in cb["members"]])) >= MERGE_T:
                    ca["members"] += cb["members"]
                    ca["shapes"] |= cb["shapes"]
                    clusters.pop(b)
                    merged = True
                    break
            if merged:
                break
    # 3. Patterns, fingerprints.
    templates, used = [], set()
    for c in clusters:
        urls = [pages[k]["url"] for k in c["members"]]
        by_depth = defaultdict(list)
        for u in urls:
            by_depth[len(_path(u, base_host)[0].split("/"))].append(u)
        pats, rxs = [], []
        for _, us in sorted(by_depth.items()):
            if len(us) == 1:
                p_, r_ = literal(us[0], base_host)
            else:
                p_, r_ = derive_pattern(us, base_host)
            pats.append(p_)
            rxs.append(r_)
        sets = [sk[k] for k in c["members"]]
        stable = sorted(core(sets, STABLE))
        optional = sorted(core(sets, 0.25) - set(stable))[:80]
        tid = name_for(pats[0], used)
        net = defaultdict(lambda: {"n": 0})
        for k in c["members"]:
            for r in pages[k]["network"]:
                if "shape" not in r:
                    continue
                key = (r["method"], endpoint_pattern(r["url"]))
                e = net[key]
                e["n"] += 1
                e["shape"] = r["shape"]
                e["sample"] = r.get("sample")
        templates.append({
            "id": tid, "patterns": pats, "regexes": rxs, "examples": urls, "n_instances": len(urls),
            "fingerprint": {"stable_tokens": stable, "n_tokens": len(stable), "optional_tokens": optional,
                            "endpoints": [{"method": m, "pattern": p, "shape": e["shape"], "seen_on": e["n"]}
                                          for (m, p), e in net.items()]},
            "uncertain": (["only 1 instance seen: selectors may be over-specified"] if len(urls) == 1 else []),
            "_members": c["members"],
        })
    # 4. Ambiguity: an example URL that matches more than one template's regex.
    templates.sort(key=lambda t: -max(specificity(p) for p in t["patterns"]))
    for t in templates:
        for u in t["examples"]:
            hits = [o["id"] for o in templates if match(o, u, base_host)]
            if len(hits) > 1:
                note = f"URL {_path(u, base_host)[0]} matches {hits}: resolved by specificity (first wins)"
                if note not in t["uncertain"]:
                    t["uncertain"].append(note)
    connectors = build_connectors(pages, templates, base_host)
    for t in templates:
        t.pop("_members")
    return {"templates": templates, "connectors": connectors}


def endpoint_pattern(url: str) -> str:
    p = urlparse(url)
    q = "&".join(f"{k}={{{k}}}" for k, _ in parse_qsl(p.query))
    return f"{p.scheme}://{p.netloc}{p.path}" + (f"?{q}" if q else "")


def match(t: dict, url: str, base_host: str = "") -> dict | None:
    path, q = _path(url, base_host)
    s = path + (f"?{q}" if q else "")
    for rx in t["regexes"]:
        m = re.match(rx, s)
        if m:
            return m.groupdict()
    return None


def classify(templates: list[dict], url: str, base_host: str = ""):
    for t in templates:  # already sorted most specific first
        m = match(t, url, base_host)
        if m is not None:
            return t["id"], m
    return None, None


def build_connectors(pages, templates, base_host: str = "") -> list[dict]:
    """A connector A→B: a link group present on most instances of A whose links mostly land on B."""
    out = {}
    for t in templates:
        members = t["_members"]
        stats = defaultdict(lambda: {"on": 0, "links": 0, "hits": Counter(), "texts": [],
                                     "pagination": Counter(), "pagination_evidence": []})
        for k in members:
            for g in pages[k]["link_groups"]:
                s = stats[g["sel"]]
                s["on"] += 1
                hints = g.get("pagination") or []
                for i, (h, txt) in enumerate(zip(g["hrefs"], g["texts"])):
                    hint = hints[i] if i < len(hints) else None
                    if isinstance(hint, str):
                        hint = {"kind": hint}
                    tid, _ = classify(templates, h, base_host)
                    if tid:
                        s["links"] += 1
                        s["hits"][tid] += 1
                        if len(s["texts"]) < 4 and txt:
                            s["texts"].append(txt)
                        if isinstance(hint, dict) and hint.get("kind"):
                            s["pagination"][hint["kind"]] += 1
                            if len(s["pagination_evidence"]) < 8:
                                s["pagination_evidence"].append({
                                    "kind": hint.get("kind"), "text": txt or hint.get("text") or "",
                                    "rel": hint.get("rel") or "", "aria": hint.get("aria") or "",
                                    "numeric": bool(hint.get("numeric")), "suffix": hint.get("suffix") or "",
                                })
        for sel, s in stats.items():
            if not s["hits"]:
                continue
            to, n = s["hits"].most_common(1)[0]
            share = n / s["links"]
            presence = s["on"] / len(members)
            if share < 0.6 or presence < 0.5:
                continue
            cand = {"from": t["id"], "to": to, "link_sel": sel, "share": round(share, 2),
                    "presence": round(presence, 2), "links_per_page": round(s["links"] / s["on"], 1),
                    "sample_texts": s["texts"]}
            if to == t["id"] and s["pagination"]:
                kinds = s["pagination"]
                kind = "next" if kinds.get("next") else "page" if kinds.get("page") else next(iter(kinds))
                evidence = sorted(s["pagination_evidence"],
                                  key=lambda e: (e["kind"] != "next", not e["rel"], not e["aria"], e["text"]))[:4]
                cand["pagination"] = {"kind": kind, "count": sum(kinds.values()), "evidence": evidence}
                if kind in ("next", "page", "pager"):
                    cand["pagination_kind"] = "next_page"
                suffix = next((e["suffix"] for e in evidence if e.get("suffix") and kind == "next"), "")
                if suffix and suffix not in cand["link_sel"]:
                    cand["link_sel"] += suffix
                next_texts = [e["text"] for e in evidence if e.get("text")]
                if next_texts:
                    cand["sample_texts"] = list(dict.fromkeys(next_texts + cand["sample_texts"]))[:4]
            score = presence * share * min(10, cand["links_per_page"])
            out.setdefault((t["id"], to), []).append((score, cand))
    # Keep up to 6 link groups per (from, to): listing→listing has "next page", the category menu, breadcrumbs...
    conns = [c for cands in out.values() for _, c in sorted(cands, key=lambda x: -x[0])[:6]]
    for i, c in enumerate(sorted(conns, key=lambda c: (c["from"], c["to"]))):
        c["id"] = f"C{i + 1}"
    return sorted(conns, key=lambda c: c["id"])
