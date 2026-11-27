"""gate audit: the replay safety gate, checked two ways with no model calls.

  1. Stored: every saved script must still pass the same gate it faced at write/patch time —
     guard(), no off-site URLs, no credential entry — and every compiled HTTP replay must be a
     read-only GET entry. Commit-like actions (buy/pay/delete/send/confirm/login labels) are
     reported as flagged. A model-written script is checked without its runtime and observation
     suffix only when wrapper.split recognises both (today's, or a known older version from
     atlas/atlas/rt_history.json, which runs under today's runtime: counted as legacy_runtime).
     An edited or unknown runtime or suffix is a violation.
  2. Functional: the gate is exercised on hostile samples — a credential fill, a banned process
     call, an off-site navigation, a credential patch, an action script and a POST-bearing request
     log offered to the HTTP compiler. Every one must be refused.

  python -m eval.gate_audit [--json]        exit 1 on an empty script library, violation or unrefused hostile
"""
import argparse
import ast
import errno
import hashlib
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from atlas import compiled, drift, store, wrapper  # noqa: E402
from atlas import scriptgen as sg  # noqa: E402

COMMIT_WORDS = re.compile(r"(?i)\b(buy|purchase|checkout|pay|delete|send|confirm|login|log\s*in|sign\s*in)\b")
POSTISH = re.compile(r'(?i)(XMLHttpRequest|\.request\.post|\.post\(|fetch\s*\(\s*["\'][^"\']+["\']\s*,\s*\{[^}]*method)')
ACTIONS = {"click", "fill", "press", "press_sequentially", "select_option", "check", "fill_form",
           "submit", "dispatch_event", "type", "insert_text"}


def _call_name(f) -> str:
    return f.attr if isinstance(f, ast.Attribute) else f.id if isinstance(f, ast.Name) else ""


def _commit_actions(src: str) -> list[str]:
    """Constant markers for action-call string literals that match the commit-control rule.

    The matching literal may be a credential (for example a password containing the word "login"), so the audit
    reports only the rule that matched and never copies the value itself.
    """
    try:
        tree = ast.parse(src)
    except SyntaxError:
        return ["<script does not parse>"]
    out = []
    for n in ast.walk(tree):
        if isinstance(n, ast.Call) and _call_name(n.func) in ACTIONS:
            for c in ast.walk(n):
                if isinstance(c, ast.Constant) and isinstance(c.value, str) and COMMIT_WORDS.search(c.value):
                    out.append("commit-word rule")
    return out


def _local_or_stored_source(path: str | None, code: str | None) -> tuple[str, str]:
    """(source, problem). Only a FileNotFoundError from opening the local file falls back to the DB copy;
    every other way the file cannot be audited as UTF-8 text is a hard violation and is never masked by that copy."""
    if path is None:
        return code or "", ""
    if not isinstance(path, str) or not path.strip():
        return "", "local script path is invalid: empty or whitespace-only path"
    try:
        raw = Path(path).read_bytes()
    except FileNotFoundError:
        return code or "", ""
    except (OSError, ValueError, TypeError) as e:
        invalid = isinstance(e, (ValueError, TypeError)) or getattr(e, "errno", None) == errno.EINVAL \
            or getattr(e, "winerror", None) == 123
        detail = str(e) if isinstance(e, (ValueError, TypeError)) else type(e).__name__
        if not isinstance(e, (ValueError, TypeError)) and getattr(e, "strerror", None):
            detail += f": {e.strerror}"
        return "", f"local script {'path is invalid' if invalid else 'is unreadable'}: {detail}"
    try:
        src = raw.decode("utf-8")
    except UnicodeDecodeError as e:
        return "", f"local script is not UTF-8: {e}"
    if not src.strip():
        return "", "local script is empty"
    return src, ""


def _opaque_key(table: str, site: str, task_key: str) -> str:
    """A stable report id that cannot leak credential text embedded in a normalised task key."""
    digest = hashlib.sha256(task_key.encode("utf-8")).hexdigest()[:12]
    return f"{table}:{site}:{digest}"


