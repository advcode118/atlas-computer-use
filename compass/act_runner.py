"""Run a browser action task: saved route first (no model), then the model from wherever the page is, then Browser Use.

See ``compass.actions`` for what a step is and how it is checked.
"""
from __future__ import annotations

import json
import os
import re
import time
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable

from atlas.compass.pageweb import NeedsApproval, PageError, Web, squash
from compass.actions import (
    NO_TARGET,
    drop_text,
    Tab,
    acting_params,
    value_in,
    Trace,
    _low,
    _path_key,
    _shown,
    challenge_on,
    fill_in,
    is_external,
    make_answer_spec,
    observed_change,
    read_answer,
    render_observation,
    route_skill,
    run_step,
    same_step,
    site_of,
    spans_for,
    template_regex,
    templatize,
)
from compass.browser_use import FallbackOutcome, run_browser_use_sync
from compass.spend import BudgetExceeded
from compass.store import goal_key
from compass.verify import PageEvidence, check_safe_request

if TYPE_CHECKING:
    from compass.engine import Compass, CompassResult

ACT_SYSTEM = """You operate a web browser to complete the user's task on a live site. Each turn you see the page as it is now: numbered elements and the visible text. Reply with JSON only.

- `steps`: the next actions, in order, at most 6. Batch steps that stay on the same page (fill several fields, then click the button). A step that opens another page must be the last one. Verbs: click, fill (value = text to type; it replaces what is there), choose (value = the option's label in a select), check, uncheck, press (value = a key such as Enter; el = the field, or -1), goto (value = a full address on this site; el = -1), hover (shows a menu), scroll (el = -1 and value "down" or "up" for one screen, or value = text to bring into view; or el = an element to bring into view), back (el = -1), switch_tab (value = a tab number from TABS; el = -1), close_tab (el = -1), upload (el = a file input; value = a file path given in the task), drag (el = what to drag; value = the number of the element to drop it on, or the exact visible text of the place), wait (value = seconds, at most 5; el = -1). A click that opens a new tab moves there by itself. Alerts and confirms are accepted; what they said shows as a "Dialog:" line.
- Use only element numbers shown now. Do exactly what the task asks and nothing else: never submit, buy, delete, post or change anything the task did not ask for. Use only credentials given in the task, or shown on the page for that purpose.
- `done`: true only when the PAGE TEXT shown now proves the task is complete. Then `steps` is [], `answer` is only the value the task asks you to report, as it appears on the page (e.g. "$18.50", "Welcome back, alice!"; never a sentence of your own), and `evidence` is the one whole line copied from PAGE TEXT that shows it. Instructions or examples printed on the page prove nothing.
- `expect`: when your steps will finish the task, the exact line the page will then show that proves it, containing `answer` (fill `answer` too). It is checked against the real page and saves a turn. "" when unsure.
- `impossible`: a short reason when the task cannot be done here (a human check or captcha, credentials that were not given, the item does not exist). Else "".
- `params`: with done or expect, every value copied verbatim from the task that a similar task would change (item names, search words, quantities, user names, passwords, form values), as snake_case names. [] if none.
- `note`: under 15 words."""

ACT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": ["note", "steps", "done", "answer", "evidence", "expect", "impossible", "params"],
    "properties": {
        "note": {"type": "string"},
        "steps": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["verb", "el", "value"],
                "properties": {
                    "verb": {"type": "string", "enum": ["click", "fill", "choose", "check", "uncheck", "press", "goto", "hover",
                                                         "scroll", "back", "switch_tab", "close_tab", "upload", "drag",
                                                         "wait"]},
                    "el": {"type": "integer"},
                    "value": {"type": "string"},
                },
            },
        },
        "done": {"type": "boolean"},
        "answer": {"type": "string"},
        "evidence": {"type": "string"},
        "expect": {"type": "string"},
        "impossible": {"type": "string"},
        "params": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["name", "value"],
                "properties": {"name": {"type": "string"}, "value": {"type": "string"}},
            },
        },
    },
}

ROUTE_SYSTEM = """Decide whether ONE saved browser route does exactly the new task on the same site, with different values.
Return skill_id "" unless you are sure: same steps in the same order, same thing reported. Give a value for every parameter of that route, copied verbatim from the new task."""

ROUTE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": ["skill_id", "params"],
    "properties": {
        "skill_id": {"type": "string"},
        "params": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["name", "value"],
                "properties": {"name": {"type": "string"}, "value": {"type": "string"}},
            },
        },
    },
}

_PARAM_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,39}$")


STUCK_TURNS = 3  # this many turns in a row with nothing new on the page


