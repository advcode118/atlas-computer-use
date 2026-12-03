"""Verify labelled elements on every crawled instance (incl. held-out ones the sub-agent never saw), relax
over-specified selectors, compute stability, and flag uncertainty. No model calls."""
from __future__ import annotations

import re
import time

from playwright.sync_api import sync_playwright

from .auth import ctx_kwargs
from .crawl import UA, _origin, install_block_media
from .rt import (_CHROMIUM_NETWORK_ARGS, KV_JS, LINKS_JS, LIST_JS, READ_JS, _browser_context,
                 _browser_url_allowed_by_host_policy, _redirect_interceptor, _READ_METHOD_NAMES)
from .siteprobe import normalize_allowed_hosts

KEEP = 0.3      # below this share of instances an element is dropped
SOLID = 0.8     # below this it is kept but marked optional/uncertain
SETTLE_MS = 4000  # longest wait for client-side rendering on one page


def _timeout_ms(cap: int | float, deadline: float | None = None) -> int:
    if deadline is None:
        return int(cap)
    return max(0, int(min(cap, max(0.0, deadline - time.monotonic()) * 1000)))


def _deadline_exhausted(deadline: float | None) -> bool:
    return deadline is not None and time.monotonic() >= deadline


class Settle:
    """Client-side rendering. Pages are loaded at domcontentloaded, before a JS app's fetch() has drawn its fields.
    A page whose selector comes back missing or empty gets ONE wait for network idle (a Playwright timeout is
    swallowed: long-polling pages never go idle), then the selector is checked again. A page whose selectors match
    at once never waits, so static sites cost nothing extra. Per loaded page: a new goto needs a new Settle."""

    def __init__(self, timeout_ms: int = SETTLE_MS, deadline: float | None = None):
        self.timeout_ms, self.done, self.deadline = timeout_ms, set(), deadline

    def __call__(self, page) -> bool:
        """Wait on this page the first time only. True when it waited (a re-check may now see more)."""
        if id(page) in self.done or _deadline_exhausted(self.deadline):
            return False
        self.done.add(id(page))
        timeout = _timeout_ms(self.timeout_ms, self.deadline)
        if timeout <= 0:
            return False
        try:
            page.wait_for_load_state("networkidle", timeout=timeout)
        except Exception:  # noqa: BLE001 - timeout or a closed page: check what is there
            pass
        return True

    def missing(self, pages, present) -> None:
        """Wait (once) on every page where present(page) is false; the caller's own checks then re-read it."""
        for p in pages:
            try:
                ok = present(p)
            except Exception:  # noqa: BLE001 - a selector error reads as missing
                ok = False
            if not ok:
                self(p)


def relaxations(sel: str) -> list[str]:
    """More general variants of a selector: drop one class, drop an id, drop leading ancestors."""
    out = []
    parts = sel.split(" ")
    for i, part in enumerate(parts):
        toks = re.findall(r"[.#][^.#]+|^[a-z0-9]+", part)
        tag = toks[0] if toks and toks[0][0] not in ".#" else ""
        rest = [t for t in toks if t != tag]
        for j in range(len(rest)):
            np_ = tag + "".join(rest[:j] + rest[j + 1:])
            if np_ and np_ != part:
                out.append(" ".join(parts[:i] + [np_] + parts[i + 1:]).replace("  ", " ").strip())
    for k in range(1, len(parts)):
        if parts[k] != ">":
            out.append(" ".join(parts[k:]))
    # never relax to a bare tag ("table", "li"): that would match anything
    return [s for s in dict.fromkeys(out) if s and not s.startswith(">") and re.search(r"[.#]", s)]


CLASSES_JS = "(s) => { const e = document.querySelector(s); return e ? [...e.classList] : null; }"


def devalue(sel: str, pages) -> tuple[str, list[str]]:
    """Drop class tokens of the last compound that are VALUES, not structure: tokens the element at the same
    position does not have on every instance (e.g. 'Three' in p.star-rating.Three)."""
    parts = sel.split(" ")
    last = parts[-1]
    m = re.match(r"^([a-z0-9]*)((?:[.#][^.#]+)*)$", last)
    if not m:
        return sel, []
    tag, rest = m.group(1), re.findall(r"[.#][^.#]+", m.group(2))
    classes = [t[1:] for t in rest if t.startswith(".")]
    if len(classes) < 2:
        return sel, []
    base = " ".join(parts[:-1] + [tag + "".join(t for t in rest if t.startswith("#")) + "." + classes[0]]).strip()
    seen = []
    for p in pages:
        try:
            cl = p.evaluate(CLASSES_JS, base)
        except Exception:
            cl = None
        if cl is not None:
            seen.append(set(cl))
    if len(seen) < 2:
        return sel, []
    common = set.intersection(*seen)
    values = [c for c in classes if c not in common]
    if not values:
        return sel, []
    keep = [t for t in rest if not (t.startswith(".") and t[1:] in values)]
    return " ".join(parts[:-1] + [tag + "".join(keep)]).strip(), values


