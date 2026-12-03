"""Planner-facing callable action signatures built from Atlas's verified script store.

Action names, parameters, output shape and start URLs are derived from verified shape rows
(or, clearly flagged, from the map catalog). There is no site-, task-, or eval-specific data here.
"""
from __future__ import annotations

import inspect
import json
import re
import time
from typing import Any
from urllib.parse import quote, quote_plus, urlsplit, urlunsplit

from .. import store
from ..contract import output_contract_key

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
    schema_type = schema.get("type")
    if isinstance(schema_type, str):
        aliases = {"str": "string", "int": "integer", "float": "number", "double": "number",
                   "decimal": "number", "bool": "boolean"}
        scalar = aliases.get(schema_type.strip().casefold(), schema_type.strip().casefold())
        if scalar in {"string", "number", "integer", "boolean"}:
            return {"type": scalar, "fields": {}}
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


def _normalized_text(text: Any) -> str:
    return " ".join(str(text or "").split())


def _when_to_use(shape_text: Any, task_kind: str, effect_class: str) -> str:
    shape_text = _normalized_text(shape_text) or "the stored donor task pattern"
    return f"Use when the task matches {shape_text!r} and needs a {task_kind} ({effect_class}) browser action."


def _call_example(action_id: str, params: dict[str, Any]) -> dict[str, Any]:
    return {"type": "call_action", "action_id": action_id,
            "params": dict(sorted((params or {}).items()))}


def _substitution_mode(location: dict[str, Any]) -> str:
    task = isinstance((location or {}).get("task"), dict)
    url = bool((location or {}).get("url"))
    if task and url:
        return "task+url"
    if task:
        return "task"
    if url:
        return "url"
    return "none"


