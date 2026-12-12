"""Drift tolerance for saved-script replay: fingerprints, intent lookup, retargeting, patches.

Three mechanisms, all still checked by the same code checks and verifier as every reuse:

* fingerprint: a saved shape records the DOM skeleton of its entry page at verify time
  (shapes.fingerprint_json). Same token rules as digest.js, computed offline over HTML.
* intent lookup: a reworded task (same question kind, same or replacement slot values) or a moved host
  (same task, other site key) finds a saved script with no model call. A cheap preflight — load the
  script's entry page and compare fingerprints — gates the replay, and the verifier still
  decides the answer, so a wrong match falls through to a fresh write, never a wrong answer.
* patch: a refused replay gets ONE repair call whose edits may replace, insert or prepend
  steps in the saved script (an inserted consent banner heals by prepending a dismissal).

Env: ATLAS_INTENT=0 turns the intent lookup off; ATLAS_PATCH=0 turns the repair off.
"""
from __future__ import annotations

import ast
import os
import re
import time
from pathlib import Path
from urllib.parse import urlparse

from . import auth, compiled, store
from .tasktext import (
    currency_unit, lex, normalize_number_signs, same_static_cues, slot_span_ok, slot_value_kind,
    unique_value_spans, value_match_pattern,
)

PREFLIGHT_MIN = 0.55   # skeleton overlap needed before an intent-matched script may run
INTENT_MIN = 0.5       # slot-aware content-word F1 needed before an intent replay may run
HOST_MIN = 0.8         # word overlap for a task from another site to count as the same intent
MAX_EDITS = 8


def INTENT_ON() -> bool:
    return os.environ.get("ATLAS_INTENT", "1") == "1"


def PATCH_ON() -> bool:
    return os.environ.get("ATLAS_PATCH", "1") == "1"


# --- page fingerprint: DOM skeleton tokens over static HTML (same rules as atlas/digest.js) -----------------

_SKIP_TAGS = {"script", "style", "svg", "path", "noscript", "br", "span", "b", "i", "em", "strong", "#root"}
_BAD_CLASS = re.compile(r"\d{4,}|^(active|selected|hover|focus|open|current|visible|hidden|js-)", re.I)
_GEN_CLASS = re.compile(r"^[a-z]{1,3}-[A-Za-z0-9]{5,}$")
_GEN_ID_TAIL = re.compile(r"^[a-z]{0,3}[A-Za-z0-9]{1,6}$")


def _ok_class(c: str) -> bool:
    return bool(c) and len(c) < 40 and not _BAD_CLASS.search(c) and not _GEN_CLASS.match(c)


def _gen_id(i: str) -> bool:
    return bool(_GEN_ID_TAIL.match(i)) and bool(re.search(r"[A-Z0-9]", i[3:])) and not i.islower()


def _ok_id(i: str) -> bool:
    return bool(i) and len(i) < 50 and (len(i) >= 5 or "-" in i or "_" in i) \
        and not re.search(r"\d{3,}|^[0-9]|[:.]", i) and not _gen_id(i)


def skeleton_tokens(html: str) -> set[str]:
    """Structural tokens of a page (tag#id, tag.class with generated/volatile names filtered out)."""
    sk = set()
    try:
        root = compiled.parse(html)
    except Exception:  # noqa: BLE001 - unparseable HTML fingerprints as empty
        return sk
    for n in compiled.walk(root):
        if n.tag in _SKIP_TAGS:
            continue
        if _ok_id(n.attrs.get("id") or ""):
            sk.add(n.tag + "#" + n.attrs["id"])
        for c in (n.attrs.get("class") or "").split():
            if _ok_class(c):
                sk.add(n.tag + "." + c)
    return sk


def overlap(got: set, want) -> float:
    """Share of the stored fingerprint present on the live page."""
    want = set(want or [])
    return len(set(got) & want) / max(1, len(want))


def first_goto(code: str) -> str | None:
    """The URL literal of the first goto() call (the page the script starts on)."""
    try:
        tree = ast.parse(code)
    except SyntaxError:
        return None
    for n in ast.walk(tree):
        if isinstance(n, ast.Call) and n.args and isinstance(n.args[-1], ast.Constant) \
                and isinstance(n.args[-1].value, str):
            name = n.func.attr if isinstance(n.func, ast.Attribute) else \
                n.func.id if isinstance(n.func, ast.Name) else ""
            if name == "goto" and n.args[-1].value.startswith(("http://", "https://")):
                return n.args[-1].value
    return None