def anchor(sel: str, anchors: list[str], pages) -> str:
    """If sel matches several elements on some page, scope it under an ancestor used by sibling fields."""
    def counts(s):
        try:
            return [p.evaluate("(s) => document.querySelectorAll(s).length", s) for p in pages]
        except Exception:
            return [0]
    if all(c <= 1 for c in counts(sel)):
        return sel
    for a in anchors:
        cand = f"{a} {sel}"
        cs = counts(cand)
        if cs and all(c == 1 for c in cs):
            return cand
    return sel


def _field_ok(page, sel, attr):
    try:
        n = page.evaluate("(s) => document.querySelectorAll(s).length", sel)
        v = page.evaluate(READ_JS, [sel, attr, None])
        return n, (v or "").strip() if isinstance(v, str) else v
    except Exception:
        return 0, None


def _seen_fraction(x: dict) -> float | None:
    seen = x.get("seen")
    if isinstance(seen, str) and "/" in seen:
        try:
            k, n = seen.split("/", 1)
            k, n = int(k), int(n)
            if n > 0 and 0 <= k <= n:
                return k / n
        except (TypeError, ValueError):
            pass
        return None
    if isinstance(seen, (int, float)) and not isinstance(seen, bool) and 0 <= float(seen) <= 1:
        return float(seen)
    return None


def _required_candidate(x: dict) -> bool:
    """Initial verification has no stability score yet; crawl coverage is the evidence. A candidate already
    marked optional, or one absent from some crawled instances, must not force a client-rendering wait."""
    if x.get("optional"):
        return False
    frac = _seen_fraction(x)
    return frac is None or frac >= 1.0


def crawl_evidence_only(t: dict, shown: list[str], max_pages: int = 8, fast: bool = False) -> bool:
    """True when verification can honestly reuse the one crawled training instance instead of a browser reload."""
    if not fast:
        return False
    all_examples = list(t.get("examples") or [])
    urls = all_examples[:max_pages]
    return len(all_examples) == 1 and len(urls) == 1 and urls[0] in shown


def _evidence_digest(t: dict, shown: list[str], pages_by_url: dict | None) -> dict | None:
    if not isinstance(pages_by_url, dict):
        return None
    for url in list(shown or []) + list(t.get("examples") or []):
        digest = pages_by_url.get(url)
        if isinstance(digest, dict):
            return digest
    return None


def _observed_in_digest(kind: str, x: dict, digest: dict | None) -> bool:
    """The exact selector must be present in the crawl digest evidence, not merely plausible or model-asserted."""
    if not digest:
        return False
    if kind == "field":
        sel = x.get("selector")
        return bool(isinstance(sel, str) and sel.strip()
                    and any(lf.get("sel") == sel for lf in digest.get("text_leaves") or []))
    if kind == "kv":
        sel = x.get("selector")
        return bool(isinstance(sel, str) and sel.strip()
                    and any(kv.get("sel") == sel for kv in digest.get("kv_tables") or []))
    if kind == "list":
        sel = x.get("item_selector")
        if not isinstance(sel, str) or not sel.strip():
            return False
        groups = [g for g in (digest.get("item_groups") or []) + (digest.get("heading_groups") or [])
                  if g.get("item_sel") == sel]
        for group in groups:
            available = {f.get("rel") for f in group.get("fields") or []}
            if all(not f.get("rel") or f.get("rel") in available for f in x.get("fields") or []):
                return True
    return False


def _digest_evidence_stability(kind: str, x: dict, digest: dict | None) -> tuple[float, str]:
    frac = _seen_fraction(x)
    if frac is None or frac <= 0:
        return 0.0, "no positive digest seen count"
    if not _observed_in_digest(kind, x, digest):
        return 0.0, "selector is absent from the observed digest evidence"
    return frac, ""