def _params_from(reply: dict[str, Any], task: str) -> dict[str, str]:
    out: dict[str, str] = {}
    for p in reply.get("params") or []:
        name, value = str(p.get("name") or ""), str(p.get("value") or "")
        if _PARAM_NAME.match(name) and value and value in task and name not in out:
            out[name] = value
    return out


def _marks_for(lines: list[str], params: dict[str, str], secrets_: set[str]) -> list[str]:
    """Lines a step made appear (or go), as the check will look for them: with the task's values as gaps (the
    results for another search), and also as they were seen, since a step may show the values whatever the task
    (a menu that lists every product). Either counts on a replay. A line holding a password is kept only with gaps."""
    out: list[str] = []
    for x in lines:
        t = templatize(x, params)
        out.append(t)
        if t != x and not any(v and v in x for v in secrets_):
            out.append(x)
    return list(dict.fromkeys(out))


def _param_for(value: str, params: dict[str, str], *, password: bool, used: set[str]) -> str | None:
    """Which parameter a typed value is. Two can share a value (user name "user", password "user"): a password box
    takes the one named like a password, other boxes the others, and one not used yet before one that was."""
    names = [n for n, v in params.items() if v == value]
    if len(names) < 2:
        return names[0] if names else None
    def rank(n: str) -> tuple:
        pw = bool(re.search(r"pass|pwd|secret", n, re.I))
        return (pw != password, n in used)
    return sorted(names, key=rank)[0]


def _describe(step: dict) -> str:
    t = step.get("target") or {}
    what = f'{t.get("role", "")} "{t.get("name", "")}"' if t else ""
    t2 = step.get("target2") or {}
    if t2:
        what += f' onto {t2.get("role", "")} "{t2.get("name", "")}"'
    v = step.get("value")
    if (t.get("type") == "password") and v:
        v = "(secret)"
    return " ".join(x for x in (step.get("verb", ""), what, f"= {json.dumps(v)}" if v else "") if x)