def entry_fingerprint(code: str, fallback_url: str | None = None) -> list[str] | None:
    """Skeleton of the script's entry page, fetched once at verify time. None when it cannot load."""
    url = first_goto(code) or fallback_url
    if not url:
        return None
    # Reuse a fresh preflight probe body when compiled.fetch has not been monkeypatched in tests,
    # avoiding a redundant synchronous HTTP round-trip on the cold save critical path.
    if getattr(compiled.fetch, "__module__", "") == "atlas.compiled":
        try:
            from . import siteprobe  # noqa: PLC0415
            now = time.time()
            url_norm = url.rstrip("/")
            with siteprobe._LOCK:
                for cache_key, (ts, val) in list(siteprobe._CACHE.items()):
                    c_url = cache_key[0] if isinstance(cache_key, tuple) else cache_key
                    c_norm = str(c_url or "").rstrip("/")
                    f_norm = str(val.get("final_url") or "").rstrip("/")
                    if (c_norm == url_norm or f_norm == url_norm) and now - ts < siteprobe.TTL_S:
                        body = val.get("body_text") or ""
                        if body and val.get("status") == 200 and not val.get("policy_blocked"):
                            return sorted(skeleton_tokens(body))
        except Exception:  # noqa: BLE001
            pass
    try:
        html, _, status = compiled.fetch(url)
    except Exception:  # noqa: BLE001 - a fingerprint is an optimisation; missing is fine
        return None
    return sorted(skeleton_tokens(html)) if html and status == 200 else None


def retarget_url(url: str, src_site: str, new_site: str) -> str:
    old, new = src_site.split("#")[0], new_site.split("#")[0]
    p = urlparse(url)
    if p.netloc == old or p.netloc.endswith("." + old):
        return p._replace(netloc=p.netloc[: len(p.netloc) - len(old)] + new).geturl()
    return url


def retarget(code: str, src_site: str, new_site: str) -> str:
    """The same script on a moved host: swap the old host for the new one inside string literals."""
    return code.replace(src_site.split("#")[0], new_site.split("#")[0])


# --- intent match (no model call) -------------------------------------------------------------------------

def fold(s) -> str:
    """Same normalisation as the matcher's code checks (scriptgen.fold; kept here to avoid a cycle)."""
    return " ".join(normalize_number_signs(str(s or "")).split()).casefold()


_STOP = set("the a an of to and on in what is for page its it from at with which go open find who whom".split())


def _words(text: str, drop: set[str] | None = None) -> set[str]:
    return set(re.findall(r"[a-z0-9]+", text.lower())) - _STOP - (drop or set())


def _slot_words(slots: dict) -> set[str]:
    return {w for v in (slots or {}).values() for w in re.findall(r"[a-z0-9]+", str(v).lower())}


MAX_INTENT_SLOT_TOKENS = 8


def _lex(text: str) -> list[tuple[str, int, int]]:
    """(canonical token, start, end), with quote style ignored for anchoring."""
    return lex(text)


def _value_span(example: str, value: str) -> re.Match | None:
    pattern = value_match_pattern(str(value))
    ex = normalize_number_signs(" ".join(example.split()))
    ms = list(re.finditer(pattern, ex, re.I)) if pattern else []
    return ms[0] if len(ms) == 1 else None


def _quoted(text: str, start: int, end: int) -> bool:
    """Whether the token span is enclosed in any one quote style (straight or curly)."""
    left, right = start - 1, end
    while left >= 0 and text[left].isspace():
        left -= 1
    while right < len(text) and text[right].isspace():
        right += 1
    pairs = {"'": "'", '"': '"', "“": "”", "‘": "’"}
    return left >= 0 and right < len(text) and pairs.get(text[left]) == text[right]


def _value_kind(text: str) -> str:
    return slot_value_kind(text)