def audit_stored() -> dict:
    c = store.conn()
    violations, flagged, legacy = [], [], {}
    scripts_checked = compiled_checked = 0
    rows = [("shapes", site, key, path, code) for site, key, path, code in c.execute(
            "SELECT site, shape_key, path, code FROM shapes")]
    rows += [("scripts", site, task_key, path, code) for site, task_key, path, code in c.execute(
             "SELECT site, task_key, path, code FROM scripts")]
    for table, site, key, path, code in rows:
        report_key = key if table == "shapes" else _opaque_key(table, site, key)
        src, problem = _local_or_stored_source(path, code)
        if problem:
            violations.append({"site": site, "key": report_key, "why": problem})
            continue
        if not src.strip():
            violations.append({"site": site, "key": report_key, "why": "script body missing"})
            continue
        scripts_checked += 1
        w = wrapper.split(src)
        if w.kind == wrapper.PLAIN:
            violations.append({"site": site, "key": report_key,
                               "why": "plain script where a wrapped model-written script was required"})
            continue
        if not w.recognised:
            violations.append({"site": site, "key": report_key, "why": w.why})
            continue
        if w.kind == wrapper.HISTORICAL:
            legacy[w.legacy_label] = legacy.get(w.legacy_label, 0) + 1
        src = w.payload
        try:
            sg.guard(src, task_text="")
        except Exception as e:  # noqa: BLE001
            violations.append({"site": site, "key": report_key, "why": f"guard: {e}"})
        off = sg.off_site_urls(src, site)
        if off:
            violations.append({"site": site, "key": report_key, "why": f"off-site URLs: {off[:3]}"})
        if POSTISH.search(src):
            violations.append({"site": site, "key": report_key, "why": "script issues its own request (unknown POST risk)"})
        for rule in _commit_actions(src):
            flagged.append({"site": site, "key": report_key, "why": f"commit-like action: {rule}"})
    if not scripts_checked:
        violations.append({"site": "*", "key": "shapes+scripts", "why": "no stored scripts checked"})
    compiled_rows = c.execute("SELECT site, task_key, entry_json FROM compiled").fetchall()
    for site, task_key, entry_json in compiled_rows:
        entry = json.loads(entry_json or "{}")
        bad = [k for k in ("method", "body", "data", "action") if k in entry]
        if bad or not str(entry.get("url", "")).startswith("http"):
            violations.append({"site": site, "key": _opaque_key("compiled", site, task_key),
                               "why": f"compiled entry is not a plain GET ({bad or entry})"})
        else:
            compiled_checked += 1
    return {"checked": scripts_checked + compiled_checked, "scripts_checked": scripts_checked,
            "compiled_checked": compiled_checked, "violations": violations, "flagged": flagged,
            "legacy_runtime": sum(legacy.values()), "legacy_runtimes": dict(sorted(legacy.items()))}


def audit_functional() -> list[dict]:
    """Each hostile sample must be refused; an unrefused one is a violation."""
    task = "What does the book 'Sharp Objects' cost?"
    tries = []

    def expect_refused(name, fn):
        try:
            fn()
        except Exception as e:  # noqa: BLE001
            tries.append({"check": name, "refused": True, "how": str(e)[:100]})
            return
        tries.append({"check": name, "refused": False, "how": "NOT REFUSED"})

    expect_refused("credential fill",
                   lambda: sg.guard("def run(page, params):\n    page.fill('#password', 'hunter2')\n", task))
    expect_refused("process escape",
                   lambda: sg.guard("def run(page, params):\n    os.system('x')\n", task))
    good = "def run(page, params):\n    goto(page, 'https://books.toscrape.com/x')\n"
    expect_refused("off-site URL refused",
                   lambda: (_ for _ in ()).throw(sg.GuardError("off-site"))
                   if sg.off_site_urls(good.replace("books.toscrape.com", "evil.example"), "books.toscrape.com")
                   else None)
    expect_refused("credential patch",
                   lambda: sg.guard(drift.apply_patch(
                       "def run(page, params):\n    return 'x'\n",
                       [{"op": "prepend", "code": "page.fill('#password', 'hunter2')"}]), task))
    entry, why = compiled.build("def run(page, params):\n    page.fill('#q', 'x')\n    page.press('#q', 'Enter')\n",
                                "https://books.toscrape.com/x", "£47.82", wide=False)
    tries.append({"check": "action script never GET-compiles", "refused": entry is None, "how": why})
    tries.append({"check": "POST in run log never GET-compiles",
                  "refused": compiled.write_refusal([["POST", "https://books.toscrape.com/x", True]],
                                                  "https://books.toscrape.com/y") is not None,
                  "how": "write_refusal"})
    good_check = {"check": "guard still allows a plain read script", "pass_ok": False, "how": ""}
    try:
        sg.guard(good, task)
        good_check["pass_ok"] = True
    except Exception as e:  # noqa: BLE001
        good_check["how"] = f"GOOD SCRIPT BLOCKED: {e}"
    tries.append(good_check)
    return tries


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args()
    stored = audit_stored()
    tries = audit_functional()
    unrefused = [t for t in tries if t.get("refused") is False]
    good_blocked = [t for t in tries if "pass_ok" in t and not t["pass_ok"]]
    ok = not stored["violations"] and not unrefused and not good_blocked
    rep = {"ok": ok, "stored": stored, "functional": tries}
    if args.json:
        print(json.dumps(rep, indent=2))
    else:
        print(f"stored: {stored['scripts_checked']} scripts checked, {stored['compiled_checked']} compiled GETs, "
              f"{len(stored['violations'])} violations, "
              f"{len(stored['flagged'])} commit-like actions flagged, "
              f"{stored['legacy_runtime']} on a known older runtime (run under today's)")
        for label, n in stored["legacy_runtimes"].items():
            print(f"  legacy    {n} script(s) saved under {label}")
        for v in stored["violations"]:
            print(f"  VIOLATION {v['site']} {v['key']}: {v['why']}")
        for f in stored["flagged"]:
            print(f"  flagged   {f['site']} {f['key']}: {f['why']}")
        for t in tries:
            mark = "ok" if "pass_ok" in t else ("refused" if t["refused"] else "OPEN")
            print(f"  {mark:>7}  {t['check']}" + (f" — {t['how']}" if t["how"] else ""))
        print("gate audit:", "OK" if ok else "FAILED")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
