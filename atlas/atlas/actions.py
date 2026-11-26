"""Actions are generated from the map by code (not by a model): open / read / list / kv / follow / api / search."""
from __future__ import annotations

import re


def _entry_url(base: str, t: dict) -> str | None:
    lit = [p for p in t["patterns"] if "{" not in p]
    return base.rstrip("/") + lit[0] if lit else None


def catalog(m: dict) -> list[dict]:
    base = m["base_url"]
    out = []
    for t in m["templates"]:
        tdesc = f"{t['name']}: {t.get('purpose', '')}"
        slots = re.findall(r"\{(\w+)\}", t["patterns"][0])
        up = {u["slot"]: u for u in t.get("url_params", [])}
        if not slots and _entry_url(base, t):
            out.append({"name": f"open_{t['id']}", "kind": "open", "template": t["id"], "params": [],
                        "doc": f"open {tdesc} at {_entry_url(base, t)}"})
        elif slots and all(up.get(s, {}).get("derivable") for s in slots):
            out.append({"name": f"open_{t['id']}", "kind": "open", "template": t["id"],
                        "params": [{"name": s, "description": up[s]["meaning"]} for s in slots],
                        "doc": f"open {tdesc} by " + ", ".join(up[s]["meaning"] for s in slots)})
        if t.get("fields"):
            out.append({"name": f"read_{t['id']}", "kind": "read", "template": t["id"], "params": [],
                        "returns": [f["name"] for f in t["fields"]],
                        "doc": f"read on {tdesc}: " + "; ".join(f"{f['name']} ({f.get('description', '')})" for f in t["fields"])})
        for lst in t.get("lists", []):
            out.append({"name": f"list_{t['id']}_{lst['name']}", "kind": "list", "template": t["id"], "list": lst["name"],
                        "params": [], "returns": [f["name"] for f in lst["fields"]],
                        "doc": f"list {lst['name']} on {tdesc}: {lst.get('description', '')}; item fields " + ", ".join(f["name"] for f in lst["fields"])})
        for k in t.get("kv", []):
            out.append({"name": f"kv_{t['id']}_{k['name']}", "kind": "kv", "template": t["id"], "kv": k["name"],
                        "params": [{"name": "key", "description": "row label, e.g. " + ", ".join(k.get("example_keys", [])[:6])}],
                        "doc": f"look up a labelled value in {k['name']} on {tdesc}: {k.get('description', '')}; keys like " + ", ".join(k.get("example_keys", [])[:10])})
    for c in m["connectors"]:
        if not c.get("labelled"):
            continue
        params = [] if c.get("role") == "next_page" else [{"name": "match", "description": f"link {c.get('match_by', 'text')} to open"}]
        out.append({"name": c["name"] if c["name"] else c["id"], "kind": "follow", "connector": c["id"],
                    "template": c["from"], "to": c["to"], "params": params,
                    "doc": f"from {c['from']} go to {c['to']}: {c.get('description', '')} (e.g. {', '.join(c.get('sample_texts', [])[:3])})"})
    for a in m.get("site_actions", []):
        out.append({**{k: v for k, v in a.items() if k not in ("endpoint_shape",)}, "template": None,
                    "doc": f"{a['kind']} {a['name']}: {a.get('description', '')}"})
    # unique names
    seen = {}
    for a in out:
        n = a["name"]
        if n in seen:
            seen[n] += 1
            a["name"] = f"{n}_{seen[n]}"
        else:
            seen[n] = 1
    return out