_MONTHS = {"january", "february", "march", "april", "may", "june", "july", "august",
           "september", "october", "november", "december", "jan", "feb", "mar", "apr",
           "jun", "jul", "aug", "sep", "sept", "oct", "nov", "dec"}


def _slot_compatible(example: str, value: str) -> bool:
    """Same value family, currency unit, and identifier scaffold as the example slot."""
    kind, got = _value_kind(example), _value_kind(value)
    if kind == "text":
        return True
    if got != kind:
        return False
    if kind == "currency":
        return currency_unit(example) == currency_unit(value)
    if kind == "identifier":
        a = re.findall(r"[A-Za-z]+", example.casefold())
        b = re.findall(r"[A-Za-z]+", value.casefold())
        return (a and all(x in _MONTHS for x in a) and len(a) == len(b)
                and all(x in _MONTHS for x in b)) or a == b
    return True


def _example_context(example: str, value: str) -> tuple[list[str], list[str], bool, str] | None:
    """Up to three anchor tokens on either side of the example value, plus its quote/kind style."""
    ex = " ".join(example.split())
    m = _value_span(ex, value)
    if not m:
        return None
    tokens = _lex(ex)
    inside = [i for i, (_, start, end) in enumerate(tokens) if start >= m.start() and end <= m.end()]
    if not inside:
        return None
    left = [lit for lit, _, _ in tokens[:inside[0]]][-3:]
    right = [lit for lit, _, _ in tokens[inside[-1] + 1:]][:3]
    return left, right, _quoted(ex, m.start(), m.end()), _value_kind(value)


def _candidate_spans(task_text: str) -> list[dict]:
    """Every short word span that could be a slot value. Anchor evidence, not capitalization, decides."""
    tokens = _lex(task_text)
    out = []
    for i in range(len(tokens)):
        for j in range(i + 1, min(len(tokens), i + MAX_INTENT_SLOT_TOKENS) + 1):
            start, end = tokens[i][1], tokens[j - 1][2]
            if end - start > 120 or not slot_span_ok(task_text, start, end):
                continue
            out.append({"i": i, "j": j, "start": start, "end": end, "text": task_text[start:end],
                        "quoted": _quoted(task_text, start, end)})
    return out


def _left_anchor(ctx: list[str], tokens: list[tuple[str, int, int]], i: int) -> int:
    """Length of the longest example left-context suffix immediately before this candidate."""
    for n in range(min(len(ctx), i), 0, -1):
        if [lit for lit, _, _ in tokens[i - n:i]] == ctx[-n:]:
            return n
    return 0


def _right_anchor(ctx: list[str], tokens: list[tuple[str, int, int]], j: int) -> int:
    """Length of the longest example right-context prefix immediately after this candidate."""
    for n in range(min(len(ctx), len(tokens) - j), 0, -1):
        if [lit for lit, _, _ in tokens[j:j + n]] == ctx[:n]:
            return n
    return 0


def _extract_slot(task_text: str, example: str, value: str, candidates: list[dict]) -> tuple[str, int, int] | None:
    """One unambiguous anchored candidate for one slot. A verbatim mention with no anchor is never enough."""
    ctx = _example_context(example or "", value)
    tokens = _lex(task_text)
    if ctx is None:
        return None
    left, right, want_quoted, want_kind = ctx
    scored = []
    for c in candidates:
        if not _slot_compatible(str(value), c["text"]):
            continue
        lm, rm = _left_anchor(left, tokens, c["i"]), _right_anchor(right, tokens, c["j"])
        if not lm + rm:
            continue
        score = 2 * (lm + rm)
        if want_quoted and c["quoted"]:
            score += 2
        if want_kind != "text" and _value_kind(c["text"]) == want_kind:
            score += 1
        if score >= 3:
            scored.append((score, c))
    if not scored:
        return None
    top = max(score for score, _ in scored)
    best = {(c["start"], c["end"], c["text"]) for score, c in scored if score == top}
    if len(best) != 1:
        return None
    start, end, text = next(iter(best))
    return text.strip(), start, end


