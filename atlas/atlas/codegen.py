"""Plan + map → a standalone Python Playwright script. Deterministic: no model call happens here."""
from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from urllib.parse import quote

RT = (Path(__file__).parent / "rt.py").read_text(encoding="utf-8")
OUT = Path(__file__).resolve().parent.parent / "generated"


class PlanError(ValueError):
    pass


def _t(m, tid):
    for t in m["templates"]:
        if t["id"] == tid:
            return t
    raise PlanError(f"unknown template {tid!r}; known: {[t['id'] for t in m['templates']]}")


def _conn(m, cid):
    for c in m["connectors"]:
        if c["id"] == cid or (c.get("name") and c.get("name") == cid and c.get("labelled")):
            return c
    raise PlanError(f"unknown connector {cid!r}")


def _site_action(m, name):
    for a in m.get("site_actions", []):
        if a["name"] == name:
            return a
    raise PlanError(f"unknown site action {name!r}; known: {[a['name'] for a in m.get('site_actions', [])]}")


def build_url(m, t, params):
    pat = next((p for p in t["patterns"] if "{" in p), t["patterns"][0])
    up = {u["slot"]: u for u in t.get("url_params", [])}

    def fill(mo):
        slot = mo.group(1)
        if slot not in params:
            raise PlanError(f"open {t['id']}: missing url param {slot!r}")
        v = str(params[slot]).strip()
        tr = up.get(slot, {}).get("transform", "none")
        if tr == "spaces_to_underscores":
            v = v.replace(" ", "_")
        elif tr == "lowercase_hyphens":
            v = re.sub(r"[^a-z0-9]+", "-", v.lower()).strip("-")
        return quote(v, safe=":_()-,.'")
    return m["base_url"].rstrip("/") + re.sub(r"\{(\w+)\}", fill, pat)


def classify(m: dict, url: str):
    from urllib.parse import unquote, urlparse
    p = urlparse(url)
    path = unquote(p.path) or "/"
    if p.fragment.startswith(("/", "!")):
        path += "#" + unquote(p.fragment)
    if p.netloc and p.netloc.lower() != m["site"].split("#")[0].lower():
        path = "//" + p.netloc.lower() + path
    s = path + (f"?{p.query}" if p.query else "")
    for t in m["templates"]:
        if any(re.match(rx, s) for rx in t["regexes"]):
            return t
    return None