def verify_template(t: dict, label: dict, connectors: list[dict], shown: list[str], log=print,
                    anonymous: bool = False, browser=None, max_pages: int = 8, settle_ms: int = SETTLE_MS,
                    block_media: bool = False, delay_s: float = 0.0,
                    delays_by_origin: dict[str, float] | None = None,
                    next_allowed_by_origin: dict[str, float] | None = None,
                    deadline_lock=None, deadline: float | None = None, fast: bool = False,
                    pages_by_url: dict | None = None, allowed_hosts=None) -> dict:
    """Returns the final template entry (fields/lists/kv with selectors and stability) + notes."""
    if delay_s > 2.0:
        max_pages = min(max_pages, 1)
    all_examples = list(t["examples"])
    envelope = normalize_allowed_hosts(allowed_hosts)
    if envelope is not None and any(not _browser_url_allowed_by_host_policy(u, envelope) for u in all_examples):
        raise ValueError("template example outside operator allowed hosts")
    urls = all_examples[:max_pages]
    if fast:
        unseen = [u for u in all_examples if u not in shown]
        if unseen:
            urls = list(dict.fromkeys(unseen + urls))[:max_pages]
    held_out = [u for u in urls if u not in shown]
    notes = list(t.get("uncertain", [])) + [f"sub-agent: {u}" for u in label.get("uncertain", [])]
    conn_labels = {c["id"]: c for c in label["connectors"]}
    if _deadline_exhausted(deadline):
        res = {"fields": [], "lists": [], "kv": [], "connectors": []}
        res["notes"] = notes + ["verification skipped: end-to-end mapping budget exhausted"]
        res["verified_on"] = 0
        res["held_out"] = 0
        res["truncated"] = "budget"
        return res
    fast_crawl_evidence_only = crawl_evidence_only(t, shown, max_pages=max_pages, fast=fast)
    if fast_crawl_evidence_only:
        notes.append("fast verification: only the training instance exists; reused crawl observations "
                     "instead of a redundant browser reload (no held-out verification)")
        digest = _evidence_digest(t, shown, pages_by_url)
        res = {"fields": [], "lists": [], "kv": [], "connectors": []}

        def evidence_entry(kind, x):
            st, why = _digest_evidence_stability(kind, x, digest)
            entry = {**x, "stability": round(st, 2), "optional": st < SOLID, "evidence_only": True}
            if why:
                entry["unverified"] = True
                notes.append(f"{kind} {x.get('name') or x.get('item_selector') or x.get('selector')}: {why}; "
                             "stability is 0.0 in crawl-evidence verification")
            return entry

        for f in label["fields"]:
            res["fields"].append(evidence_entry("field", f))
        for lst in label["lists"]:
            res["lists"].append(evidence_entry("list", lst))
        for k in label["kv"]:
            res["kv"].append(evidence_entry("kv", k))
        for c in connectors:
            if c["from"] != t["id"]:
                continue
            lab = conn_labels.get(c["id"], {})
            res["connectors"].append({**c, **{k: v for k, v in lab.items() if k != "id"},
                                      "verified_presence": c.get("presence", 0.0), "labelled": bool(lab),
                                      "evidence_only": True})
        res["notes"] = notes
        res["verified_on"] = 0
        res["held_out"] = 0
        res["browser_verified"] = False
        res["evidence_only"] = True
        res["verification"] = "crawl_evidence"
        return res
    if not held_out:
        notes.append("no held-out instance: verified only on pages the sub-agent saw")
    res = {"fields": [], "lists": [], "kv": [], "connectors": []}
    if browser is None:
        with sync_playwright() as pw:
            owned_browser = pw.chromium.launch(headless=True, **({"args": _CHROMIUM_NETWORK_ARGS}
                                                               if envelope is not None else {}))
            try:
                return verify_template(t, label, connectors, shown, log=log, anonymous=anonymous,
                                       browser=owned_browser, max_pages=max_pages, settle_ms=settle_ms,
                                       block_media=block_media, delay_s=delay_s,
                                       delays_by_origin=delays_by_origin,
                                       next_allowed_by_origin=next_allowed_by_origin,
                                       deadline_lock=deadline_lock, deadline=deadline, fast=fast,
                                       pages_by_url=pages_by_url, allowed_hosts=envelope)
            finally:
                owned_browser.close()
    budget_stop = False
    ctx = _browser_context(browser, envelope, user_agent=UA, **ctx_kwargs(anonymous=anonymous))
    try:
        if block_media:
            install_block_media(ctx)
        from . import simulate
        if envelope is None:
            simulate.install(ctx)  # the demo's route.fetch is not Chromium-routed
        else:
            ctx.route_web_socket("**/*", lambda ws: ws.close(code=1008, reason="Atlas verifier policy"))
            ctx.route("**/*", lambda r: r.fallback()
                      if (_browser_url_allowed_by_host_policy(r.request.url, envelope)
                          and str(r.request.method or "").upper() in _READ_METHOD_NAMES)
                      else r.abort())
        pages = []
        loaded_urls = []
        shared_deadlines = next_allowed_by_origin if next_allowed_by_origin is not None else {}
        robot_delays = delays_by_origin or {}
        for u in urls:
            if _deadline_exhausted(deadline):
                budget_stop = True
                notes.append("verification truncated: end-to-end mapping budget exhausted before a page load")
                break
            origin = _origin(u)
            origin_delay = float(robot_delays.get(origin, delay_s) or 0.0)
            while True:
                if deadline_lock is not None:
                    with deadline_lock:
                        now = time.monotonic()
                        wait_s = shared_deadlines.get(origin, 0.0) - now
                        if wait_s <= 0:
                            if origin_delay > 0:
                                shared_deadlines[origin] = now + origin_delay
                            break
                else:
                    now = time.monotonic()
                    wait_s = shared_deadlines.get(origin, 0.0) - now
                    if wait_s <= 0:
                        if origin_delay > 0:
                            shared_deadlines[origin] = now + origin_delay
                        break
                if deadline is not None and wait_s > max(0.0, deadline - time.monotonic()):
                    # Do not shorten robots crawl-delay: skip this page when the full wait cannot fit.
                    budget_stop = True
                    notes.append("verification truncated: robots crawl-delay does not fit the mapping budget")
                    break
                time.sleep(wait_s)
            if budget_stop:
                break
            load_cap = 15000 if max_pages <= 3 else 30000
            load_timeout = _timeout_ms(load_cap, deadline)
            if load_timeout <= 0:
                budget_stop = True
                notes.append("verification truncated: end-to-end mapping budget exhausted before a page load")
                break
            p = ctx.new_page()
            if envelope is not None:
                _redirect_interceptor(p, lambda target, source, event: (
                    not _browser_url_allowed_by_host_policy(target, envelope)
                    or (str((event.get("request") or {}).get("method") or "").upper() not in (_READ_METHOD_NAMES + ("",))
                        and int(event.get("responseStatusCode") or 0) != 303
                        and not (str((event.get("request") or {}).get("method") or "").upper() == "POST"
                                 and int(event.get("responseStatusCode") or 0) in (301, 302)))))
            try:
                p.goto(u, wait_until="domcontentloaded", timeout=max(1, load_timeout))
                pages.append(p)
                loaded_urls.append(u)
            except Exception as e:
                notes.append(f"could not load {u}: {str(e)[:80]}")
            finally:
                if origin_delay > 0:
                    if deadline_lock is not None:
                        with deadline_lock:
                            shared_deadlines[origin] = max(shared_deadlines.get(origin, 0.0), time.monotonic() + origin_delay)
                    else:
                        shared_deadlines[origin] = max(shared_deadlines.get(origin, 0.0), time.monotonic() + origin_delay)

        settle = Settle(timeout_ms=settle_ms, deadline=deadline)  # wait only when a required selector misses

        def field_present(p, f):
            n, v = _field_ok(p, f["selector"], f["attr"])
            return n >= 1 and v not in (None, "")

        def list_present(p, lst, item_sel=None):
            try:
                items = p.evaluate(LIST_JS, [item_sel or lst["item_selector"],
                                             [{"name": x["name"], "rel": x["rel"], "attr": x["attr"]} for x in lst["fields"]], 5])
            except Exception:
                items = []
            filled = [it for it in items if any(v not in (None, "") for v in it.values())]
            return bool(items) and len(filled) >= max(1, len(items) // 2)

        def present(read, p):
            try:
                return bool(read(p))
            except Exception:
                return False

        preflight = []
        for f in label["fields"]:
            preflight.append((_required_candidate(f), lambda p, f=f: field_present(p, f)))
        for lst in label["lists"]:
            preflight.append((_required_candidate(lst), lambda p, lst=lst: list_present(p, lst)))
        for k in label["kv"]:
            preflight.append((_required_candidate(k), lambda p, k=k: p.evaluate(KV_JS, [k["selector"]])))
        for c in connectors:
            if c["from"] == t["id"] and c["id"] in conn_labels:
                required = c.get("presence", 1.0) >= 1.0
                preflight.append((required, lambda p, c=c: p.evaluate(LINKS_JS, [c["link_sel"]])))
        for p in pages:
            if any(required and not present(read, p) for required, read in preflight):
                settle(p)

        def score_field(sel, attr):
            # a FIELD must match exactly one element; several matches = a per-item value that belongs in a list
            hits = sum(1 for p in pages if (lambda r: r[0] == 1 and r[1] not in (None, ""))(_field_ok(p, sel, attr)))
            return hits / max(1, len(pages))

        # ancestors used by the template's fields (e.g. "div.col-sm-6.product_main"), for anchoring
        anchors = list(dict.fromkeys(f["selector"].split(" ")[0] for f in label["fields"] if " " in f["selector"]))
        for f in label["fields"]:
            sel = f["selector"]
            dv, values = devalue(sel, pages)
            if values:
                dv2 = anchor(dv, anchors, pages)
                notes.append(f"field {f['name']}: {values} in {sel!r} vary across instances (values, not structure) → {dv2!r}")
                sel = dv2
            sel = anchor(sel, anchors, pages)
            st = score_field(sel, f["attr"])
            if st < 1.0:  # try more general selectors that stay unique (count == 1) on each page
                best = (st, sel)
                for r in relaxations(sel)[:25]:
                    counts = [_field_ok(p, r, f["attr"]) for p in pages]
                    if any(c[0] > 1 for c in counts):
                        continue
                    s2 = sum(1 for c in counts if c[0] == 1 and c[1] not in (None, "")) / max(1, len(pages))
                    if s2 > best[0]:
                        best = (s2, r)
                if best[1] != sel:
                    notes.append(f"field {f['name']}: relaxed {sel!r} → {best[1]!r} ({st:.0%} → {best[0]:.0%} of instances)")
                st, sel = best
            if st < KEEP:
                notes.append(f"field {f['name']} dropped: works on {st:.0%} of instances")
                continue
            if any(x["selector"] == sel and x["attr"] == f["attr"] for x in res["fields"]):
                notes.append(f"field {f['name']} dropped: same element as another field ({sel!r})")
                continue
            res["fields"].append({**f, "selector": sel, "stability": round(st, 2), "optional": st < SOLID})

        for lst in label["lists"]:
            def lscore(item_sel):
                return sum(1 for p in pages if list_present(p, lst, item_sel)) / max(1, len(pages))
            st, sel = lscore(lst["item_selector"]), lst["item_selector"]
            if st < 1.0:
                for r in relaxations(sel)[:20]:
                    s2 = lscore(r)
                    if s2 > st:
                        notes.append(f"list {lst['name']}: relaxed {sel!r} → {r!r} ({st:.0%} → {s2:.0%})")
                        st, sel = s2, r
            if st < KEEP:
                notes.append(f"list {lst['name']} dropped: works on {st:.0%} of instances")
                continue
            # mark list fields whose values look truncated ("A Light in the ...") so planners prefer full ones
            try:
                vals = pages[0].evaluate(LIST_JS, [sel, [{"name": x["name"], "rel": x["rel"], "attr": x["attr"]} for x in lst["fields"]], 40])
                for x in lst["fields"]:
                    vs = [str(it.get(x["name"]) or "") for it in vals]
                    if vs and sum(v.rstrip().endswith(("...", "…")) for v in vs) / len(vs) >= 0.15:
                        x["truncated"] = True
            except Exception:
                pass
            res["lists"].append({**lst, "item_selector": sel, "stability": round(st, 2), "optional": st < SOLID})

        for k in label["kv"]:
            def kscore(sel):
                ok = 0
                for p in pages:
                    try:
                        kv = p.evaluate(KV_JS, [sel])
                    except Exception:
                        kv = None
                    ok += 1 if kv else 0
                return ok / max(1, len(pages))
            st, sel = kscore(k["selector"]), k["selector"]
            if st < 1.0:
                for r in relaxations(sel)[:20]:
                    s2 = kscore(r)
                    if s2 > st:
                        notes.append(f"kv {k['name']}: relaxed {sel!r} → {r!r} ({st:.0%} → {s2:.0%})")
                        st, sel = s2, r
            if st < KEEP:
                notes.append(f"kv {k['name']} dropped: works on {st:.0%} of instances")
                continue
            res["kv"].append({**k, "selector": sel, "stability": round(st, 2), "optional": st < SOLID})

        for c in connectors:
            if c["from"] != t["id"]:
                continue
            present = sum(1 for p in pages if p.evaluate(LINKS_JS, [c["link_sel"]])) / max(1, len(pages))
            lab = conn_labels.get(c["id"], {})
            res["connectors"].append({**c, **{k: v for k, v in lab.items() if k != "id"},
                                      "verified_presence": round(present, 2), "labelled": bool(lab)})
    finally:
        ctx.close()
    res["notes"] = notes
    res["verified_on"] = len(pages)
    res["held_out"] = sum(1 for u in loaded_urls if u not in shown)
    if budget_stop:
        res["truncated"] = "budget"
    return res