def _fill_detail(task_text: str, example: str, slots: dict) -> tuple[dict, list[tuple[int, int]]] | None:
    """Every slot's value and character span as the task asks it, or None when ambiguous/unanchored."""
    task_text = normalize_number_signs(task_text)
    candidates = _candidate_spans(task_text)
    params, spans = {}, []
    for k, v in (slots or {}).items():
        got = _extract_slot(task_text, example or "", v, candidates)
        if got is None:
            return None
        text, start, end = got
        if not text:
            return None
        params[k], spans = text, spans + [(start, end)]
    if any(a[1] > b[0] for a, b in zip(sorted(spans), sorted(spans)[1:])):
        return None
    return params, spans


def _fill(task_text: str, example: str, slots: dict) -> dict | None:
    """Every slot's value as the task asks it, or None when any one is ambiguous/unanchored.
    The positional anchors come from the example task — so "What does 'A' cost, now that
    'B' sold out?" fills the slot with A, not the verbatim-but-passing B."""
    got = _fill_detail(task_text, example, slots)
    return got[0] if got else None


def _example_slot_spans(example: str, slots: dict) -> tuple[str, list[tuple[int, int]]] | None:
    ex = normalize_number_signs(" ".join((example or "").split()))
    spans = []
    for v in (slots or {}).values():
        m = _value_span(ex, str(v))
        if not m:
            return None
        spans.append((m.start(), m.end()))
    return ex, spans


def _intent_score(task_text: str, example_task: str, slots: dict, params: dict | None = None) -> float:
    """Slot-aware content-word F1: both the example's question words and the new task's non-slot words."""
    drop = _slot_words(slots) | _slot_words(params or {})
    tw, base = _words(task_text, drop), _words(example_task, drop)
    both = len(tw & base)
    if not both:
        return 0.0
    recall, precision = both / max(1, len(base)), both / max(1, len(tw))
    return 2 * recall * precision / max(0.001, recall + precision)


def _same_task(a: str, b: str) -> bool:
    if fold(a) == fold(b):
        return True
    wa, wb = _words(a), _words(b)
    return len(wa & wb) / max(1, len(wa | wb)) >= HOST_MIN


def _new_value_cues(text: str) -> tuple[list[str], list[str]]:
    """Numbers and quoted literals that identify which entities a zero-slot task asks about."""
    norm = normalize_number_signs(text.casefold())
    numbers = sorted(re.findall(r"\d+(?:[.,]\d+)?", norm))
    quoted = sorted(m.group(1).strip() for q in "'\"“‘" for m in re.finditer(re.escape(q) + r"([^" + re.escape(q) + r"]+)", text))
    return numbers, quoted


def intent_candidate(task: dict, site: str, shapes: list[dict] | None, *, allow_host: bool = True):
    """(shape entry, params, mode, src_site) or (None, {}, "", "").

    reword: same site — every slot extracted unambiguously from the task and enough shared words to be the
            same question kind. host: another site's indexed task with (nearly) the same text,
            whose stored slot values are all still verbatim in this task.
    """
    scored = []
    for s in shapes or []:
        example = s.get("example_task") or ""
        slots = s.get("slots") or {}
        fixed = s.get("fixed") or {}
        # A shape whose fixed values name other entities cannot answer this new-value task.
        if any(isinstance(v, str) and fold(v) not in fold(task["task"]) for v in fixed.values()):
            continue
        # A zero-slot shape has no parameterization that could retarget it: changed numbers or quoted
        # literals mean this is a new-value task, not a rewording of the example.
        if not slots and _new_value_cues(task["task"]) != _new_value_cues(example):
            continue
        filled = _fill_detail(task["task"], example, slots)
        ex_parts = _example_slot_spans(example, slots)
        if filled is None or ex_parts is None:
            continue
        params, task_spans = filled
        ex, example_spans = ex_parts
        if not same_static_cues(ex, example_spans, task["task"], task_spans):
            continue
        sc = _intent_score(task["task"], example, slots, params)
        scored.append((sc, s, params))
    if scored:
        top = max(sc for sc, _, _ in scored)
        best = [(s, params) for sc, s, params in scored if sc == top]
        if top >= INTENT_MIN:
            if len(best) == 1:
                return best[0][0], best[0][1], "reword", site
            return None, {}, "", ""  # an ambiguous local tie abstains; never fall through to a moved host
    if not allow_host:
        return None, {}, "", ""
    host, state = auth.split(site)
    for row in store.all_indexed():
        row_host, row_state = auth.split(row["site"])
        if row_host.casefold() == host.casefold() or row_state != state:
            continue  # moved-host reuse never crosses login states, and the bare host must really move
        if not _same_task(task["task"], row["task_key"]):
            continue
        sh = store.indexed_task(row["site"], row["task_key"], contract_key=row.get("contract_key", ""),
                                start_url=row.get("start_url_key", ""))
        if not sh or not all(isinstance(v, str) and fold(v) in fold(task["task"]) for v in sh["params"].values()):
            continue
        if not (sh.get("path") and Path(sh["path"]).exists()):
            continue
        old_parts = unique_value_spans(row["task_key"], sh["params"].values())
        new_parts = unique_value_spans(task["task"], sh["params"].values())
        if old_parts is None or new_parts is None:
            continue
        old_task, old_spans = old_parts
        new_task, new_spans = new_parts
        if not same_static_cues(old_task, old_spans, new_task, new_spans):
            continue
        return sh, dict(sh["params"]), "host", row["site"]
    return None, {}, "", ""


