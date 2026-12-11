"""Per-site skills: a saved program with the question's own values as inputs.

A skill replays only when a new question is the same task with different inputs. The binding is
either a word-for-word skeleton match or a single matcher reply, and both are rejected unless
every new value is copied from the question, the task's other words stay in the same order, and
the program still checks the live page. Nothing here calls a model or the network.
"""
from __future__ import annotations

import ast
import json
import re
from datetime import date

# Words that rephrase a task without changing it. Content words (price, title, date) stay.
_STOP = frozenset({
    "return", "json", "exactly", "with", "that", "this", "from", "your", "into", "page", "pages",
    "open", "shown", "have", "does", "what", "which", "when", "where", "whose", "whom", "how",
    "please", "give", "find", "tell", "show", "keys", "only", "just", "using", "then", "their",
    "there", "must", "should", "about", "after", "before", "between", "each", "other", "some",
    "than", "them", "these", "those", "under", "over", "also", "back", "been", "being", "both",
    "down", "else", "here", "once", "same", "such", "very", "were", "will", "would", "could",
    "http", "https", "www", "html", "text", "true", "false", "null", "none",
})
# Short words that change the task. They are kept even though they are under four letters.
_KEEP_SHORT = frozenset({"not", "no", "non", "without", "except"})
_SLOT_STOP = frozenset({
    "answer", "json", "page", "https", "http", "true", "false", "null", "none", "text", "html",
    "utf-8", "utf8", "div", "span", "table", "href", "title", "string", "number", "integer",
    "object", "array", "key", "keys", "value", "values", "item", "items", "name", "names",
})
_MONTHS = (
    "january february march april may june july august september october november december".split()
)
_MONTH_INDEX = {name: index for index, name in enumerate(_MONTHS, 1)}
_MONTH_INDEX.update({name[:3]: index for index, name in enumerate(_MONTHS, 1)})
_MONTH_RE = "|".join(sorted(_MONTH_INDEX, key=len, reverse=True))
_ISO_RE = re.compile(r"\b(\d{4})-(\d{2})-(\d{2})\b")
_DMY_RE = re.compile(rf"\b(\d{{1,2}})(?:st|nd|rd|th)?\s+({_MONTH_RE})\s+(\d{{4}})\b", re.I)
_MDY_RE = re.compile(rf"\b({_MONTH_RE})\s+(\d{{1,2}})(?:st|nd|rd|th)?,?\s+(\d{{4}})\b", re.I)
_ISO_ASK_RE = re.compile(r"yyyy-mm-dd|iso[\s-]*8601|\bas\s+iso\b|\biso\s+date\b|\biso\s+format\b", re.I)
_QUOTED_RE = re.compile(r"[\"'“”‘’]([^\"'“”‘’]{1,200})[\"'“”‘’]")
_WORD_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9'+-]*")


def _dict_key_ids(tree: ast.AST) -> set[int]:
    keys: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Dict):
            for key in node.keys:
                if isinstance(key, ast.Constant) and isinstance(key.value, str):
                    keys.add(id(key))
    return keys


def _string_constants(program: str) -> list[str]:
    """String literals a binding may replace. Dictionary keys are the output contract, not inputs."""
    try:
        tree = ast.parse(program)
    except SyntaxError:
        return []
    skip = _dict_key_ids(tree)
    found: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in skip:
            found.append(node.value)
    return found


def _distinctive_literal(value: str) -> bool:
    text = value.strip()
    if text.casefold() in _SLOT_STOP:
        return False
    if text.startswith(("http://", "https://")):
        return True
    if len(text) < 3 or not re.search(r"[A-Za-z0-9]", text):
        return False
    if len(text) < 4 and not re.search(r"\d", text):
        return False
    return True


def _mentioned(value: str, goal: str) -> bool:
    if value.startswith(("http://", "https://")) or re.search(r"\s", value):
        return value in goal
    return re.search(rf"(?<!\w){re.escape(value)}(?!\w)", goal) is not None


def extract_slots(goal: str, program: str) -> list[str]:
    """Inputs of one saved program: quoted question values and other literals the program reads.

    A dictionary key is never an input, so rebinding cannot rename the answer's fields. A shorter
    literal that is only a piece of a longer input is dropped.
    """
    constants = _string_constants(program)
    present = set(constants)
    chosen: list[str] = []
    for match in _QUOTED_RE.finditer(goal or ""):
        value = match.group(1)
        if value in present and _distinctive_literal(value) and value not in chosen:
            chosen.append(value)
    for value in constants:
        if value in chosen or not _distinctive_literal(value) or not _mentioned(value, goal or ""):
            continue
        chosen.append(value)
    chosen.sort(key=len, reverse=True)
    kept: list[str] = []
    for value in chosen:
        if any(value != other and value in other for other in kept):
            continue
        kept.append(value)
    order = {value: index for index, value in enumerate(constants)}
    kept.sort(key=lambda value: order.get(value, 10**9))
    return kept