def generate(m: dict, plan: dict, task_text: str = "", start_url: str | None = None) -> tuple[str, str]:
    """Returns (script source, path). Raises PlanError if the plan doesn't fit the map."""
    lines, cur = [], None
    steps = plan.get("steps") or []
    if not steps:
        raise PlanError("plan has no steps")
    if steps[0].get("do") not in ("open", "api", "open_url"):
        # The plan starts "where the user is": load the start page and infer its page kind from the map.
        start_url = start_url or m["base_url"]
        st_t = classify(m, start_url)
        lines += [f"    goto(page, {start_url!r})  # start page" + (f" ({st_t['id']})" if st_t else "")]
        cur = st_t["id"] if st_t else None
    for i, st in enumerate(steps):
        do = st.get("do")
        lines.append(f"    # step {i}: {json.dumps(st, ensure_ascii=False)[:160]}")
        if do == "open":
            t = _t(m, st.get("template"))
            if "{" in t["patterns"][0] or all("{" in p for p in t["patterns"]):
                url = build_url(m, t, st.get("params") or {})
            else:
                url = m["base_url"].rstrip("/") + next(p for p in t["patterns"] if "{" not in p)
            lines += [f"    goto(page, {url!r})", f"    expect_page(page, {t['regexes']!r}, {t['id']!r}, {m['site'].split('#')[0]!r})", "    r.append(page.url)"]
            cur = t["id"]
        elif do == "follow":
            c = _conn(m, st.get("connector"))
            if cur and c["from"] != cur:
                raise PlanError(f"step {i}: connector {c['id']} starts at {c['from']!r} but the page is {cur!r}")
            nxt = next((x for x in m["connectors"] if x["from"] == c["from"] and x["to"] == c["from"] and x.get("role") == "next_page"), None)
            if c.get("role") == "next_page":
                lines.append(f"    goto(page, ev(page, LINKS_JS, [{c['link_sel']!r}])[0]['href'])")
            else:
                match = st.get("match")
                if not match:
                    raise PlanError(f"step {i}: follow {c['id']} needs 'match'")
                lines.append(f"    follow(page, {c['link_sel']!r}, {str(match)!r}, {c.get('match_by', 'text')!r}, next_sel={nxt['link_sel'] if nxt else None!r})")
            tt = _t(m, c["to"])
            lines += [f"    expect_page(page, {tt['regexes']!r}, {tt['id']!r}, {m['site'].split('#')[0]!r})", "    r.append(page.url)"]
            cur = c["to"]
        elif do == "read":
            t = _t(m, st.get("template") or cur)
            if cur and t["id"] != cur:
                raise PlanError(f"step {i}: read on {t['id']!r} but the page is {cur!r}")
            want = st.get("fields") or [f["name"] for f in t["fields"]]
            fs = {f["name"]: f for f in t["fields"]}
            bad = [w for w in want if w not in fs]
            if bad:
                raise PlanError(f"step {i}: unknown fields {bad} on {t['id']}; known {list(fs)}")
            lines.append("    d = {}")
            for w in want:
                f = fs[w]
                lines.append(f"    try: d[{w!r}] = read_field(page, {f['selector']!r}, {f['attr']!r})")
                lines.append(f"    except RuntimeError: d[{w!r}] = None" if f.get("optional") else "    except RuntimeError: raise")
            lines.append("    r.append(d)")
        elif do == "list":
            t = _t(m, st.get("template") or cur)
            if cur and t["id"] != cur:
                raise PlanError(f"step {i}: list on {t['id']!r} but the page is {cur!r}")
            lst = next((x for x in t["lists"] if x["name"] == st.get("list")), None)
            if not lst:
                raise PlanError(f"step {i}: unknown list {st.get('list')!r} on {t['id']}; known {[x['name'] for x in t['lists']]}")
            fields = [{"name": f["name"], "rel": f["rel"], "attr": f["attr"]} for f in lst["fields"]]
            limit = int(st.get("limit") or 200)
            if st.get("all_pages"):
                nxt = next((x for x in m["connectors"] if x["from"] == t["id"] and x["to"] == t["id"] and x.get("role") == "next_page"), None)
                lines.append(f"    items = read_list(page, {lst['item_selector']!r}, {fields!r}, {limit})")
                if nxt:
                    lines += ["    for _ in range(50):",
                              f"        nx = ev(page, LINKS_JS, [{nxt['link_sel']!r}])",
                              "        if not nx or len(items) >= " + str(limit) + ": break",
                              "        goto(page, nx[0]['href'])",
                              f"        items += read_list(page, {lst['item_selector']!r}, {fields!r}, {limit})"]
                lines.append("    r.append(items)")
            else:
                lines.append(f"    r.append(read_list(page, {lst['item_selector']!r}, {fields!r}, {limit}))")
        elif do == "kv":
            t = _t(m, st.get("template") or cur)
            if cur and t["id"] != cur:
                raise PlanError(f"step {i}: kv on {t['id']!r} but the page is {cur!r}")
            k = next((x for x in t["kv"] if x["name"] == st.get("kv")), None)
            if not k:
                raise PlanError(f"step {i}: unknown kv {st.get('kv')!r} on {t['id']}; known {[x['name'] for x in t['kv']]}")
            lines.append(f"    r.append(read_kv(page, {k['selector']!r}, {st.get('key')!r}))")
        elif do == "api":
            a = _site_action(m, st.get("action"))
            if a["kind"] != "http_json":
                raise PlanError(f"step {i}: {a['name']} is not an api action")
            params = {p["name"]: p.get("default") for p in a.get("params", [])}
            params.update(st.get("params") or {})
            url = a["url_template"]
            for k, v in params.items():
                url = url.replace("{" + k + "}", quote(str(v)) if v is not None else "")
            url = re.sub(r"[&?]\w+=\{\w+\}", "", url)
            lines.append(f"    r.append(http_json({url!r}, {a['items_path']!r}, {a['fields']!r}))")
        elif do == "search":
            a = _site_action(m, st.get("action"))
            if a["kind"] != "form":
                raise PlanError(f"step {i}: {a['name']} is not a form action")
            q = (st.get("params") or {}).get("query") or next(iter((st.get("params") or {}).values()), None)
            if q is None:
                raise PlanError(f"step {i}: search needs params.query")
            if cur is None:
                lines.append(f"    goto(page, {m['base_url']!r})")
            lines += [f"    search_form(page, {a['input_selector']!r}, {str(q)!r})", "    r.append(page.url)"]
            cur = None  # landing page kind is decided by the site (exact title match → article)
        elif do == "open_url":
            url = str(st.get("url") or "")
            known = {p["url"] for p in m.get("pages", [])} | {link["url"] for link in m.get("links", [])}
            if url not in known and url.rstrip("/") not in {k.rstrip("/") for k in known}:
                raise PlanError(f"step {i}: open_url {url!r} is not in the map's page/link index (copy a URL exactly from 'Known pages')")
            t = classify(m, url)
            lines += [f"    goto(page, {url!r})", "    r.append(page.url)"]
            cur = t["id"] if t else None
        elif do == "find_text":
            if not st.get("contains"):
                raise PlanError(f"step {i}: find_text needs 'contains'")
            lines.append(f"    r.append(find_text(page, {str(st['contains'])!r}))")
        elif do == "page_title":
            lines.append("    r.append(page_title(page))")
        elif do == "fill_form":
            forms = [f for p in m.get("pages", []) for f in p.get("forms", [])] + [f for t in m["templates"] for f in t.get("forms", [])]
            f = next((x for x in forms if x["id"] == st.get("form")), None)
            if not f:
                raise PlanError(f"step {i}: unknown form {st.get('form')!r}; known {sorted({x['id'] for x in forms})[:20]}")
            vals = st.get("values") or {}
            bad = [k for k in vals if k not in f["fields"]]
            if bad:
                raise PlanError(f"step {i}: unknown form fields {bad}; fields are {list(f['fields'])}")
            fields = {k: {"selector": v["selector"], "type": v["type"]} for k, v in f["fields"].items() if k in vals}
            sub = f.get("submit") if st.get("submit", True) else None
            lines.append(f"    r.append(fill_form(page, {fields!r}, {vals!r}, {sub!r}))")
            if sub:
                cur = None
        else:
            raise PlanError(f"step {i}: unknown op {do!r}")
    spec = plan.get("answer") or {}
    if not isinstance(spec.get("from", -1), int) or not -len(steps) <= spec.get("from", -1) < len(steps):
        raise PlanError(f"answer.from must be a step index 0..{len(steps) - 1}")
    kinds = {"open": "url", "follow": "url", "search": "url", "read": "record", "kv": "value", "list": "list", "api": "list",
             "open_url": "url", "find_text": "value", "page_title": "value", "fill_form": "url"}
    src_kind = kinds.get(steps[spec.get("from", -1)].get("do"))
    op = spec.get("op", "get")
    if src_kind == "list" and op == "get":
        raise PlanError("answer: step result is a LIST; use op first|find|count|count_where|sum|min_by|max_by|join (find/count_where need match_field + equals)")
    if src_kind != "list" and op in ("first", "find", "count", "count_where", "sum", "min_by", "max_by", "join"):
        raise PlanError(f"answer: op {op} needs a list, but step {spec.get('from')} returns a {src_kind}")
    if op == "find" and not (spec.get("match_field") and spec.get("equals")):
        raise PlanError("answer: op find needs match_field and equals")
    lines.append(f"    return answer(r, {spec!r})")
    body = "\n".join(lines)
    hdr = (f'"""Generated by Atlas from map {m["site"]} v{m.get("version")} (no model call in this file).\n'
           f'Task: {task_text}\nPlan: {json.dumps(plan, ensure_ascii=False)}\n"""\n')
    src = hdr + RT + "\n\ndef run(page):\n    r = []\n" + body + "\n\n\nif __name__ == \"__main__\":\n    main(run)\n"
    h = hashlib.sha1(src.encode()).hexdigest()[:8]
    slug = re.sub(r"[^a-z0-9]+", "_", task_text.lower())[:40].strip("_") or "task"
    path = OUT / m["site"] / f"{slug}_{h}.py"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(src, encoding="utf-8")
    return src, str(path)