def _slot_bindings(variable_params: dict[str, Any], fixed_params: dict[str, Any],
                   slot_locations: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """Compact per-slot binding facts a planner can use to repair a bad call."""
    out: dict[str, dict[str, Any]] = {}
    for name in sorted(variable_params or {}):
        location = slot_locations.get(name) if isinstance(slot_locations.get(name), dict) else {}
        parameterisable = bool(location.get("parameterisable"))
        out[str(name)] = {
            "canonical_param": str(name),
            "planner_param": str(name),
            "substitution": _substitution_mode(location),
            "fixed": False,
            "parameterisable": parameterisable,
            "reason": location.get("reason"),
        }
    for name in sorted(fixed_params or {}):
        out[str(name)] = {
            "canonical_param": str(name),
            "planner_param": str(name),
            "substitution": "none",
            "fixed": True,
            "parameterisable": False,
            "reason": "fixed constant",
        }
    return out


def _compact_slot_bindings(bindings: dict[str, Any]) -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    for name, detail in sorted((bindings or {}).items()):
        if not isinstance(detail, dict):
            continue
        out[str(name)] = {
            "canonical_param": detail.get("canonical_param", name),
            "planner_param": detail.get("planner_param", name),
            "substitution": detail.get("substitution", "none"),
            "fixed": bool(detail.get("fixed")),
            "parameterisable": bool(detail.get("parameterisable")),
        }
    return out


def _param_type_name(value: Any) -> str:
    if isinstance(value, bool):
        return "bool"
    if isinstance(value, int):
        return "int"
    if isinstance(value, float):
        return "float"
    if isinstance(value, str):
        return "str"
    if value is None:
        return "unknown"
    return type(value).__name__


def _typed_param_names(params: dict[str, Any]) -> str:
    names = []
    for name in sorted(params or {}, key=str):
        detail = params.get(name) if isinstance(params.get(name), dict) else {}
        type_name = detail.get("type") if isinstance(detail.get("type"), str) else _param_type_name(detail.get("example"))
        names.append(f"{name} ({type_name})")
    return ", ".join(names)


def _planner_hint(signature: dict[str, Any]) -> str:
    """Planner-facing parameter shape without ever serializing donor/fixed values into errors."""
    bits = []
    params = signature.get("params") if isinstance(signature.get("params"), dict) else {}
    if params:
        bits.append("expected params: " + _typed_param_names(params))
    fixed = signature.get("fixed_params") if isinstance(signature.get("fixed_params"), dict) else {}
    if fixed:
        fixed_types = {name: {"example": fixed[name], "type": _param_type_name(fixed[name])} for name in fixed}
        bits.append("fixed params: " + _typed_param_names(fixed_types))
    return "; action hint: " + "; ".join(bits) if bits else ""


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


def _step_contract_key(step_contract: dict[str, Any]) -> str:
    """Fingerprint the reusable output contract carried by a shape row."""
    try:
        return output_contract_key({
            "task": "action-contract",
            "task_kind": step_contract.get("task_kind") or "extract_value",
            "effect_class": step_contract.get("effect_class") or "read_only",
            "output_schema": step_contract.get("output_schema"),
            "postcondition": step_contract.get("postcondition"),
            "answer_format": step_contract.get("answer_format"),
        })
    except Exception:  # noqa: BLE001 - catalog construction must remain best-effort
        return ""


def _binding_for(shape: dict[str, Any], bindings: list[dict[str, Any]] | None,
                 contract_key: str | None = None) -> dict[str, Any]:
    """Choose the donor binding for this shape, preferring the exact output contract.

    Indexed bindings are newest-first and one shape may have been reused under more than one
    contract.  Picking merely the newest row can pair the shape with the wrong contract key (and
    the wrong persisted planner interface) on a warm repeat.  The donor example task remains the
    preferred row within the matching-contract subset.
    """
    rows = [b for b in bindings or [] if isinstance(b, dict) and b.get("shape_key") == shape.get("key")]
    if not rows:
        return {}
    if contract_key is not None:
        matching = [row for row in rows if str(row.get("contract_key") or "") == contract_key]
        if not matching:
            return {}
        rows = matching
    example = str(shape.get("example_task") or "").strip()
    for row in rows:
        if str(row.get("task_key") or "").strip() == example:
            return row
    return rows[0]


def _exact_spans(text: str, needle: str) -> list[tuple[int, int]]:
    """Every exact occurrence, including self-overlapping ones, as half-open character spans."""
    if not text or not needle:
        return []
    return [(m.start(), m.start() + len(needle)) for m in re.finditer(r"(?=" + re.escape(needle) + r")", text)]


def _is_word_char(char: str) -> bool:
    return bool(char and re.match(r"\w", char))


def _is_whole_token_occurrence(text: str, needle: str, span: tuple[int, int]) -> bool:
    """Boundary-check one donor occurrence only where the donor edge is a word character."""
    if not needle:
        return False
    start, end = span
    if _is_word_char(needle[0]) and start > 0 and _is_word_char(text[start - 1]):
        return False
    if _is_word_char(needle[-1]) and end < len(text) and _is_word_char(text[end]):
        return False
    return True


def _normalized_task_text(text: Any) -> str:
    return " ".join(str(text or "").split()).casefold()


def _task_text_has_donor(text: Any, donor: Any) -> bool:
    """Conservative donor-in-task check, insensitive to capitalization and whitespace spelling."""
    raw = str(donor or "")
    if not raw:
        return False
    haystack = str(text or "")
    if raw in haystack:
        return True
    normalized = _normalized_task_text(raw)
    return bool(normalized and normalized in _normalized_task_text(haystack))


def _overlap(a: tuple[int, int], b: tuple[int, int]) -> bool:
    return a[0] < b[1] and b[0] < a[1]


def _shape_template_task_spans(example_task: str, shape_template: str, donor_params: dict[str, Any]) -> dict[str, tuple[int, int]] | None:
    """Locate donor values at the positions declared by ``{slot}`` placeholders in the stored shape.

    The example task must be an instantiation of that template.  If it is not, or a declared donor
    occurrence cannot be found unambiguously in that template position, there is no task substitution
    span at all; unrelated unique substrings are never slots.
    """
    template = str(shape_template or "")
    if not template or not re.search(r"\{[A-Za-z_]\w*\}", template):
        return None
    pieces = re.split(r"(\{[A-Za-z_]\w*\})", template)
    pattern = ""
    capture_slots: list[str] = []
    for piece in pieces:
        match = re.fullmatch(r"\{([A-Za-z_]\w*)\}", piece or "")
        if match:
            name = match.group(1)
            if name not in donor_params or name in capture_slots:
                return None
            capture_slots.append(name)
            pattern += "(" + re.escape(str(donor_params.get(name) or "")) + ")"
        else:
            pattern += re.escape(piece)
    try:
        match = re.fullmatch(pattern, str(example_task or ""))
    except re.error:
        return None
    if match is None:
        return None
    return {name: match.span(index + 1) for index, name in enumerate(capture_slots)}


def _task_slot_locations(example_task: str, donor_params: dict[str, Any],
                         shape_template: str | None = None) -> dict[str, dict[str, Any]]:
    """Unique donor-value spans in the task text; repeats/overlaps are not parameterisable there."""
    text = str(example_task or "")
    names = [str(name) for name in donor_params or {}]
    spans: dict[str, tuple[int, int] | None] = {}
    problems: dict[str, str] = {}
    declared = _shape_template_task_spans(text, str(shape_template or ""), donor_params) if shape_template is not None else None
    use_declared_template = shape_template is not None and declared is not None
    for name in names:
        value = str((donor_params or {}).get(name) or "")
        if use_declared_template:
            spans[name] = declared.get(name) if declared else None
            continue
        # Semantic shape strings are not guaranteed to be exact task templates (case, punctuation and filler
        # wording can differ).  When they do not full-match, the safe fallback is still the strict positional
        # rule: one unique non-overlapping donor occurrence, never a repeated or ambiguous substring.
        found = _exact_spans(text, value)
        if len(found) == 1 and _is_whole_token_occurrence(text, value, found[0]):
            spans[name] = found[0]
        elif len(found) > 1:
            spans[name] = None
            problems[name] = (
                "no exact declared substitution span: donor value appears more than once in the task template"
                if shape_template is not None else
                "donor value appears more than once in the task template"
            )
        else:
            spans[name] = None
    for i, name in enumerate(names):
        if spans.get(name) is None:
            continue
        for other in names[i + 1:]:
            if spans.get(other) is not None and _overlap(spans[name], spans[other]):
                problems[name] = problems[other] = "donor slot values overlap in the task template"
                spans[name] = spans[other] = None
    return {
        name: {
            "location": ({"start": spans[name][0], "end": spans[name][1]} if spans.get(name) is not None else None),
            "problem": problems.get(name),
        }
        for name in names
    }


def _url_form_pairs(value: Any) -> list[tuple[str, str]]:
    text = str(value)
    parts = re.findall(r"[a-z0-9]+", text.casefold())
    pairs = [
        ("raw", text),
        ("quote", quote(text, safe="")),
        ("quote_plus", quote_plus(text)),
    ]
    if parts:
        pairs.extend([
            ("dash", "-".join(parts)),
            ("underscore", "_".join(parts)),
            ("compact", "".join(parts)),
        ])
    return [(form, spelling) for form, spelling in pairs if spelling]


def _value_as_form(value: str, form: str, component: str) -> str:
    if form == "quote":
        return quote(value, safe="")
    if form == "quote_plus":
        return quote_plus(value)
    parts = re.findall(r"[a-z0-9]+", value.casefold())
    if form == "dash":
        return "-".join(parts)
    if form == "underscore":
        return "_".join(parts)
    if form == "compact":
        return "".join(parts)
    # A raw donor spelling stays raw for ordinary scalar text.  Characters that would change URL
    # syntax are encoded instead of allowed to smuggle extra path/query structure into the component.
    if component == "query":
        return quote_plus(value) if re.search(r"[\s&#=+%]", value) else value
    return quote(value, safe="") if re.search(r"[\s/?#%]", value) else value


def _url_slot_locations(template: str | None, donor_params: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """Unique donor-value positions inside path/query/fragment, never the host or scheme."""
    names = [str(name) for name in donor_params or {}]
    out: dict[str, dict[str, Any]] = {name: {"locations": [], "problem": None} for name in names}
    if not template:
        return out
    try:
        parts = urlsplit(str(template))
    except ValueError:
        for name in names:
            out[name]["problem"] = "start URL template is invalid"
        return out
    components = {"path": parts.path or "", "query": parts.query or "", "fragment": parts.fragment or ""}
    per_slot_spans: dict[str, dict[str, list[tuple[int, int, str]]]] = {}
    for name in names:
        donor = str((donor_params or {}).get(name) or "")
        component_spans: dict[str, list[tuple[int, int, str]]] = {}
        problems: list[str] = []
        for component, text in components.items():
            by_span: dict[tuple[int, int], str] = {}
            for form, spelling in _url_form_pairs(donor):
                for start, end in _exact_spans(text, spelling):
                    by_span.setdefault((start, end), form)
            if len(by_span) > 1:
                problems.append(f"donor value appears more than once in URL {component}")
                component_spans[component] = []
            elif by_span:
                (start, end), form = next(iter(by_span.items()))
                component_spans[component] = [(start, end, form)]
            else:
                component_spans[component] = []
        per_slot_spans[name] = component_spans
        if problems:
            out[name]["problem"] = "; ".join(problems)
    # Overlaps between different slots in one URL component make both sides ambiguous there.
    for component in components:
        occupants: list[tuple[str, tuple[int, int, str]]] = []
        for name in names:
            occupants.extend((name, span) for span in per_slot_spans.get(name, {}).get(component, []))
        for i, (name, span) in enumerate(occupants):
            for other, other_span in occupants[i + 1:]:
                if name != other and _overlap(span[:2], other_span[:2]):
                    per_slot_spans[name][component] = []
                    per_slot_spans[other][component] = []
                    problem = f"donor slot values overlap in URL {component}"
                    out[name]["problem"] = out[other]["problem"] = problem
    for name in names:
        locations = []
        for component in ("path", "query", "fragment"):
            for start, end, form in per_slot_spans.get(name, {}).get(component, []):
                locations.append({"component": component, "start": start, "end": end, "form": form})
        out[name]["locations"] = locations
    return out


def build_slot_locations(example_task: str, start_url: str | None, donor_params: dict[str, Any],
                         shape_template: str | None = None) -> dict[str, dict[str, Any]]:
    """Persist positional slot locations in a planner-facing signature.

    A slot is parameterisable only when every donor-text/URL component where its donor value occurs
    gives one unique, non-overlapping position.  Otherwise it remains callable with the donor value
    but a different value is rejected before execution.
    """
    task_locations = _task_slot_locations(str(example_task or ""), donor_params, shape_template)
    url_locations = _url_slot_locations(start_url, donor_params)
    out: dict[str, dict[str, Any]] = {}
    for name in donor_params or {}:
        key = str(name)
        problems = []
        for problem in (task_locations.get(key, {}).get("problem"), url_locations.get(key, {}).get("problem")):
            if problem and problem not in problems:
                problems.append(problem)
        task_location = task_locations.get(key, {}).get("location")
        url_locs = url_locations.get(key, {}).get("locations") or []
        if task_location is None and not url_locs:
            problems.append("donor value has no unambiguous substitution location in task or start_url")
        donor_text = str((donor_params or {}).get(key) or "")
        out[key] = {
            "task": task_location,
            "task_occurs": _task_text_has_donor(example_task, donor_text),
            "url": url_locs,
            "parameterisable": not problems,
            "reason": "; ".join(problems) or None,
        }
    return out


def _replace_spans(text: str, replacements: list[tuple[int, int, str]]) -> str:
    """Apply replacements positionally against the original text in one non-cascading pass."""
    ordered = sorted(replacements, key=lambda item: item[0], reverse=True)
    for (start, end, _new), (next_start, next_end, _next_new) in zip(ordered, ordered[1:]):
        if next_end > start:
            raise ValueError("slot substitution locations overlap")
    out = text
    for start, end, new in ordered:
        out = out[:start] + new + out[end:]
    return out


def _valid_code_sha(value: Any) -> bool:
    return isinstance(value, str) and len(value) == 64 and all(char in "0123456789abcdef" for char in value)


def _site_auth_state(site_key: str) -> str:
    _host, sep, state = str(site_key or "").partition("#")
    return state if sep else "anon"


def _is_public_sync_candidate(site_key: str, *, effect_class: str, auth_state: str,
                              code_sha: str | None, verified: bool, private: bool) -> bool:
    """Affirmative public-sync gate, using the store's current metadata-aware predicate when present."""
    metadata = {
        "effect_class": effect_class,
        "auth_state": auth_state,
        "code_sha": code_sha,
        "verified": bool(verified),
        "private": bool(private),
    }
    if (effect_class != "read_only" or auth_state != "anon" or private or verified is not True
            or not _valid_code_sha(code_sha)):
        return False
    fn = getattr(store, "is_public_sync_candidate", None)
    if not callable(fn):
        return False
    try:
        parameters = inspect.signature(fn).parameters
        accepts_metadata = (
            any(param.kind == inspect.Parameter.VAR_KEYWORD for param in parameters.values())
            or all(name in parameters for name in metadata)
        )
    except (TypeError, ValueError):
        accepts_metadata = False
    try:
        if accepts_metadata:
            return bool(fn(site_key, **metadata))
        return bool(fn(site_key))
    except Exception:  # noqa: BLE001 - public synchronization fails closed
        return False


def signature_from_shape(site_key: str, shape: dict[str, Any], *, bindings: list[dict[str, Any]] | None = None) -> dict[str, Any] | None:
    if not isinstance(shape, dict) or not shape.get("key"):
        return None
    answer_sig = _json_obj(shape.get("answer_sig"))
    step_contract = _clean_contract(_json_obj(shape.get("step_contract")), answer_sig)
    step_contract_key = _step_contract_key(step_contract)
    binding = _binding_for(shape, bindings, contract_key=step_contract_key)
    binding_sig = _json_obj(binding.get("answer_sig"))
    start_url = step_contract.get("start_url") or binding_sig.get("_start_url") or shape.get("start_url")
    if isinstance(start_url, str) and start_url.strip():
        step_contract["start_url"] = start_url.strip()
    slots = shape.get("slots") if isinstance(shape.get("slots"), dict) else {}
    fixed = shape.get("fixed") if isinstance(shape.get("fixed"), dict) else {}
    donor_params = {str(name): value for name, value in sorted(slots.items()) if isinstance(name, str) and name not in fixed}
    slot_locations = build_slot_locations(str(shape.get("example_task") or ""), step_contract.get("start_url"),
                                          donor_params, str(shape.get("shape") or ""))
    params = {}
    for name, value in donor_params.items():
        location = slot_locations.get(name) or {}
        params[name] = {
            "example": value,
            "required": True,
            "parameterisable": bool(location.get("parameterisable")),
        }
        if location.get("reason"):
            params[name]["fixed_reason"] = location["reason"]
    uses = int(shape.get("uses") or 0)
    fails = int(shape.get("fails") or 0)
    action_id = action_id_for(site_key, str(shape["key"]))
    example_params = {name: detail["example"] for name, detail in params.items()}
    output = output_descriptor(answer_sig, step_contract)
    output_contract = {k: v for k, v in step_contract.items() if k != "start_url"}
    contract_key = step_contract_key
    fixed_params = dict(sorted((fixed or {}).items()))
    canonical_params = dict(sorted(donor_params.items()))
    sig = {
        "action_id": action_id,
        "shape_key": str(shape["key"]),
        "site_key": site_key,
        "name": _short_name(shape),
        "shape": str(shape.get("shape") or ""),
        "example_task": str(shape.get("example_task") or ""),
        "verified": True,
        "callable": True,
        "params": params,
        "param_names": sorted(params),
        "example_params": example_params,
        "canonical_params": canonical_params,
        "canonical_example_params": dict(canonical_params),
        "shape_example_params": dict(canonical_params),
        "fixed_params": fixed_params,
        "slot_bindings": _slot_bindings(donor_params, fixed_params, slot_locations),
        "when_to_use": _when_to_use(shape.get("shape"), step_contract["task_kind"], step_contract["effect_class"]),
        "call_example": _call_example(action_id, example_params),
        "contract_key": contract_key,
        "slot_locations": slot_locations,
        "start_url_template": step_contract.get("start_url"),
        "task_kind": step_contract["task_kind"],
        "effect_class": step_contract["effect_class"],
        "output": output,
        "output_contract": output_contract,
        "template": shape.get("template"),
        "track_record": {
            "uses": uses,
            "fails": fails,
            "success_rate": round((uses + 1.0) / (uses + fails + 1.0), 4),
            "last_verified": shape.get("verified_at"),
        },
    }
    code_sha = binding.get("code_sha") or shape.get("shape_code_sha")
    verified = bool(shape.get("verified_at") or shape.get("verified") is True
                    or binding.get("verified_at") or binding.get("verified") is True)
    private = bool(shape.get("private") or binding.get("private") or step_contract.get("private"))
    if _is_public_sync_candidate(
            site_key,
            effect_class=step_contract["effect_class"],
            auth_state=_site_auth_state(site_key),
            code_sha=code_sha,
            verified=verified,
            private=private):
        canonical_schema = step_contract.get("output_schema") if isinstance(step_contract.get("output_schema"), dict) else output
        fingerprint = store.public_action_fingerprint(
            str(site_key).partition("#")[0], str(shape["key"]), code_sha,
            shape.get("shape_map_version"), canonical_schema, contract_key)
        sig["public_fingerprint"] = fingerprint
        sig["public_action_fingerprint"] = fingerprint
        sig["public_sync_eligible"] = True
    return sig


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


def with_persisted_action_interface(site_key: str, signature: dict[str, Any] | None) -> dict[str, Any] | None:
    """Apply the durable create_action interface, if one exists, to a canonical shape signature."""
    if not isinstance(signature, dict) or not signature.get("shape_key"):
        return signature
    try:
        interface = store.get_action_interface(site_key, str(signature.get("shape_key") or ""),
                                               str(signature.get("contract_key") or ""))
    except Exception:  # noqa: BLE001 - inspection stays available if the local store schema is old
        return signature
    if not isinstance(interface, dict):
        return signature
    return apply_param_aliases(signature, interface.get("param_aliases"), interface.get("fixed_params"))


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
        sig = with_persisted_action_interface(site_key, sig)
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
    """Resolve one exact action id, independent of the bounded planner-facing top-N catalog.

    ``limit`` bounds what the planner is shown, not what may be executed.  A warm plan stores the
    precise immutable action id; evicting that id from the display catalog must not make replay
    report it as unknown merely because newer or more successful shapes outranked it.
    """
    try:
        shape_count = len(store.shapes_for(site_key) or [])
    except Exception:  # noqa: BLE001 - fall back to the ordinary catalog size
        shape_count = 0
    signatures = action_signatures(site_key, limit=max(int(limit), shape_count, 1))
    return next((s for s in signatures if s.get("action_id") == action_id), None), signatures


def compact_valid_actions(signatures: list[dict[str, Any]]) -> list[dict[str, Any]]:
    compact = []
    for s in signatures[:MAX_ACTIONS_PER_HOST]:
        row = {"action_id": s.get("action_id"), "params": sorted((s.get("params") or {}).keys()),
               "verified": bool(s.get("verified")), "callable": bool(s.get("callable")),
               "when_to_use": s.get("when_to_use"), "call_example": s.get("call_example"),
               "canonical_params": sorted((s.get("canonical_params") or {}).keys())
               if isinstance(s.get("canonical_params"), dict) else s.get("canonical_params"),
               "fixed_params": s.get("fixed_params") or {},
               "slot_bindings": _compact_slot_bindings(s.get("slot_bindings") or {})}
        if s.get("public_fingerprint"):
            row["public_fingerprint"] = s["public_fingerprint"]
        compact.append(row)
    return compact


def validate_param_name(name: Any) -> bool:
    return isinstance(name, str) and bool(_PARAM_NAME_RE.fullmatch(name))


def align_declared_params(slot_donors: dict[str, Any], declared: dict[str, Any]) -> tuple[dict[str, str] | None, dict[str, Any], str | None]:
    """Map create_action-declared names onto stored slot names by exact donor value.

    Returns ``(aliases, fixed_constants, error)`` where aliases are planner-name -> stored-slot.
    Slots not claimed by declared planner params are constants for this created action.  Any missing,
    duplicate or contested value match is ambiguous: callers must keep the action donor-value-only.
    """
    slots = {str(name): value for name, value in (slot_donors or {}).items()}
    params = {str(name): str(value) for name, value in (declared or {}).items()}
    aliases: dict[str, str] = {}
    used: dict[str, str] = {}
    problems: list[str] = []
    for planner_name, value in sorted(params.items()):
        matches = sorted(slot for slot, donor in slots.items() if str(donor) == value)
        if len(matches) != 1:
            problems.append(
                f"{planner_name!r} matches {len(matches)} stored slot(s) for value {value!r}"
            )
            continue
        slot = matches[0]
        if slot in used and used[slot] != planner_name:
            problems.append(f"value for {planner_name!r} is contested with {used[slot]!r} at slot {slot!r}")
            continue
        aliases[planner_name] = slot
        used[slot] = planner_name
    if len(aliases) != len(params) or problems:
        detail = "; ".join(problems) or "declared params do not cover distinct stored slot donor values"
        return None, {}, "ambiguous planner-param-to-shape-slot mapping: " + detail
    fixed = {slot: donor for slot, donor in slots.items() if slot not in used}
    return aliases, fixed, None


def canonical_example_params(signature: dict[str, Any]) -> dict[str, Any]:
    """The donor-value map keyed by canonical shape slot, even for an already aliased signature."""
    if not isinstance(signature, dict):
        return {}
    canonical = signature.get("canonical_params")
    if isinstance(canonical, dict):
        return dict(canonical)
    shape_examples = signature.get("shape_example_params")
    if isinstance(shape_examples, dict):
        return dict(shape_examples)
    examples = signature.get("example_params")
    return dict(examples) if isinstance(examples, dict) else {}


def _canonical_param_details(signature: dict[str, Any], canonical_examples: dict[str, Any]) -> dict[str, dict[str, Any]]:
    details = signature.get("params") if isinstance(signature.get("params"), dict) else {}
    existing_aliases = signature.get("param_aliases") if isinstance(signature.get("param_aliases"), dict) else {}
    locations = signature.get("slot_locations") if isinstance(signature.get("slot_locations"), dict) else {}
    out: dict[str, dict[str, Any]] = {}
    for key, raw_detail in details.items():
        detail = dict(raw_detail) if isinstance(raw_detail, dict) else {"example": raw_detail}
        canonical = detail.get("canonical_param") if isinstance(detail.get("canonical_param"), str) else None
        key = str(key)
        if canonical not in canonical_examples:
            if key in canonical_examples:
                canonical = key
            elif str(existing_aliases.get(key) or "") in canonical_examples:
                canonical = str(existing_aliases[key])
        if isinstance(canonical, str) and canonical in canonical_examples and canonical not in out:
            detail["example"] = canonical_examples[canonical]
            detail["canonical_param"] = canonical
            out[canonical] = detail
    for name, example in canonical_examples.items():
        key = str(name)
        if key in out:
            continue
        location = locations.get(key) if isinstance(locations.get(key), dict) else {}
        detail = {
            "example": example,
            "required": True,
            "parameterisable": bool(location.get("parameterisable")),
            "canonical_param": key,
        }
        if location.get("reason"):
            detail["fixed_reason"] = location["reason"]
        out[key] = detail
    return out


def apply_param_aliases(signature: dict[str, Any], aliases: dict[str, str] | None,
                        fixed_constants: dict[str, Any] | None, *, error: str | None = None) -> dict[str, Any]:
    """Return a pure in-memory signature callable under planner-declared aliases."""
    out = json.loads(json.dumps(signature, ensure_ascii=False, default=str))
    canonical_examples = canonical_example_params(out)
    canonical_details = _canonical_param_details(out, canonical_examples)
    out["canonical_params"] = dict(canonical_examples)
    out["canonical_example_params"] = dict(canonical_examples)
    out["shape_example_params"] = dict(canonical_examples)
    normalized_aliases = {str(k): str(v) for k, v in (aliases or {}).items()}
    if error:
        out["donor_value_only"] = True
        out["param_alias_error"] = error
        out["params"] = canonical_details
        out["param_names"] = sorted(canonical_details)
        out["example_params"] = {name: detail.get("example") for name, detail in canonical_details.items()}
        out.pop("param_aliases", None)
        for detail in canonical_details.values():
            if isinstance(detail, dict):
                detail["parameterisable"] = False
                detail["fixed_reason"] = error
        for canonical, detail in (out.get("slot_bindings") or {}).items():
            if isinstance(detail, dict):
                detail["planner_param"] = canonical
                detail["parameterisable"] = False
                detail["reason"] = error
        if isinstance(out.get("call_example"), dict):
            out["call_example"] = {**out["call_example"], "params": dict(sorted(out["example_params"].items()))}
        return out
    aliases = normalized_aliases
    fixed_constants = {str(k): v for k, v in (fixed_constants or {}).items()}
    base_fixed = {str(k): v for k, v in (out.get("fixed_params") or {}).items()}
    merged_fixed = {**base_fixed, **fixed_constants}
    aliased_params: dict[str, Any] = {}
    example_params: dict[str, Any] = {}
    for planner_name, slot in sorted(aliases.items()):
        detail = canonical_details.get(slot)
        if not isinstance(detail, dict):
            continue
        copied = dict(detail)
        copied["canonical_param"] = slot
        aliased_params[planner_name] = copied
        example_params[planner_name] = copied.get("example")
    out["params"] = aliased_params
    out["param_names"] = sorted(aliased_params)
    out["example_params"] = example_params
    out["param_aliases"] = aliases
    out["fixed_params"] = merged_fixed
    if merged_fixed:
        out["fixed_constant_params"] = sorted(merged_fixed)
    else:
        out.pop("fixed_constant_params", None)
    inverse = {slot: planner for planner, slot in aliases.items()}
    bindings = out.get("slot_bindings") if isinstance(out.get("slot_bindings"), dict) else {}
    locations = out.get("slot_locations") if isinstance(out.get("slot_locations"), dict) else {}
    for canonical, detail in bindings.items():
        if not isinstance(detail, dict):
            continue
        detail["planner_param"] = inverse.get(canonical, canonical)
        if canonical in merged_fixed:
            detail["fixed"] = True
            detail["parameterisable"] = False
            detail["substitution"] = "none"
            detail["reason"] = detail.get("reason") or "fixed constant"
        else:
            location = locations.get(canonical) if isinstance(locations.get(canonical), dict) else {}
            detail["fixed"] = False
            detail["parameterisable"] = bool(location.get("parameterisable"))
            detail["substitution"] = _substitution_mode(location)
            detail["reason"] = location.get("reason")
    if isinstance(out.get("call_example"), dict):
        out["call_example"] = {**out["call_example"], "params": dict(sorted(example_params.items()))}
    return out


def action_interface_matches_canonical(base_signature: dict[str, Any], interface_signature: dict[str, Any]) -> bool:
    """Whether an aliased interface is exactly justified by the pinned donor signature."""
    canonical = canonical_example_params(base_signature)
    if not canonical or not isinstance(interface_signature, dict):
        return False
    aliases = interface_signature.get("param_aliases")
    if not isinstance(aliases, dict) or not aliases:
        return False
    targets: set[str] = set()
    for planner, canonical_name in aliases.items():
        if not validate_param_name(planner) or not isinstance(canonical_name, str):
            return False
        if canonical_name not in canonical or canonical_name in targets:
            return False
        targets.add(canonical_name)
    fixed = interface_signature.get("fixed_params") if isinstance(interface_signature.get("fixed_params"), dict) else {}
    base_fixed = base_signature.get("fixed_params") if isinstance(base_signature.get("fixed_params"), dict) else {}
    for name, value in fixed.items():
        name = str(name)
        if name in targets:
            return False
        if name in canonical:
            if value != canonical[name]:
                return False
        elif name in base_fixed:
            if value != base_fixed[name]:
                return False
        else:
            return False
    if set(canonical) != targets | {str(name) for name in fixed if str(name) in canonical}:
        return False
    return (canonical_example_params(interface_signature) == canonical
            and interface_signature.get("shape_example_params") == canonical)


def validate_params(signature: dict[str, Any], params: dict[str, Any]) -> tuple[dict[str, str] | None, str | None]:
    """Require exactly the shape's variable slots and normalize scalar values for script params."""
    expected = sorted((signature.get("params") or {}).keys())
    if not isinstance(params, dict):
        return None, "params must be an object; expected params: " + ", ".join(expected) + _planner_hint(signature)
    missing = [name for name in expected if name not in params]
    extra = [str(name) for name in params if name not in expected]
    if missing or extra:
        bits = []
        if missing:
            bits.append("missing: " + ", ".join(missing))
        if extra:
            bits.append("unexpected: " + ", ".join(extra))
        return None, ("params do not match action signature (" + "; ".join(bits) + "); expected params: "
                      + ", ".join(expected) + _planner_hint(signature))
    out: dict[str, str] = {}
    details = signature.get("params") or {}
    aliases = signature.get("param_aliases") if isinstance(signature.get("param_aliases"), dict) else {}
    for name in expected:
        value = params.get(name)
        if value is None or isinstance(value, (bool, dict, list, tuple, set)):
            return None, f"param {name!r} must be a non-empty scalar string/number" + _planner_hint(signature)
        text = str(value).strip()
        if not text:
            return None, f"param {name!r} must be non-empty" + _planner_hint(signature)
        detail = details.get(name) if isinstance(details.get(name), dict) else {}
        donor = str(detail.get("example") or "")
        if detail.get("parameterisable") is False and text != donor:
            reason = detail.get("fixed_reason") or "its donor position is ambiguous"
            return None, (f"param {name!r} is not parameterisable ({reason}); use the pinned donor value"
                          + _planner_hint(signature))
        canonical = str(aliases.get(name) or name)
        out[canonical] = text
    return out, None


def _locations(example_task: str, start_url: str | None, donor_params: dict[str, Any],
               slot_locations: dict[str, Any] | None) -> dict[str, dict[str, Any]]:
    if isinstance(slot_locations, dict) and slot_locations:
        return {str(k): (v if isinstance(v, dict) else {}) for k, v in slot_locations.items()}
    return build_slot_locations(example_task, start_url, donor_params)


def render_task_text(example_task: str, donor_params: dict[str, Any], params: dict[str, str],
                     slot_locations: dict[str, Any] | None = None) -> tuple[str | None, str | None]:
    """Render donor task text by one positional pass at recorded slot spans."""
    text = str(example_task or "")
    if not text.strip():
        return None, "stored action has no donor task template"
    donor = {str(k): str(v) for k, v in (donor_params or {}).items()}
    locations = _locations(text, None, donor, slot_locations)
    replacements: list[tuple[int, int, str]] = []
    for name, old in donor.items():
        if name not in params or str(params[name]) == old:
            continue
        info = locations.get(name) or {}
        if info.get("parameterisable") is False:
            return None, f"param {name!r} is not parameterisable: {info.get('reason') or 'ambiguous donor position'}"
        loc = info.get("task") if isinstance(info.get("task"), dict) else None
        if loc is not None:
            start, end = int(loc.get("start")), int(loc.get("end"))
            if text[start:end] != old:
                return None, f"param {name!r} recorded task span does not contain its donor value"
            replacements.append((start, end, str(params[name])))
        elif old and _task_text_has_donor(text, old):
            return None, (f"param {name!r} cannot be rendered safely: its donor value appears in the task text "
                          "but no exact declared substitution span is available")
    try:
        return _replace_spans(text, replacements).strip(), None
    except ValueError as e:
        return None, str(e)


def render_start_url_checked(template: str | None, donor_params: dict[str, Any], params: dict[str, str],
                             slot_locations: dict[str, Any] | None = None) -> tuple[str | None, str | None]:
    """Render a URL by positional replacement inside path/query/fragment components."""
    if not template:
        return None, None
    try:
        parts = urlsplit(str(template))
    except ValueError as e:
        return None, f"stored action start_url is invalid: {e}"
    donor = {str(k): str(v) for k, v in (donor_params or {}).items()}
    locations = _locations("", str(template), donor, slot_locations)
    components = {"path": parts.path or "", "query": parts.query or "", "fragment": parts.fragment or ""}
    by_component: dict[str, list[tuple[int, int, str]]] = {"path": [], "query": [], "fragment": []}
    for name, old in donor.items():
        if name not in params or str(params[name]) == old:
            continue
        info = locations.get(name) or {}
        if info.get("parameterisable") is False:
            return None, f"param {name!r} is not parameterisable: {info.get('reason') or 'ambiguous donor position'}"
        for loc in info.get("url") or []:
            if not isinstance(loc, dict) or loc.get("component") not in by_component:
                continue
            component = str(loc["component"])
            start, end = int(loc.get("start")), int(loc.get("end"))
            form = str(loc.get("form") or "raw")
            expected = dict(_url_form_pairs(old)).get(form, old)
            if components.get(component, "")[start:end] != expected:
                return None, f"param {name!r} recorded URL span does not contain its donor value"
            new_text = _value_as_form(str(params[name]), form, component)
            by_component[component].append((start, end, new_text))
    components = {"path": parts.path or "", "query": parts.query or "", "fragment": parts.fragment or ""}
    try:
        rendered = {name: _replace_spans(text, by_component[name]) for name, text in components.items()}
    except ValueError as e:
        return None, str(e)
    return urlunsplit((parts.scheme, parts.netloc, rendered["path"], rendered["query"], rendered["fragment"])), None


def _valid_url_substitution_locations(info: dict[str, Any]) -> tuple[list[dict[str, Any]], bool]:
    """Whitelisted positional URL spans: path/query/fragment only, known form, positive integer span."""
    forms = {"raw", "quote", "quote_plus", "dash", "underscore", "compact"}
    valid: list[dict[str, Any]] = []
    malformed = False
    for loc in (info or {}).get("url") or []:
        if not isinstance(loc, dict) or loc.get("component") not in {"path", "query", "fragment"}:
            malformed = True
            continue
        try:
            start, end = int(loc.get("start")), int(loc.get("end"))
        except (TypeError, ValueError):
            malformed = True
            continue
        form = str(loc.get("form") or "raw")
        if form not in forms or start < 0 or end <= start:
            malformed = True
            continue
        valid.append({"component": loc["component"], "start": start, "end": end, "form": form})
    return valid, malformed


def validate_rendered_substitutions(donor_params: dict[str, Any], params: dict[str, str],
                                    slot_locations: dict[str, Any] | None,
                                    rendered_task: str | None, rendered_url: str | None) -> str | None:
    """Post-render consistency check: every declared donor span now carries the new value.

    A URL-only slot is allowed only when the donor value is absent from the donor task text (so no stale donor
    target remains there) and the URL substitution used a valid recorded positional span/form.
    """
    locations = slot_locations if isinstance(slot_locations, dict) else {}
    for name, old in (donor_params or {}).items():
        name = str(name)
        old = str(old)
        if name not in params or str(params[name]) == old:
            continue
        new = str(params[name])
        info = locations.get(name) if isinstance(locations.get(name), dict) else {}
        url_locs, malformed_urls = _valid_url_substitution_locations(info)
        if malformed_urls:
            return f"call_action param {name!r} has a malformed recorded URL substitution span"
        has_task_span = isinstance(info.get("task"), dict)
        if not has_task_span:
            donor_occurs = info.get("task_occurs")
            if donor_occurs is None:
                donor_occurs = _task_text_has_donor(rendered_task, old)
            url_only_ok = not donor_occurs and bool(url_locs) and bool(rendered_url)
            if not url_only_ok:
                return (f"call_action param {name!r} cannot be bound safely: the changed value has no "
                        "task-text substitution span; use create_action or run_step instead")
        if has_task_span and (not rendered_task or new not in rendered_task):
            return f"rendered task text does not contain substituted param {name!r} at its declared span"
        for loc in url_locs:
            expected = _value_as_form(new, str(loc.get("form") or "raw"), str(loc.get("component") or "path"))
            if not rendered_url or expected not in rendered_url:
                return f"rendered start_url does not contain substituted param {name!r} at its declared span"
    return None


def render_start_url(template: str | None, donor_params: dict[str, Any], params: dict[str, str],
                     slot_locations: dict[str, Any] | None = None) -> str | None:
    """Compatibility wrapper; callers that need planner-facing errors use render_start_url_checked."""
    rendered, error = render_start_url_checked(template, donor_params, params, slot_locations)
    return rendered if error is None else None
