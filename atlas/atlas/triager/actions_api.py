"""Planner-facing callable action signatures built from Atlas's verified script store.

Action names, parameters, output shape and start URLs are derived from verified shape rows
(or, clearly flagged, from the map catalog). There is no site-, task-, or eval-specific data here.
"""
from __future__ import annotations

import json
import re
import time
from typing import Any
from urllib.parse import quote, quote_plus

from .. import store

MAX_ACTIONS_PER_HOST = 20
_PARAM_NAME_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,39}$")


def action_id_for(site_key: str, shape_key: str) -> str:
    """Stable planner-facing id for one verified shape on one auth-qualified Atlas site key."""
    return f"{site_key}:{shape_key}"


def split_action_id(action_id: str) -> tuple[str, str] | None:
    """Split ``site-key:shape-key`` without being confused by a host port."""
    if not isinstance(action_id, str) or ":" not in action_id:
        return None
    site_key, shape_key = action_id.rsplit(":", 1)
    if not site_key.strip() or not shape_key.strip():
        return None
    return site_key.strip(), shape_key.strip()


def _json_obj(value: Any) -> dict[str, Any]:
    if isinstance(value, dict):
        return dict(value)
    if isinstance(value, str):
        try:
            parsed = json.loads(value or "{}")
        except (TypeError, ValueError):
            return {}
        return dict(parsed) if isinstance(parsed, dict) else {}
    return {}


def _sig_leaf_type(sig: dict[str, Any]) -> str:
    kind = str((sig or {}).get("kind") or "").casefold()
    if kind == "number":
        return "number"
    if kind == "bool":
        return "boolean"
    return "string"


def output_descriptor(answer_sig: dict[str, Any], step_contract: dict[str, Any] | None = None) -> dict[str, Any]:
    """Compact output type/field description; schema types win over answer-signature kinds."""
    sig = answer_sig if isinstance(answer_sig, dict) else {}
    contract = step_contract if isinstance(step_contract, dict) else {}
    schema = contract.get("output_schema") if isinstance(contract.get("output_schema"), dict) else {}
    declared_types = schema.get("field_types") if isinstance(schema.get("field_types"), dict) else {}
    if sig.get("records"):
        fields = {}
        for name in sig.get("fields") or schema.get("fields") or []:
            if isinstance(name, str):
                fields[name] = str(declared_types.get(name) or "string")
        return {"type": "records", "fields": fields}
    if isinstance(sig.get("fields"), dict):
        fields = {}
        for name, child in sig["fields"].items():
            fields[str(name)] = str(declared_types.get(name) or _sig_leaf_type(child if isinstance(child, dict) else {}))
        return {"type": "object", "fields": fields}
    if schema.get("fields"):
        fields = {str(name): str(declared_types.get(name) or "string") for name in schema.get("fields") or []}
        return {"type": "object", "fields": fields}
    return {"type": _sig_leaf_type(sig), "fields": {}}


def _clean_contract(raw: dict[str, Any], answer_sig: dict[str, Any]) -> dict[str, Any]:
    """The executable output contract persisted with a shape, with a conservative legacy fallback."""
    raw = raw if isinstance(raw, dict) else {}
    task_kind = raw.get("task_kind")
    if task_kind not in ("extract_value", "extract_records", "navigate", "mutate"):
        task_kind = "extract_records" if isinstance(answer_sig, dict) and answer_sig.get("records") else "extract_value"
    effect = raw.get("effect_class")
    if effect not in ("read_only", "session_write", "external_commit"):
        effect = "read_only"
    out: dict[str, Any] = {"task_kind": task_kind, "effect_class": effect}
    for key in ("output_schema", "postcondition"):
        if isinstance(raw.get(key), dict) and raw[key]:
            out[key] = json.loads(json.dumps(raw[key], ensure_ascii=False))
    if isinstance(raw.get("answer_format"), str) and raw["answer_format"].strip():
        out["answer_format"] = raw["answer_format"]
    if isinstance(raw.get("start_url"), str) and raw["start_url"].strip():
        out["start_url"] = raw["start_url"]
    return out


def _short_name(shape: dict[str, Any]) -> str:
    text = " ".join(str(shape.get("shape") or shape.get("example_task") or "verified browser action").split())
    text = text.rstrip("?.! ")
    return (text[:92] + "…") if len(text) > 93 else (text or "verified browser action")


def _verified_ts(value: Any) -> float:
    if not isinstance(value, str) or not value:
        return 0.0
    try:
        return time.mktime(time.strptime(value[:19], "%Y-%m-%dT%H:%M:%S"))
    except (ValueError, OverflowError):
        return 0.0


def _rank(shape: dict[str, Any]) -> tuple[float, float, int]:
    uses = int(shape.get("uses") or 0)
    fails = int(shape.get("fails") or 0)
    # The original verification is one success; a later failure lowers but never erases it.
    rate = (uses + 1.0) / (uses + fails + 1.0)
    return rate, _verified_ts(shape.get("verified_at")), uses