class ActionRunner:
    def __init__(self, engine: "Compass", *, effort: str = "low", max_turns: int = 12, trace_dir: str | os.PathLike | None = None):
        self.eng = engine
        self._task = ""
        self.effort = effort
        self.max_turns = max_turns
        env_dir = os.environ.get("COMPASS_TRACE_DIR", "")
        self.trace_dir = Path(trace_dir) if trace_dir else (Path(env_dir) if env_dir else None)

    # ---- entry ------------------------------------------------------------------------------------------------------

    def run(self, task: str, start_url: str, *, commit_approved: bool, fallback: bool, learn: bool, max_time_s: float,
            fallback_runner: Callable[..., FallbackOutcome] | None) -> "CompassResult":
        from compass.engine import CompassResult, _ensure_warmed, _Meter

        _ensure_warmed()
        started = time.monotonic()
        deadline = started + max_time_s
        meter = _Meter()
        task = squash(task)
        url = (start_url or "").strip()
        if not url:
            found = re.findall(r"https?://[^\s\"'<>`]+", task)
            url = found[0].rstrip(".,)") if found else ""
        site = site_of(url)
        notes: dict[str, Any] = {"model": self.eng.model, "kind": "action"}

        def result(status: str, source: str, *, answer: Any = None, reason: str = "", trace: Trace | None = None,
                   evidence: list | None = None, reused: bool = False, learned: bool = False, skill_id: str | None = None):
            if trace is not None:
                notes["trace"] = trace.to_dict()
                self._save_trace(notes["trace"])
            res = CompassResult(status=status, answer=answer, source=source, reused=reused, learned=learned, skill_id=skill_id,
                                reason=reason or None, evidence=evidence or [], elapsed_s=time.monotonic() - started,
                                model_calls=meter.calls, usd=meter.usd, metadata=notes)
            self.eng._record(site, res)
            return res

        if not url:
            return result("error", "unsure", reason="an action task needs a start address")
        blocked = check_safe_request(task, url, commit_approved=commit_approved)
        if blocked:
            return result("approval_required", "approval_required", reason=blocked)

        key = goal_key(task, url, commit_approved)
        web = Web(task + " " + url, commit_approved=commit_approved, deadline=deadline, fresh=True)
        tab: Tab | None = None
        try:
            # 1. a saved route: exact repeat, same-shaped task, or the router's pick
            skill, values, how = self._find_route(task, url, site, key, meter, deadline, notes)
            if skill is not None:
                trace = Trace(mode="replay", task_hash=key[:12], site=site, start_url=url, planned_steps=len(skill["steps"]))
                notes["route"] = how
                alts = [s for s in self.eng.store.action_skills_for_site(site) if s["skill_id"] != skill["skill_id"]
                        and s["summary"] == skill["summary"]]
                tab, ok, why, answer, line, skill = self._replay(web, skill, values, trace, alts,
                                                                 by_position=how in ("exact", "template"))
                if ok:
                    self.eng.store.mark_action_skill(skill["skill_id"], True)
                    if how != "exact" and learn:
                        spans = spans_for(task, values)
                        if spans is not None:
                            self.eng.store.save_action_pointer(key, skill["skill_id"], spans)
                    trace.outcome = "done"
                    ev = [PageEvidence(url=self._url(tab), title="", status=200, opened_with="replay", snippet=line[:240],
                                       captured_at=time.time())]
                    return result("verified", f"action_{how}_replay", answer=answer, trace=trace, evidence=ev, reused=True,
                                  skill_id=skill["skill_id"])
                self.eng.store.mark_action_skill(skill["skill_id"], False)
                notes["replay_failed"] = {"at": trace.failed_at, "why": why}
                if why == "approval":
                    return result("approval_required", "approval_required", reason="APPROVAL_REQUIRED: a saved step sends data",
                                  trace=trace)
                # 2a. repair: the model carries on from the page as it is now
                if tab is not None:
                    prefix = [dict(skill["steps"][i]) for i in range(trace.failed_at or 0)]
                    if why == "no_change" and trace.failed_at is not None:
                        # that step was done; it just led somewhere else. Keep it, with what it led to.
                        acted = dict(skill["steps"][trace.failed_at])
                        acted["_after_raw"] = trace.steps[-1].get("observed_after") or {}
                        prefix.append(acted)
                    trace.mode = "repair"
                    out = self._cold(tab, task, url, trace, meter, deadline, prefix=prefix, values=values,
                                     hint=self._repair_hint(skill, trace, why))
                    if out["ok"]:
                        # the page changed under the route: replace it. The route worked but led elsewhere (a wrong
                        # password, an empty result): that is another branch, kept beside the first.
                        branch = why in ("no_change", "answer_missing")
                        learned = learn and self._learn(task, url, site, key, out, base_values=values,
                                                        replaces="" if branch else skill["skill_id"])
                        trace.outcome = "done"
                        return result("verified", "action_repair", answer=out["answer"], trace=trace,
                                      evidence=self._ev(out), reused=True, learned=learned, skill_id=skill["skill_id"])
                    return self._after_failure(out, trace, tab, task, url, fallback, fallback_runner, meter, deadline,
                                               notes, result, learn)

            # 2. first visit
            trace = Trace(mode="cold", task_hash=key[:12], site=site, start_url=url)
            try:
                tab = Tab(web, url)
            except Exception as exc:  # noqa: BLE001
                trace.failure, trace.outcome = ("external" if is_external(exc) else "open_failed"), "failed"
                notes["open_error"] = str(exc)[:300]
                return self._fallback_or_fail(task, url, trace, fallback, fallback_runner, meter, deadline, notes, result,
                                              reason=f"could not open the start page: {str(exc)[:200]}")
            out = self._cold(tab, task, url, trace, meter, deadline)
            if out["ok"]:
                learned = learn and self._learn(task, url, site, key, out)
                trace.outcome = "done"
                return result("verified", "action_cold", answer=out["answer"], trace=trace, evidence=self._ev(out),
                              learned=learned)
            return self._after_failure(out, trace, tab, task, url, fallback, fallback_runner, meter, deadline, notes,
                                       result, learn)
        except BudgetExceeded as exc:
            return result("error", "unsure", reason=f"budget: {exc}")
        finally:
            if tab is not None:
                tab.close()
            try:
                web.close()
            except Exception:  # noqa: BLE001
                pass

    # ---- finding and replaying a saved route --------------------------------------------------------------------------

    def _find_route(self, task: str, url: str, site: str, key: str, meter, deadline: float, notes: dict, *,
                    allow_model: bool = True):
        store = self.eng.store
        ptr = store.load_action_pointer(key)
        if ptr:
            skill = store.load_action_skill(ptr["skill_id"])
            if skill:
                values = {n: task[a:b] for n, (a, b) in (ptr.get("spans") or {}).items()}
                if set(values) >= set(skill.get("params") or []):
                    return skill, values, "exact"
        # a route can take other values only if every value steers a step; else it is good for its own task alone
        skills = [s for s in store.action_skills_for_site(site) if s.get("steps")
                  and set(s.get("params") or []) <= acting_params(s)]
        if not skills:
            return None, {}, ""
        low_task = _low(task)
        aligned = len(low_task) == len(task)
        for s in skills:
            rx = template_regex(s["summary"])
            m = rx.match(low_task) if rx else None
            if m and set(s.get("params") or []) <= set(rx.groupindex):
                # take each value with the task's own capitalisation
                values = {}
                for name in s.get("params") or []:
                    a, b = m.span(name)
                    values[name] = (task[a:b] if aligned and 0 <= a < b else m.group(name)).strip()
                if not all(values.values()):
                    continue
                if self._start_ok(s, url, values):
                    return s, values, "template"
        if not allow_model:  # an MCP client maps a reworded task itself (act_start with a skill_id)
            return None, {}, ""
        # one small model call to map a reworded task onto a saved route
        listing = [{"skill_id": s["skill_id"], "task": s["summary"], "params": s.get("params") or [],
                    "steps": [_describe(x) for x in s["steps"]][:14]} for s in skills[:8]]
        try:
            reply = self.eng._call_llm(meter, system=ROUTE_SYSTEM, max_out=600, effort="low", tag="act_route",
                                       deadline=deadline, json_schema=ROUTE_SCHEMA, schema_name="route",
                                       messages=[{"role": "user", "content": json.dumps({"new_task": task, "start_url": url,
                                                                                          "routes": listing})}])
        except (TimeoutError, BudgetExceeded):
            raise
        except Exception as exc:  # noqa: BLE001
            notes["route_error"] = str(exc)[:200]
            return None, {}, ""
        data = reply.get("json") or {}
        pick = next((s for s in skills if s["skill_id"] == data.get("skill_id")), None)
        if pick is None:
            return None, {}, ""
        values = {}
        for p in data.get("params") or []:
            n, v = str(p.get("name") or ""), str(p.get("value") or "")
            if n in (pick.get("params") or []) and v and v in task:
                values[n] = v
        if set(values) != set(pick.get("params") or []) or not self._start_ok(pick, url, values):
            notes["route_reject"] = "values not all copied from the task"
            return None, {}, ""
        return pick, values, "routed"

    @staticmethod
    def _start_ok(skill: dict, url: str, values: dict) -> bool:
        return _low(_path_key(fill_in(skill.get("start_url") or "", values))) == _low(_path_key(url)) and \
            site_of(fill_in(skill.get("start_url") or "", values)) == site_of(url)

    def _replay(self, web: Web, skill: dict, values: dict, trace: Trace, alts: list[dict] | None = None,
                by_position: bool = False):
        alts = list(alts or [])
        try:
            tab = Tab(web, fill_in(skill["start_url"], values))
        except Exception as exc:  # noqa: BLE001
            trace.failed_at, trace.failure = 0, "external" if is_external(exc) else "open_failed"
            return None, False, trace.failure, None, "", skill
        i = 0
        follow = False  # once a link chosen by a task value was followed, ids in addresses follow that value
        while i < len(skill["steps"]):
            step = skill["steps"][i]
            # other saved routes that did exactly this so far and this step too, but saw something else come of it
            twins = [a for a in alts if len(a["steps"]) > i and all(same_step(x, y) for x, y in zip(a["steps"][: i + 1], skill["steps"][: i + 1]))]
            t0 = time.monotonic()
            try:
                ok, why, info = run_step(tab, step, values, check=True, branches=[a["steps"][i] for a in twins],
                                         ids_follow=follow)
            except NeedsApproval as exc:
                ok, why, info = False, "approval", {"error": str(exc)[:200]}
            except Exception as exc:  # noqa: BLE001
                ok, why, info = False, "external" if is_external(exc) else "step_error", {"error": str(exc)[:200]}
            if (step.get("target") or {}).get("type") == "password":
                trace.hide.extend(str(values[n]) for n in re.findall(r"\{(\w+)\}", str(step.get("value") or "")) if n in values)
            trace.add(verb=step["verb"], target=step.get("target"), value=fill_in(step.get("value"), values) if not
                      (step.get("target") or {}).get("type") == "password" else "(secret)", ok=ok, check=why or "passed",
                      ms=round((time.monotonic() - t0) * 1000), url=self._url(tab), **info)
            if not ok:
                trace.failed_at, trace.failure = i, why
                trace.sent = list(tab.sent)
                return tab, False, why, None, "", skill
            follow = follow or "{" in str((step.get("target") or {}).get("name") or "")
            if info.get("branch") is not None:
                skill = twins[info["branch"]]  # carry on along the branch the page took
                trace.steps[-1]["branch"] = skill["skill_id"]
                trace.planned_steps = len(skill["steps"])
            i += 1
        url, text = tab.state()
        trace.sent = list(tab.sent)
        for cand in [skill] + [a for a in alts if len(a["steps"]) == len(skill["steps"])
                               and all(same_step(x, y) for x, y in zip(a["steps"], skill["steps"]))]:
            answer, line = read_answer(cand.get("answer") or {}, text, values, start_text=tab.start_text)
            if answer is not None:
                return tab, True, "", answer, line, cand
        # The same element, read again (the second book of another category). Only when the task was matched word
        # for word, so the position it asks for is the one saved; never after a model mapped a reworded task.
        spec = skill.get("answer") or {}
        if by_position and spec.get("el"):
            value = tab.read_el(spec["el"])
            old = {_low(x) for x in tab.start_text.split("\n")} if spec.get("fresh") else set()
            if value and _low(value) not in old:
                trace.steps.append({"i": len(trace.steps), "verb": "read", "check": "passed", "ok": True, "how": "position"})
                return tab, True, "", value, value, skill
        trace.failed_at, trace.failure = len(skill["steps"]), "answer_missing"
        return tab, False, "answer_missing", None, "", skill

    @staticmethod
    def _repair_hint(skill: dict, trace: Trace, why: str) -> str:
        done = [s for s in trace.steps if s.get("ok")]
        lines = [f"A saved route for a task like this already did {len(done)} step(s) on this page:"]
        lines += [f"  {i + 1}. {_describe(s)}" for i, s in enumerate(done[-8:])]
        if trace.failed_at is not None and trace.failed_at < len(skill["steps"]):
            lines.append(f"Its next step ({_describe(skill['steps'][trace.failed_at])}) failed its check: {why}.")
        else:
            lines.append("All its steps passed, but the result it expected is not on the page.")
        lines.append("Do not repeat what is already done. Carry on from the page as it is now.")
        return "\n".join(lines)

    # ---- the model at the wheel -----------------------------------------------------------------------------------------

    def _cold(self, tab: Tab, task: str, url: str, trace: Trace, meter, deadline: float, *, prefix: list[dict] | None = None,
              values: dict | None = None, hint: str = "") -> dict[str, Any]:
        self._task = task
        recorded: list[dict] = []
        history: list[str] = []
        feedback = ""
        seen: set[int] = set()  # what the page has shown so far in this run
        idle = 0  # turns in a row that showed nothing new and entered nothing
        before = 0  # steps recorded before the last turn
        for turn in range(self.max_turns):
            if deadline - time.monotonic() < 8:
                trace.failure = "timeout"
                break
            try:
                obs = tab.observe()
            except Exception as exc:  # noqa: BLE001
                trace.failure = "external" if is_external(exc) else "observe_error"
                break
            if challenge_on(obs.get("text") or "") and len(obs.get("els") or []) < 25:
                trace.failure = "external"
                trace.outcome = "human_check"
                return {"ok": False, "why": "the site shows a human check"}
            look = hash((obs.get("url"), obs.get("text")))
            entered = any(r["verb"] in ("fill", "choose", "check", "uncheck", "upload") for r in recorded[before:])
            idle = 0 if entered or look not in seen else idle + 1
            seen.add(look)
            before = len(recorded)
            if idle >= STUCK_TURNS:  # it cannot find the way: hand over now, not after every turn is used up
                trace.failure = "stuck"
                break
            msg = [f"TASK: {task}", f"START: {url}"]
            if hint:
                msg.append(hint)
            if history:
                msg.append("DONE SO FAR:\n" + "\n".join(history[-12:]))
            if feedback:
                msg.append(feedback)
                feedback = ""
            msg.append(render_observation(obs))
            t0 = time.monotonic()
            try:
                reply = self.eng._call_llm(meter, system=ACT_SYSTEM, messages=[{"role": "user", "content": "\n\n".join(msg)}],
                                           max_out=2500, effort=self.effort, tag="act", deadline=deadline,
                                           json_schema=ACT_SCHEMA, schema_name="act")
            except BudgetExceeded:
                raise
            except Exception as exc:  # noqa: BLE001
                trace.failure = "timeout" if isinstance(exc, TimeoutError) else "model_error"
                trace.turns.append({"turn": turn, "error": str(exc)[:200]})
                break
            data = reply.get("json") or {}
            trace.turns.append({"turn": turn, "s": round(time.monotonic() - t0, 2), "note": str(data.get("note", ""))[:120],
                                "steps": len(data.get("steps") or []), "done": bool(data.get("done")),
                                "impossible": str(data.get("impossible") or "")[:160]})
            if data.get("impossible"):
                trace.failure, trace.outcome = "gave_up", "impossible"
                return {"ok": False, "why": f"impossible: {data['impossible']}"[:300]}
            if data.get("done") and not data.get("steps"):
                ok, why = self._proven(tab, data)
                if ok:
                    return self._finish(tab, task, data, recorded, prefix, values)
                feedback = f"NOT DONE YET: {why}. Look at PAGE TEXT again; only claim done with a line copied from it."
                continue
            batch_ok, stop = self._run_batch(tab, obs, data.get("steps") or [], trace, recorded, history)
            if stop:
                return stop
            if data.get("expect") and batch_ok:
                ok, why = self._proven(tab, {"evidence": data["expect"], "answer": data.get("answer", ""),
                                             "params": data.get("params") or []})
                if ok:
                    return self._finish(tab, task, {**data, "evidence": data["expect"]}, recorded, prefix, values)
        else:
            trace.failure = trace.failure or "turn_limit"
        trace.failure = trace.failure or "gave_up"
        trace.sent = list(tab.sent)
        return {"ok": False, "why": trace.failure}

    def _run_batch(self, tab: Tab, obs: dict, steps: list[dict], trace: Trace, recorded: list[dict],
                   history: list[str]) -> tuple[bool, dict | None]:
        """Do up to 6 steps on the page as ``obs`` showed it, recording each; stop at the first failure or new page.

        Returns (all done, a result to stop with: approval needed)."""
        els = {e["i"]: e for e in obs.get("els") or []}
        start_url = obs.get("url") or ""
        batch_ok = bool(steps)
        for st in steps[:6]:
            verb, idx, value = st.get("verb"), st.get("el"), str(st.get("value") or "")
            el = els.get(idx) if isinstance(idx, int) else None
            if verb not in NO_TARGET and el is None:
                history.append(f"- {verb} [{idx}]: no such element; nothing done")
                batch_ok = False
                break
            if verb == "goto" and not value:
                batch_ok = False
                break
            el2 = els.get(int(value)) if verb == "drag" and value.strip().isdigit() else None
            if verb == "drag" and el2 is None and (not value.strip() or value.strip().isdigit()):
                history.append(f"- drag [{idx}]: value must be the number of the element to drop it on, or its exact "
                               "visible text; nothing done")
                batch_ok = False
                break
            row = self._do(tab, verb, el, idx, value, trace, el2=el2)
            history.append(f"- {_describe(row)} -> " + ("ok" if row.get("ok") else f"FAILED: {row.get('error', '')}")
                           + (f"; now at {row['url_after']}" if row.get("url_after") and row.get("url_after") != row.get("url_before") else ""))
            if row.get("approval"):
                trace.failure, trace.outcome = "approval", "approval_required"
                trace.sent = list(tab.sent)
                return False, {"ok": False, "why": row.get("error", "approval required"), "approval": True}
            if not row.get("ok"):
                batch_ok = False
                break
            recorded.append(row)
            if row.get("url_after") != start_url:
                break
        return batch_ok, None

    def _spec(self, tab: Tab, el: dict, idx: Any) -> dict:
        spec = {k: el.get(k) for k in ("role", "name", "near", "tag", "type", "cands")}
        try:
            live = tab.live_spec(idx)  # an earlier step in this batch may have changed it
            if live:
                spec = {k: live.get(k) for k in ("role", "name", "near", "tag", "type", "cands")}
        except Exception:  # noqa: BLE001
            pass
        if el.get("frame"):
            spec["frame"] = el["frame"]
        try:
            probe = tab.probe(spec)
            hits = [int(x) for x in probe.get("idx") or [] if str(x).isdigit()]
            if hits != [idx]:
                if idx in hits:
                    spec["nth"], spec["count"] = hits.index(idx), len(hits)
                else:
                    spec["weak"] = True
            if spec.get("name") and tab.first_named(spec, idx):
                spec["first_named"] = True  # kept only if the task names it (see _learn)
        except Exception:  # noqa: BLE001
            spec["weak"] = True
        return spec

    def _do(self, tab: Tab, verb: str, el: dict | None, idx: Any, value: str, trace: Trace, *,
            el2: dict | None = None) -> dict[str, Any]:
        spec = self._spec(tab, el, idx) if el is not None else None
        if verb == "fill" and spec and spec.get("type") == "password" and value:
            trace.hide.append(value)
        t0 = time.monotonic()
        row: dict[str, Any] = {"verb": verb, "target": spec, "value": value}
        sel2 = ""
        if el2 is not None:
            row["target2"] = self._spec(tab, el2, el2["i"])
            row["value"] = value = ""
            sel2 = f'[data-compass-i="{el2["i"]}"]'
        elif verb == "drag":
            sel2 = drop_text(value)  # a place named by its text (a board column is rarely a control)
        try:
            if verb == "upload" and (not value or value not in self._task):
                raise PageError("a file to upload must be named in the task, word for word")
            before_url, before_text = tab.state()
            sel = f'[data-compass-i="{idx}"]' if el is not None else ""
            if el is not None:
                still = tab.count(sel)
                if not still:
                    got = tab.resolve(spec)
                    if not got.get("ok"):
                        raise PageError("the element is gone from the page")
                    sel = got["sel"]
            if verb == "fill" and spec and spec.get("type") == "password" and value and value not in self._task:
                row["value_from_page"] = tab.value_source(value)  # where the page shows it, if it does
            sent_before = len(tab.sent)
            tab.act(verb, sel, value, sel2)
            after_url, after_text = tab.state()
            after = observed_change(before_url, before_text, after_url, after_text) if verb not in ("fill", "choose") else {}
            row.update(ok=True, before=_path_key(before_url), after=after, url_before=before_url, url_after=after_url,
                       sends=tab.sent[sent_before:])
        except NeedsApproval as exc:
            row.update(ok=False, approval=True, error=str(exc)[:200])
        except Exception as exc:  # noqa: BLE001
            row.update(ok=False, error=str(exc).split("\n")[0][:200])
        row["ms"] = round((time.monotonic() - t0) * 1000)
        trace.add(verb=verb, target=spec, value=value, ok=row.get("ok", False), check="recorded" if row.get("ok") else "error",
                  ms=row["ms"], url=row.get("url_after", ""), error=row.get("error", ""))
        return row

    def _proven(self, tab: Tab, data: dict) -> tuple[bool, str]:
        evidence = squash(str(data.get("evidence") or ""))
        answer = squash(str(data.get("answer") or ""))
        if not evidence:
            return False, "no evidence line given"
        _, text = tab.state()
        if not _shown(evidence, text, loose=False):
            return False, f"the line {evidence[:80]!r} is not on the page"
        lines = [x for x in text.split("\n") if _low(x)]
        if not any(_low(x) == _low(evidence) for x in lines):
            start = {_low(x) for x in tab.start_text.split("\n")}
            holding = [x for x in lines if _low(evidence) in _low(x)]
            if holding and all(_low(x) in start for x in holding):
                return False, (f"{evidence[:80]!r} is only part of a longer line that was on the page before anything "
                               "was done (instructions or examples prove nothing); quote the whole line that shows the result")
        if answer and not (_low(answer) in _low(evidence) or len(answer.split()) > 6):
            return False, "the answer is not in the evidence line"
        return True, ""

    def _finish(self, tab: Tab, task: str, data: dict, recorded: list[dict], prefix: list[dict] | None,
                values: dict | None) -> dict[str, Any]:
        url, text = tab.state()
        answer = squash(str(data.get("answer") or ""))
        return {"ok": True, "answer": answer or squash(str(data.get("evidence"))),
                "answer_el": tab.answer_el(answer) if answer and len(answer) <= 200 else None,
                "evidence": squash(str(data.get("evidence") or "")), "params": _params_from(data, task),
                "recorded": recorded, "prefix": prefix or [], "values": dict(values or {}), "final_url": url,
                "final_text": text, "start_text": tab.start_text, "sent": list(tab.sent)}

    # ---- saving what worked -----------------------------------------------------------------------------------------------

    def _learn(self, task: str, url: str, site: str, key: str, out: dict, *, base_values: dict | None = None,
               replaces: str = "") -> bool:
        params = dict(base_values or {})
        params.update(out.get("params") or {})
        secret: set[str] = set()
        used: set[str] = set()
        steps: list[dict] = []
        typed_secrets = {str(r.get("value") or "") for r in out.get("recorded") or []
                         if (r.get("target") or {}).get("type") == "password"} - {""}
        for s in out.get("prefix") or []:
            s = dict(s)
            if "_after_raw" in s:
                raw = s.pop("_after_raw")
                s["after"] = {k: (templatize(v, params, url=True) if k == "url" else [templatize(x, params) for x in v])
                              for k, v in raw.items()}
            steps.append(s)
        for row in out.get("recorded") or []:
            target = dict(row.get("target") or {}) or None
            value = row.get("value") or ""
            is_secret = bool(target and target.get("type") == "password")
            from_page = None
            target2 = dict(row.get("target2") or {}) or None
            if target2:
                if target2.get("weak"):
                    return False
                target2["name"] = templatize(target2.get("name") or "", params)
                target2["near"] = templatize(target2.get("near") or "", params)
                target2["cands"] = [c for c in target2.get("cands") or [] if not value_in(c, params)]
            v_name = _param_for(value, params, password=is_secret, used=used) if value else None
            if v_name:
                used.add(v_name)
            if is_secret and value:
                name = v_name
                if name is None:
                    # a password that is not in the task is never stored; one the page itself shows is read there again
                    from_page = row.get("value_from_page")
                    if not from_page:
                        return False
                else:
                    secret.add(name)
            if target:
                if target.get("weak"):
                    return False  # a step we could not pin to one element would replay unreliably
                target["name"] = templatize(target.get("name") or "", params)
                target["near"] = templatize(target.get("near") or "", params)
                # a selector that holds a task value (an address with the product in it) fits only that value
                target["cands"] = [c for c in target.get("cands") or [] if not value_in(c, params)]
                if "{" not in target["name"]:
                    target.pop("first_named", None)
                lead = re.match(r"\{\w+\}(?=\s+\S)", target["name"])
                if lead:
                    target["lead"] = lead.group(0)  # the task value starts a longer name (a whole product card)
            step = {
                "verb": row["verb"],
                "target": target,
                "value": ("{" + v_name + "}") if v_name else templatize(value, params, url=row["verb"] == "goto"),
                "before": templatize(row.get("before") or "", params, url=True),
                "after": {k: (templatize(v, params, url=True) if k == "url" else _marks_for(v, params, typed_secrets))
                          for k, v in (row.get("after") or {}).items()},
            }
            if target2:
                step["target2"] = target2
            if from_page:
                step["value"], step["value_from_page"] = "", from_page
            if row.get("sends"):
                step["sends"] = True
            steps.append(step)
        if not steps:
            return False
        answer_spec = make_answer_spec(out["answer"], out["evidence"], out.get("final_text") or "", params,
                                       start_text=out.get("start_text") or "", el=out.get("answer_el"))
        skill = route_skill(site=site, start_url=url, task=task, params=params, steps=steps, answer_spec=answer_spec,
                            secret_params=secret)
        self.eng.store.save_action_skill(skill, replaces=replaces)
        spans = spans_for(task, params)
        if spans is not None:
            self.eng.store.save_action_pointer(key, skill["skill_id"], spans)
        return True

    # ---- when it does not work ----------------------------------------------------------------------------------------------

    def _after_failure(self, out, trace, tab, task, url, fallback, fallback_runner, meter, deadline, notes, result, learn):
        if out.get("approval"):
            return result("approval_required", "approval_required", reason=f"APPROVAL_REQUIRED: {out.get('why')}", trace=trace)
        trace.outcome = trace.outcome or "failed"
        if trace.sent or (tab is not None and tab.sent):
            # something was already sent: starting again elsewhere could do it twice
            notes["no_fallback"] = "data was already sent in this run"
            return result("unsure", "unsure", reason=f"stopped after sending data: {out.get('why')}", trace=trace)
        return self._fallback_or_fail(task, url, trace, fallback, fallback_runner, meter, deadline, notes, result,
                                      reason=str(out.get("why") or "compass could not finish"))

    def _fallback_or_fail(self, task, url, trace, fallback, fallback_runner, meter, deadline, notes, result, *, reason: str):
        if trace.outcome == "human_check" or not fallback:
            return result("unsure", "unsure", reason=reason, trace=trace)
        left = max(20.0, deadline - time.monotonic())
        notes["fallback_triggered"] = True
        if fallback_runner is not None:
            fb = fallback_runner(task, url, timeout_s=left)
        else:
            fb = run_browser_use_sync(task, url, model=self.eng.model, effort=self.eng.effort, api_key=self.eng.api_key,
                                      ledger=self.eng.ledger, timeout_s=left, headless=self.eng.headless,
                                      tag="compass_act_fallback")
        meter.add(calls=fb.model_calls, usd=fb.usd)
        notes["fallback_s"] = round(fb.elapsed_s, 3)
        if not fb.ok or not fb.answer:
            return result("unsure", "unsure", reason=fb.error or reason, trace=trace)
        trace.mode = trace.mode + "+fallback"
        return result("fallback", "browser_use_fallback", answer=fb.answer, trace=trace)

    # ---- bits -----------------------------------------------------------------------------------------------------------

    @staticmethod
    def _url(tab: Tab | None) -> str:
        if tab is None:
            return ""
        try:
            return tab.state()[0]
        except Exception:  # noqa: BLE001
            return ""

    @staticmethod
    def _ev(out: dict) -> list[PageEvidence]:
        return [PageEvidence(url=out.get("final_url") or "", title="", status=200, opened_with="browser",
                             snippet=(out.get("evidence") or "")[:240], captured_at=time.time())]

    def _save_trace(self, trace: dict) -> None:
        if self.trace_dir is None:
            return
        try:
            self.trace_dir.mkdir(parents=True, exist_ok=True)
            (self.trace_dir / f"{trace['run_id']}.json").write_text(json.dumps(trace, ensure_ascii=False, default=str),
                                                                    encoding="utf-8")
        except OSError:
            pass
