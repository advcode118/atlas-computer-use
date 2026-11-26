"""Drift tolerance for saved-script replay: fingerprints, intent lookup, retargeting, patches.

Three mechanisms, all still checked by the same code checks and verifier as every reuse:

* fingerprint: a saved shape records the DOM skeleton of its entry page at verify time
  (shapes.fingerprint_json). Same token rules as digest.js, computed offline over HTML.
* intent lookup: a reworded task (same slot values, other words) or a moved host (same task,
  other site key) finds a saved script with no model call. A cheap preflight — load the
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

PREFLIGHT_MIN = 0.55   # skeleton overlap needed before an intent-matched script may run
INTENT_MIN = 0.35      # fraction of the example task's content words the new task must share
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
    """The same script on a moved host: swap the old host only inside parsed absolute-URL string literals.
    Unrelated text, selectors or comments containing the host are never rewritten."""
    try:
        tree = ast.parse(code)
    except SyntaxError:
        return code
    lines = code.splitlines()
    edits = []
    parents = {child: parent for parent in ast.walk(tree) for child in ast.iter_child_nodes(parent)}
    for n in ast.walk(tree):
        if not (isinstance(n, ast.Constant) and isinstance(n.value, str) and n.lineno == n.end_lineno):
            continue
        if not n.value.startswith(("http://", "https://")):
            continue
        changed = retarget_url(n.value, src_site, new_site)
        if changed == n.value:
            continue
        raw = lines[n.lineno - 1].encode("utf-8")
        start = len(raw[: n.col_offset].decode("utf-8"))
        literal = raw[n.col_offset: n.end_col_offset].decode("utf-8")
        if isinstance(parents.get(n), ast.JoinedStr):
            # Inside an f-string the Constant's source span is the raw string fragment, without the
            # surrounding quote characters. repr() would insert literal quotes into the URL, so rewrite
            # only the host substring in that fragment and leave every {...} expression untouched.
            old_netloc = urlparse(n.value).netloc
            new_netloc = urlparse(changed).netloc
            if not old_netloc or old_netloc not in literal:
                continue
            replacement = literal.replace(old_netloc, new_netloc, 1)
        else:
            replacement = repr(changed)
        edits.append((n.lineno, start, start + len(literal), replacement))
    for line_no, start, end, replacement in sorted(edits, reverse=True):
        i = line_no - 1
        lines[i] = lines[i][:start] + replacement + lines[i][end:]
    return "\n".join(lines) + ("\n" if code.endswith("\n") else "")


# --- intent match (no model call) -------------------------------------------------------------------------

def fold(s) -> str:
    """Same normalisation as the matcher's code checks (scriptgen.fold; kept here to avoid a cycle)."""
    return " ".join(str(s or "").split()).casefold()


_STOP = set("the a an of to and on in what is for page its it from at with which go open find who whom".split())


def _words(text: str, drop: set[str] | None = None) -> set[str]:
    return set(re.findall(r"[a-z0-9]+", text.lower())) - _STOP - (drop or set())


def _slot_words(slots: dict) -> set[str]:
    return {w for v in (slots or {}).values() for w in re.findall(r"[a-z0-9]+", str(v).lower())}


_QUOTED = [re.compile(r"'([^'\"\n]{1,80})'"), re.compile(r"\"([^\"\n]{1,80})\"")]
_CAPPHRASE = re.compile(r"\b[A-Z][\w&'’-]*(?:[ \t]+[A-Z][\w&'’-]*)+\b")
_NUMBER = re.compile(r"\b\d[\d.,:]*\b")


def _candidates(task_text: str) -> list[tuple[int, str]]:
    """Things in the task that could be a slot value: quoted phrases, capitalised names, numbers."""
    out = []
    for rx in _QUOTED:
        out += [(m.start(1), m.group(1)) for m in rx.finditer(task_text)]
    out += [(m.start(), m.group(0)) for m in _CAPPHRASE.finditer(task_text)]
    out += [(m.start(), m.group(0)) for m in _NUMBER.finditer(task_text)]
    return sorted(set(out))