def preflight(task: dict, entry: dict, code: str, site: str, mode: str, src_site: str) -> tuple[bool, set, str]:
    """(ok, entry-page skeleton, why). Load the script's entry page — retargeted for a moved host —
    and compare its fingerprint with the one stored at verify time. No stored fingerprint: the
    later checks decide alone (a wrong page still cannot produce a checked answer)."""
    url = first_goto(code) or task.get("start_url") or ""
    if mode == "host":
        url = retarget_url(url, src_site, site)
    try:
        html, _, status = compiled.fetch(url)
    except Exception as e:  # noqa: BLE001
        return False, set(), f"preflight {url}: {type(e).__name__}"
    if not html:
        return False, set(), f"preflight {url}: status {status}"
    sk = skeleton_tokens(html)
    want = entry.get("fingerprint") or []
    if want:
        ov = overlap(sk, want)
        if ov < PREFLIGHT_MIN:
            return False, sk, f"preflight {url}: entry fingerprint {ov:.2f} < {PREFLIGHT_MIN}"
    return True, sk, "ok"


# --- drift sweep (globe) -----------------------------------------------------------------------------------

def sweep(run, check, site: str | None = None) -> dict:
    """Replay every indexed task's saved script with ZERO model calls and report pass / healed /
    broken / drift. run(path, params, site) -> res dict; check(res, entry, site) -> refusal or None
    (callers inject scriptgen.reuse_check — drift must not import scriptgen).
    A run that passes the checks on a moved page kind counts as "drift": it stays a pass and the new
    fingerprint is saved on the shape (the script heals itself for the next sweep)."""
    rows = []
    for row in store.all_indexed():
        if site and row["site"] != site:
            continue
        t0 = time.perf_counter()
        entry = store.indexed_task(row["site"], row["task_key"], contract_key=row.get("contract_key", ""),
                                   start_url=row.get("start_url_key", ""))
        out = {"site": row["site"], "task_key": row["task_key"], "contract_key": row.get("contract_key", ""),
               "status": "broken", "drift": None, "why": "", "s": 0.0}
        if not entry or not Path(entry["path"]).exists():
            out["why"] = "script missing or its map version is stale"
        else:
            try:
                res = run(entry["path"], dict(entry["params"]), row["site"])
                why = check(res, entry, row["site"])
                if why is None:
                    out["status"] = "drift" if res.get("drift") else "pass"
                    if res.get("drift"):  # Fix 1: pass stays a pass, new fingerprint is saved
                        store.update_shape_template(row["site"], entry["key"],
                                                    res["drift"]["template_got"])
                    out["drift"] = res.get("drift")
                else:
                    out["why"] = why
            except Exception as e:  # noqa: BLE001 - one dead script must not stop the sweep
                out["why"] = f"{type(e).__name__}: {e}"
        out["s"] = round(time.perf_counter() - t0, 2)
        rows.append(out)
    counts = {"pass": 0, "drift": 0, "broken": 0}
    for r in rows:
        counts[r["status"]] += 1
    counts["healed"] = counts["drift"]  # each drift-accept saved the new fingerprint: the script healed
    return {"counts": counts, "rows": rows, "total": len(rows)}