def align_slots(old_goal: str, slots: list[str], new_goal: str) -> dict[str, str] | None:
    """Fill inputs when the new question is the old one with those inputs replaced, and nothing else.

    Returns None unless every input is filled from the new question and the words around them match
    exactly. A reworded question is not a skeleton hit.
    """
    if not slots or not old_goal or not new_goal:
        return None
    by_length = sorted(set(slots), key=len, reverse=True)
    parts: list[tuple[str, str]] = []
    buffer: list[str] = []
    index = 0
    while index < len(old_goal):
        matched = next((slot for slot in by_length if old_goal.startswith(slot, index)), None)
        if matched is None:
            buffer.append(old_goal[index])
            index += 1
            continue
        if buffer:
            parts.append(("lit", "".join(buffer)))
            buffer = []
        parts.append(("slot", matched))
        index += len(matched)
    if buffer:
        parts.append(("lit", "".join(buffer)))
    seen = [value for kind, value in parts if kind == "slot"]
    if set(slots) - set(seen):
        return None
    chunks = ["^"]
    groups: list[str] = []
    for kind, value in parts:
        if kind == "lit":
            chunks.append(re.escape(value))
        else:
            groups.append(value)
            chunks.append(r"(.+?)")
    chunks.append("$")
    match = re.fullmatch("".join(chunks), new_goal, re.S)
    if match is None:
        return None
    binding: dict[str, str] = {}
    for old, new in zip(groups, match.groups()):
        if not new or new != new.strip() or "\n" in new or len(new) > 300:
            return None
        if old in binding and binding[old] != new:
            return None
        binding[old] = new
    if set(binding) != set(slots) or any(value not in new_goal for value in binding.values()):
        return None
    return binding


def substitute(program: str, binding: dict[str, str]) -> str | None:
    """Replace input literals. Dictionary keys stay, so a new value cannot rename the answer."""
    if not program or not binding:
        return None
    try:
        tree = ast.parse(program)
    except SyntaxError:
        return None
    skip = _dict_key_ids(tree)

    class Rewriter(ast.NodeTransformer):
        def visit_Constant(self, node: ast.Constant) -> ast.AST:
            if id(node) in skip or not isinstance(node.value, str) or node.value not in binding:
                return node
            return ast.Constant(value=binding[node.value])

    try:
        return ast.unparse(Rewriter().visit(tree))
    except (ValueError, TypeError):
        return None


def substitution_applied(program: str, binding: dict[str, str]) -> bool:
    """Every input was a real literal, and an old value is gone once its replacement differs."""
    constants = set(_string_constants(program))
    for old, new in binding.items():
        if not isinstance(old, str) or not isinstance(new, str):
            return False
        if new not in constants:
            return False
        if old != new and old in constants:
            return False
    return True


def has_page_check(program: str) -> bool:
    """A skill may replay only when the program asserts something about the page.

    ``assert True`` does not count: a replay with no real check would be a guess.
    """
    try:
        tree = ast.parse(program)
    except SyntaxError:
        return False
    for node in ast.walk(tree):
        if not isinstance(node, ast.Assert):
            continue
        test = node.test
        if isinstance(test, ast.Constant) and test.value is True:
            continue
        return True
    return False


def intent_tokens(text: str, hide: list[str]) -> tuple[str, ...]:
    """Content words, in order, after the inputs themselves are blanked out."""
    masked = text or ""
    for value in sorted((item for item in hide if item), key=len, reverse=True):
        masked = masked.replace(value, " ")
    found: list[str] = []
    for match in _WORD_RE.finditer(masked):
        word = match.group(0).casefold()
        if word in _STOP:
            continue
        if len(word) < 4 and word not in _KEEP_SHORT:
            continue
        found.append(word)
    return tuple(found)


def parse_skill_choice(text: str) -> dict | None:
    """A matcher reply is usable only when it explicitly says it is confident and names inputs."""
    match = re.search(r"\{.*\}", text or "", re.S)
    if match is None:
        return None
    try:
        data = json.loads(match.group(0))
    except json.JSONDecodeError:
        return None
    if not isinstance(data, dict) or data.get("confident") is not True:
        return None
    skill = data.get("skill")
    params = data.get("params")
    if not isinstance(skill, str) or not skill or not isinstance(params, dict) or not params:
        return None
    clean: dict[str, str] = {}
    for key, value in params.items():
        if not isinstance(key, str) or not isinstance(value, str) or not value.strip():
            return None
        clean[key] = value.strip()
    return {"skill": skill, "params": clean}