def _binding_for(shape: dict[str, Any], bindings: list[dict[str, Any]] | None) -> dict[str, Any]:
    rows = [b for b in bindings or [] if isinstance(b, dict) and b.get("shape_key") == shape.get("key")]
    if not rows:
        return {}
    example = str(shape.get("example_task") or "").strip()
    for row in rows:
        if str(row.get("task_key") or "").strip() == example:
            return row
    return rows[0]


def signature_from_shape(site_key: str, shape: dict[str, Any], *, bindings: list[dict[str, Any]] | None = None) -> dict[str, Any] | None:
    if not isinstance(shape, dict) or not shape.get("key"):
        return None
    answer_sig = _json_obj(shape.get("answer_sig"))
    step_contract = _clean_contract(_json_obj(shape.get("step_contract")), answer_sig)
    binding = _binding_for(shape, bindings)
    binding_sig = _json_obj(binding.get("answer_sig"))
    start_url = step_contract.get("start_url") or binding_sig.get("_start_url") or shape.get("start_url")
    if isinstance(start_url, str) and start_url.strip():
        step_contract["start_url"] = start_url.strip()
    slots = shape.get("slots") if isinstance(shape.get("slots"), dict) else {}
    fixed = shape.get("fixed") if isinstance(shape.get("fixed"), dict) else {}
    params = {
        str(name): {"example": value, "required": True}
        for name, value in sorted(slots.items())
        if isinstance(name, str) and name not in fixed
    }
    uses = int(shape.get("uses") or 0)
    fails = int(shape.get("fails") or 0)
    return {
        "action_id": action_id_for(site_key, str(shape["key"])),
        "shape_key": str(shape["key"]),
        "site_key": site_key,
        "name": _short_name(shape),
        "shape": str(shape.get("shape") or ""),
        "example_task": str(shape.get("example_task") or ""),
        "verified": True,
        "callable": True,
        "params": params,
        "param_names": sorted(params),
        "example_params": {name: detail["example"] for name, detail in params.items()},
        "start_url_template": step_contract.get("start_url"),
        "task_kind": step_contract["task_kind"],
        "effect_class": step_contract["effect_class"],
        "output": output_descriptor(answer_sig, step_contract),
        "output_contract": {k: v for k, v in step_contract.items() if k != "start_url"},
        "template": shape.get("template"),
        "track_record": {
            "uses": uses,
            "fails": fails,
            "success_rate": round((uses + 1.0) / (uses + fails + 1.0), 4),
            "last_verified": shape.get("verified_at"),
        },
    }


def _catalog_signature(site_key: str, item: dict[str, Any]) -> dict[str, Any] | None:
    if not isinstance(item, dict) or not item.get("name"):
        return None
    raw_params = item.get("params") if isinstance(item.get("params"), list) else []
    params: dict[str, Any] = {}
    for index, param in enumerate(raw_params):
        if isinstance(param, dict) and isinstance(param.get("name"), str):
            name = param["name"]
            example = param.get("example", "")
        elif isinstance(param, str):
            name, example = param, ""
        else:
            name, example = f"param{index + 1}", ""
        params[name] = {"example": example, "required": True}
    returns = [str(x) for x in item.get("returns") or [] if isinstance(x, str)]
    return {
        "action_id": f"{site_key}:template:{item['name']}",
        "site_key": site_key,
        "name": str(item.get("name")),
        "doc": str(item.get("doc") or "")[:240],
        "verified": False,
        "callable": False,
        "unverified_template": True,
        "params": params,
        "param_names": sorted(params),
        "example_params": {name: detail["example"] for name, detail in params.items()},
        "task_kind": "extract_records" if item.get("kind") == "list" else "extract_value",
        "effect_class": "read_only",
        "output": {"type": "records" if item.get("kind") == "list" else "object",
                   "fields": {name: "string" for name in returns}},
        "track_record": {"uses": 0, "fails": 0, "success_rate": 0.0, "last_verified": None},
    }


def build_action_signatures(site_key: str, *, shapes: list[dict[str, Any]] | None = None,
                            catalog_entries: list[dict[str, Any]] | None = None,
                            bindings: list[dict[str, Any]] | None = None,
                            limit: int = MAX_ACTIONS_PER_HOST) -> list[dict[str, Any]]:
    """Build the bounded planner-facing list, ranked by success rate then verification recency."""
    rows = list(shapes or [])
    rows.sort(key=_rank, reverse=True)
    out: list[dict[str, Any]] = []
    for shape in rows:
        sig = signature_from_shape(site_key, shape, bindings=bindings)
        if sig is not None:
            out.append(sig)
        if len(out) >= max(1, int(limit)):
            return out
    if not out:
        for item in list(catalog_entries or [])[: max(1, int(limit))]:
            sig = _catalog_signature(site_key, item)
            if sig is not None:
                out.append(sig)
    return out[: max(1, int(limit))]