# --- step patching -----------------------------------------------------------------------------------------

class PatchError(Exception):
    pass


def _run_fn(code: str):
    try:
        tree = ast.parse(code)
    except SyntaxError as e:
        raise PatchError(f"script does not parse: {e}")
    fn = next((f for f in tree.body if isinstance(f, ast.FunctionDef) and f.name == "run"), None)
    if not fn or not fn.body:
        raise PatchError("no run() body in the script")
    return fn


def _indent(lines: list[str], lineno: int) -> str:
    return lines[lineno - 1][: len(lines[lineno - 1]) - len(lines[lineno - 1].lstrip())]


def numbered_steps(code: str) -> str:
    """The run() body as a numbered step list, for the patch prompt."""
    fn = _run_fn(code)
    lines = code.splitlines()
    out = []
    for i, st in enumerate(fn.body, 1):
        text = " ".join(ln.strip() for ln in lines[st.lineno - 1: st.end_lineno])
        out.append(f"{i}. {text}")
    return "\n".join(out)


def _reindent(new: str, indent: str) -> list[str]:
    src = [ln for ln in new.splitlines()]
    base = min((len(ln) - len(ln.lstrip()) for ln in src if ln.strip()), default=0)
    return [(indent + ln[base:] if ln.strip() else "") for ln in src]


def apply_patch(code: str, edits: list[dict]) -> str:
    """Apply {op, step, code} edits to the run() body. op: replace | insert_before | insert_after |
    prepend | append. Steps are 1-based statement numbers as numbered_steps shows them. The result
    must still parse."""
    if not isinstance(edits, list) or not edits:
        raise PatchError("no edits")
    if len(edits) > MAX_EDITS:
        raise PatchError(f"{len(edits)} edits > {MAX_EDITS}")
    fn = _run_fn(code)
    lines = code.splitlines()
    steps = [(st.lineno - 1, st.end_lineno) for st in fn.body]  # 0-based start, exclusive end
    indent = _indent(lines, fn.body[0].lineno)
    pre: dict[int, list] = {}   # step index -> code blocks to emit before it
    post: dict[int, list] = {}  # step index -> code blocks to emit after it
    repl: dict[int, list] = {}  # step index -> the block that replaces it
    for e in edits:
        if not isinstance(e, dict):
            raise PatchError("edit is not an object")
        op, new = e.get("op"), e.get("code")
        if op not in ("replace", "insert_before", "insert_after", "prepend", "append"):
            raise PatchError(f"unknown op {op!r}")
        if not isinstance(new, str) or not new.strip():
            raise PatchError(f"{op}: empty code")
        step = e.get("step")
        if op in ("replace", "insert_before", "insert_after"):
            if not isinstance(step, int) or isinstance(step, bool) or not 1 <= step <= len(steps):
                raise PatchError(f"{op}: step {step!r} is not in the script")
            i = step - 1
        else:
            i = 0 if op == "prepend" else len(steps) - 1
        newlines = _reindent(new, indent)
        if op == "replace":
            if i in repl:
                raise PatchError(f"two replaces on step {step}")
            repl[i] = newlines
        elif op in ("insert_before", "prepend"):
            pre.setdefault(i, []).append(newlines)
        else:
            post.setdefault(i, []).append(newlines)
    # appended code after a bare `return` would be dead: it goes before the return instead
    if steps and isinstance(fn.body[-1], ast.Return) and (len(steps) - 1) in post:
        pre.setdefault(len(steps) - 1, []).extend(post.pop(len(steps) - 1))
    body: list[str] = []
    for i, (s, e) in enumerate(steps):
        for nl in pre.get(i, []):
            body += nl
        body += repl.get(i) or lines[s:e]
        for nl in post.get(i, []):
            body += nl
    out = "\n".join(lines[: steps[0][0]] + body + lines[steps[-1][1]:])
    try:
        ast.parse(out)
    except SyntaxError as e:
        raise PatchError(f"patched script does not parse: {e}")
    if not any(isinstance(f, ast.FunctionDef) and f.name == "run" for f in ast.parse(out).body):
        raise PatchError("patched script lost run()")
    return out