def _answer_strings(answer: object) -> list[str]:
    found: list[str] = []

    def walk(item: object) -> None:
        if isinstance(item, dict):
            for value in item.values():
                walk(value)
        elif isinstance(item, (list, tuple)):
            for value in item:
                walk(value)
        elif isinstance(item, str):
            found.append(" ".join(item.split()).casefold())

    walk(answer)
    return found


def answer_strings_grounded(answer: object, page_text: str, goal: str = "") -> bool:
    """Every answer string of three or more characters is on a live page.

    The question naming a value is not evidence. ``goal`` is accepted so callers can pass it,
    and it is not used.
    """
    del goal
    blob = (page_text or "").casefold()
    return all(len(text) < 3 or text in blob for text in _answer_strings(answer))


def answer_echoes_inputs(answer: object, inputs: list[str]) -> bool:
    """The answer is just one of the question's own inputs, not something the page added."""
    named = {" ".join(value.split()).casefold() for value in inputs if isinstance(value, str) and value.strip()}
    return any(len(text) >= 3 and text in named for text in _answer_strings(answer))


def asks_for_iso(goal: str) -> bool:
    return _ISO_ASK_RE.search(goal or "") is not None


def _as_date(year: int, month: int, day: int) -> date | None:
    try:
        return date(year, month, day)
    except ValueError:
        return None


def _parse_date_token(text: str) -> date | None:
    stripped = (text or "").strip()
    iso = _ISO_RE.fullmatch(stripped)
    if iso:
        return _as_date(int(iso.group(1)), int(iso.group(2)), int(iso.group(3)))
    dmy = _DMY_RE.fullmatch(stripped)
    if dmy:
        return _as_date(int(dmy.group(3)), _MONTH_INDEX[dmy.group(2).casefold()], int(dmy.group(1)))
    mdy = _MDY_RE.fullmatch(stripped)
    if mdy:
        return _as_date(int(mdy.group(3)), _MONTH_INDEX[mdy.group(1).casefold()], int(mdy.group(2)))
    return None


def _page_dates(page_text: str) -> list[tuple[date, str, bool]]:
    found: list[tuple[date, str, bool]] = []
    occupied: list[tuple[int, int]] = []

    def take(match: re.Match, day: date | None, is_iso: bool) -> None:
        if day is None or any(start < match.end() and match.start() < end for start, end in occupied):
            return
        occupied.append((match.start(), match.end()))
        found.append((day, match.group(0), is_iso))

    for match in _ISO_RE.finditer(page_text or ""):
        take(match, _as_date(int(match.group(1)), int(match.group(2)), int(match.group(3))), True)
    for match in _DMY_RE.finditer(page_text or ""):
        take(match, _as_date(int(match.group(3)), _MONTH_INDEX[match.group(2).casefold()], int(match.group(1))), False)
    for match in _MDY_RE.finditer(page_text or ""):
        take(match, _as_date(int(match.group(3)), _MONTH_INDEX[match.group(1).casefold()], int(match.group(2))), False)
    return found


def _page_spelling(day: date, spellings: list[tuple[date, str, bool]], wants_iso: bool) -> str | None:
    """The date text to copy, or None when the page does not show exactly one form."""
    seen: set[str] = set()
    of_day: list[tuple[str, bool]] = []
    for found, spelling, is_iso in spellings:
        if found != day:
            continue
        key = " ".join(spelling.split()).casefold()
        if key in seen:
            continue
        seen.add(key)
        of_day.append((spelling, is_iso))
    if not of_day:
        return None
    if wants_iso:
        return day.isoformat()
    non_iso = [spelling for spelling, is_iso in of_day if not is_iso]
    iso = [spelling for spelling, is_iso in of_day if is_iso]
    if len(non_iso) == 1 and not iso:
        return non_iso[0]
    return None


def normalize_answer_dates(answer: object, goal: str, page_text: str) -> object:
    """Copy the page's date spelling, or ISO when the question asks for it.

    A value changes only when it is itself one date and the page shows exactly one spelling of
    that day (or the question asked for ISO and the day is on the page). Two spellings stay as
    the program returned them.
    """
    spellings = _page_dates(page_text)
    wants_iso = asks_for_iso(goal)

    def rewrite(value: object) -> object:
        if isinstance(value, dict):
            return {key: rewrite(item) for key, item in value.items()}
        if isinstance(value, list):
            return [rewrite(item) for item in value]
        if isinstance(value, tuple):
            return tuple(rewrite(item) for item in value)
        if not isinstance(value, str):
            return value
        day = _parse_date_token(value)
        if day is None:
            return value
        spelling = _page_spelling(day, spellings, wants_iso)
        return value if spelling is None else spelling

    return rewrite(answer)