def _anchors(example: str, v: str) -> tuple[str, str]:
    """The words the slot value sits between in the example task ("the book '<v>' cost" -> book/cost)."""
    m = re.search(r"\s+".join(map(re.escape, str(v).split())), example, re.I)
    if not m:
        return "", ""
    left = [re.sub(r"^\W+|\W+$", "", w) for w in example[: m.start()].split()]
    left = [w for w in left if w]
    right = [re.sub(r"^\W+|\W+$", "", w) for w in example[m.end():].split()]
    right = [w for w in right if w]
    return (left[-1].casefold() if left else "", right[0].casefold() if right else "")


def _fill(task_text: str, example: str, slots: dict) -> dict | None:
    """Every slot's value as the task asks it. The example's own value verbatim is one candidate; the
    candidate in the same POSITION as the slot in the example wins — so "What does 'A' cost, now that
    'B' sold out?" fills the slot with A, not the verbatim-but-passing B."""
    cands = _candidates(task_text)
    params = {}
    for k, v in (slots or {}).items():
        left, right = _anchors(example or "", v)
        pat = r"\s+".join(map(re.escape, str(v).split()))
        mt = re.search(pat, task_text, re.I)
        best = (1 if mt else 0, mt.start() if mt else -1, mt.group(0) if mt else None)  # verbatim candidate
        for pos, txt in cands:
            sc = 0
            near_l = [re.sub(r"^\W+|\W+$", "", w).casefold() for w in task_text[:pos].split()[-4:]]
            near_r = [re.sub(r"^\W+|\W+$", "", w).casefold() for w in task_text[pos + len(txt):].split()[:4]]
            if left and left in near_l:
                sc += 1
            if right and right in near_r:
                sc += 1
            if fold(txt) == fold(v):
                sc += 1
            if sc > best[0]:
                best = (sc, pos, txt)
        if best[0] < 1:
            return None
        params[k] = best[2]
    return params


def _intent_score(task_text: str, example_task: str, slots: dict) -> float:
    """Content-word overlap between the new task and the shape's example, slot values excluded."""
    drop = _slot_words(slots)
    tw, base = _words(task_text, drop), _words(example_task, drop)
    return len(tw & base) / max(1, len(base))


def _same_task(a: str, b: str) -> bool:
    if fold(a) == fold(b):
        return True
    wa, wb = _words(a), _words(b)
    return len(wa & wb) / max(1, len(wa | wb)) >= HOST_MIN


def intent_candidate(task: dict, site: str, shapes: list[dict] | None):
    """(shape entry, params, mode, src_site) or (None, {}, "", "").

    reword: same site — all slot values verbatim in the task and enough shared words to be the
            same question kind. host: another site's indexed task with (nearly) the same text,
            whose stored slot values are all still verbatim in this task.
    """
    best = (0.0, None, {})
    for s in shapes or []:
        params = _fill(task["task"], s.get("example_task") or "", s.get("slots") or {})
        if params is None:
            continue
        sc = _intent_score(task["task"], s.get("example_task") or "", s.get("slots") or {})
        if sc > best[0]:
            best = (sc, s, params)
    if best[1] is not None and best[0] >= INTENT_MIN:
        return best[1], best[2], "reword", site
    if auth.SEP in site:
        # A signed-in state may never borrow a script across a host/login boundary.
        return None, {}, "", ""
    for row in store.all_indexed():
        if row["site"] == site or auth.SEP in row["site"] or not _same_task(task["task"], row["task_key"]):
            continue
        if not all(isinstance(v, str) and fold(v) in fold(task["task"]) for v in row["params"].values()):
            continue
        sh = next((s for s in store.shapes_for(row["site"]) if s["key"] == row["shape_key"]), None)
        if sh and sh.get("path") and Path(sh["path"]).exists():
            return sh, dict(row["params"]), "host", row["site"]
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
    if status != 200 or not html:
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
        entry = store.indexed_task(row["site"], row["task_key"])
        out = {"site": row["site"], "task_key": row["task_key"], "status": "broken", "drift": None,
               "why": "", "s": 0.0}
        if not entry or not Path(entry["path"]).exists():
            out["why"] = "script missing or its map version is stale"
        else:
            try:
                res = run(entry["path"], dict(entry["params"]), row["site"])
                why = check(res, entry, row["site"])
                if why is None:
                    out["status"] = "drift" if res.get("drift") else "pass"
                    if res.get("drift") and res["drift"].get("template_got"):
                        # Fix 1: pass stays a pass, but a None classification never erases the stored constraint.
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