def shape_bindings(site_key: str) -> list[dict[str, Any]]:
    """Best-effort indexed donor rows; absence of this store helper is not fatal."""
    try:
        fn = getattr(store, "shape_bindings", None)
        if callable(fn):
            rows = fn(site_key)
            return list(rows) if isinstance(rows, list) else []
    except Exception:  # noqa: BLE001 - signatures must remain inspectable
        pass
    return []


def action_signatures(site_key: str, *, limit: int = MAX_ACTIONS_PER_HOST,
                      catalog_entries: list[dict[str, Any]] | None = None) -> list[dict[str, Any]]:
    try:
        shapes = store.shapes_for(site_key)
    except Exception:  # noqa: BLE001
        shapes = []
    return build_action_signatures(site_key, shapes=shapes, catalog_entries=catalog_entries,
                                   bindings=shape_bindings(site_key), limit=limit)


def find_action(site_key: str, action_id: str, *, limit: int = MAX_ACTIONS_PER_HOST) -> tuple[dict[str, Any] | None, list[dict[str, Any]]]:
    signatures = action_signatures(site_key, limit=limit)
    return next((s for s in signatures if s.get("action_id") == action_id), None), signatures


def compact_valid_actions(signatures: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [
        {"action_id": s.get("action_id"), "params": sorted((s.get("params") or {}).keys()),
         "verified": bool(s.get("verified")), "callable": bool(s.get("callable"))}
        for s in signatures[:MAX_ACTIONS_PER_HOST]
    ]


def validate_param_name(name: Any) -> bool:
    return isinstance(name, str) and bool(_PARAM_NAME_RE.fullmatch(name))


def validate_params(signature: dict[str, Any], params: dict[str, Any]) -> tuple[dict[str, str] | None, str | None]:
    """Require exactly the shape's variable slots and normalize scalar values for script params."""
    expected = sorted((signature.get("params") or {}).keys())
    if not isinstance(params, dict):
        return None, "params must be an object; expected params: " + ", ".join(expected)
    missing = [name for name in expected if name not in params]
    extra = [str(name) for name in params if name not in expected]
    if missing or extra:
        bits = []
        if missing:
            bits.append("missing: " + ", ".join(missing))
        if extra:
            bits.append("unexpected: " + ", ".join(extra))
        return None, ("params do not match action signature (" + "; ".join(bits) + "); expected params: "
                      + ", ".join(expected))
    out: dict[str, str] = {}
    for name in expected:
        value = params.get(name)
        if value is None or isinstance(value, (bool, dict, list, tuple, set)):
            return None, f"param {name!r} must be a non-empty scalar string/number"
        text = str(value).strip()
        if not text:
            return None, f"param {name!r} must be non-empty"
        out[name] = text
    return out, None


def render_task_text(example_task: str, donor_params: dict[str, Any], params: dict[str, str]) -> tuple[str | None, str | None]:
    """Render the stored donor task with new slot values, preserving its exact static wording."""
    text = str(example_task or "")
    if not text.strip():
        return None, "stored action has no donor task template"
    donor = {str(k): str(v) for k, v in (donor_params or {}).items()}
    replacements: dict[str, str] = {}
    for name, old in donor.items():
        if name not in params:
            continue
        new = str(params[name])
        if old in replacements and replacements[old] != new:
            return None, f"donor slots collapse to the same value {old!r}; the task template cannot be rebuilt unambiguously"
        replacements[old] = new
    missing = [old for old in replacements if old and old not in text]
    if missing:
        return None, "donor parameter value(s) not found in the stored task template: " + ", ".join(sorted(set(missing)))
    if not replacements:
        return text.strip(), None
    pattern = re.compile("|".join(re.escape(x) for x in sorted(replacements, key=len, reverse=True)))
    rendered = pattern.sub(lambda match: replacements[match.group(0)], text)
    return rendered.strip(), None


def _url_forms(value: str) -> list[str]:
    text = str(value)
    parts = re.findall(r"[a-z0-9]+", text.casefold())
    forms = [text, quote(text, safe=""), quote_plus(text)]
    if parts:
        forms.extend(["-".join(parts), "_".join(parts), "".join(parts)])
    return list(dict.fromkeys(x for x in forms if x))


def render_start_url(template: str | None, donor_params: dict[str, Any], params: dict[str, str]) -> str | None:
    """Substitute slot values in a donor start URL, including common encoded/slug spellings."""
    if not template:
        return None
    out = str(template)
    for name, donor_value in (donor_params or {}).items():
        if name not in params:
            continue
        old_forms = _url_forms(str(donor_value))
        new_forms = _url_forms(str(params[name]))
        for old, new in zip(old_forms, new_forms):
            if old and old in out:
                out = out.replace(old, new)
                break
    return out
