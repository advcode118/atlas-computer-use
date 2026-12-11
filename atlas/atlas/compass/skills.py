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

# Grammatical words only. when/where/after/before/under/over and short content words stay,
# because they change which fact the question is asking for.
_STOP = frozenset({
    "return", "json", "exactly", "with", "that", "this", "from", "your", "into", "page", "pages",
    "open", "shown", "have", "does", "what", "which", "whose", "whom", "please", "give", "find",
    "tell", "show", "keys", "only", "just", "using", "then", "their", "there", "must", "should",
    "about", "between", "other", "some", "than", "them", "these", "those", "also", "back", "been",
    "being", "down", "else", "here", "once", "same", "such", "very", "were", "will", "would",
    "could", "http", "https", "www", "the", "and", "for", "on", "of", "as", "is", "at", "by",
    "to", "it", "be", "an", "do", "we", "up", "in",
})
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
_MONTH_INDEX["sept"] = 9
_MONTH_RE = "|".join(sorted(_MONTH_INDEX, key=len, reverse=True))
_ISO_RE = re.compile(r"\b(\d{4})-(\d{2})-(\d{2})\b")
_ISO_FIND_RE = re.compile(r"\b(\d{4})-(\d{2})-(\d{2})(?=\b|T)")
_DMY_RE = re.compile(rf"\b(\d{{1,2}})(?:st|nd|rd|th)?\s+({_MONTH_RE})\.?,?\s+(\d{{4}})\b", re.I)
_MDY_RE = re.compile(rf"\b({_MONTH_RE})\.?\s+(\d{{1,2}})(?:st|nd|rd|th)?,?\s+(\d{{4}})\b", re.I)
_NUM_DATE_RE = re.compile(r"\b(\d{1,2})[./](\d{1,2})[./](\d{4})\b")
_DATE_LEFTOVER_RE = re.compile(
    r"\b\d{1,2}[./-]\d{1,2}[./-]\d{4}\b|\b\d{4}[./-]\d{1,2}[./-]\d{1,2}\b|"
    r"\b(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\.?\s+\d{1,2}\b",
    re.I)
_ISO_ASK_RE = re.compile(
    r"yyyy-mm-dd|iso[\s-]*8601|\bas\s+iso\b|\biso[\s-]*format|\bin\s+iso\b|\(iso\)|\biso\s+date\b", re.I)
_OTHER_FORM_RE = re.compile(r"\byyyy\b|\bdd\b|\bmm\b|month\s+dd|dd\s+month|\bdate\s+format\b|\bformatted\s+as\b", re.I)
_QUOTED_RE = re.compile(r"\"([^\"\n]{1,200})\"|'([^'\n]{1,200})'|“([^”\n]{1,200})”|‘([^’\n]{1,200})’")
_WORD_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9'+-]*")
_URL_TAIL = r"(?![\w/?&=.%~:+#-])"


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


def value_in_question(value: str, goal: str) -> bool:
    """The input occurs as its own token. A shorter URL is not a prefix of a longer one."""
    if not value or not goal:
        return False
    if value.startswith(("http://", "https://")):
        return re.search(re.escape(value) + _URL_TAIL, goal) is not None
    if re.search(r"\s", value):
        return value in goal
    return re.search(rf"(?<!\w){re.escape(value)}(?!\w)", goal) is not None


def _quoted_values(goal: str) -> list[str]:
    found: list[str] = []
    for match in _QUOTED_RE.finditer(goal or ""):
        value = next(group for group in match.groups() if group is not None)
        if value not in found:
            found.append(value)
    return found


def extract_slots(goal: str, program: str) -> list[str]:
    """Inputs are quoted question values and whole URLs, never field words or answer keys.

    ``cost`` in ``return the cost of "Alpha"`` is the task, not an input. Rebinding it would let
    a title question reuse a cost program. A quoted name that also sits inside a URL stays an
    input; if replacing it leaves the old name inside another literal, the binding is rejected.
    """
    constants = _string_constants(program)
    present = set(constants)
    chosen: list[str] = []
    for value in _quoted_values(goal):
        if value in present and _distinctive_literal(value):
            chosen.append(value)
    for value in constants:
        if value in chosen or not value.startswith(("http://", "https://")):
            continue
        if value_in_question(value, goal or ""):
            chosen.append(value)
    order = {value: index for index, value in enumerate(constants)}
    chosen.sort(key=lambda value: order.get(value, 10**9))
    return chosen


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
    if set(binding) != set(slots) or any(not value_in_question(value, new_goal) for value in binding.values()):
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


def _every_string_constant(program: str) -> list[str]:
    """Every string literal, including dictionary keys, for the leftover-input check."""
    try:
        tree = ast.parse(program)
    except SyntaxError:
        return []
    return [node.value for node in ast.walk(tree) if isinstance(node, ast.Constant) and isinstance(node.value, str)]


def substitution_applied(program: str, binding: dict[str, str]) -> bool:
    """Every input was replaced, and an old value does not survive inside another literal.

    ``assert "Beta" in page.text`` next to ``re.search(r"Alpha costs")`` still reads Alpha.
    A swap of two inputs is allowed, because each old value is the other's new value.
    """
    constants = set(_string_constants(program))
    new_values = {value for value in binding.values() if isinstance(value, str)}
    for old, new in binding.items():
        if not isinstance(old, str) or not isinstance(new, str) or new not in constants:
            return False
        if old != new and old not in new_values and old in constants:
            return False
    folded = [item.casefold() for item in _every_string_constant(program)]
    for old, new in binding.items():
        if not isinstance(old, str) or old == new or old in new_values:
            continue
        token = old.casefold()
        if token and any(token in item for item in folded):
            return False
    return True


def _status_only(test: ast.AST) -> bool:
    try:
        source = ast.unparse(test)
    except (ValueError, TypeError):
        return False
    return re.fullmatch(r".*\.status\s*==\s*\d+", source.strip()) is not None


def has_page_check(program: str) -> bool:
    """A skill may replay only when an assert checks the page, not a constant or the HTTP status.

    ``assert True``, ``assert 1`` and ``assert page.status == 200`` do not show that the answer
    was read. ``assert nodes`` after a select, and ``assert "Alpha" in page.text``, do.
    """
    try:
        tree = ast.parse(program)
    except SyntaxError:
        return False
    for node in ast.walk(tree):
        if isinstance(node, ast.Assert) and not isinstance(node.test, ast.Constant) and not _status_only(node.test):
            return True
    return False


def intent_tokens(text: str, hide: list[str]) -> tuple[str, ...]:
    """Content words, in order, after the inputs themselves are blanked out.

    Inputs are removed on their own boundaries, so a URL is not stripped out of a longer URL
    and a short slot is not stripped out of a longer word.
    """
    masked = text or ""
    for value in sorted((item for item in hide if item), key=len, reverse=True):
        if value.startswith(("http://", "https://")):
            masked = re.sub(re.escape(value) + _URL_TAIL, " ", masked)
        elif re.search(r"\s", value):
            masked = masked.replace(value, " ")
        else:
            masked = re.sub(rf"(?<!\w){re.escape(value)}(?!\w)", " ", masked)
    found: list[str] = []
    for match in _WORD_RE.finditer(masked):
        word = match.group(0).casefold()
        if word in _STOP or len(word) < 2:
            continue
        found.append(word)
    return tuple(found)


def skill_template(program: str, slots: list[str]) -> str:
    """The program with its inputs blanked, so sibling saves of one skill count as one candidate."""
    text = program or ""
    for slot in sorted((item for item in slots if item), key=len, reverse=True):
        text = text.replace(slot, "\x00")
    return text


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
    blob = " ".join((page_text or "").split()).casefold()
    return all(len(text) < 3 or text in blob for text in _answer_strings(answer))


def answer_is_empty(answer: object) -> bool:
    """A blank leaf is not an answer. Zero and false are answers."""
    if answer is None or answer == "" or answer == {} or answer == []:
        return True

    def walk(item: object) -> bool:
        if isinstance(item, dict):
            return not item or any(walk(value) for value in item.values())
        if isinstance(item, (list, tuple)):
            return not item or any(walk(value) for value in item)
        if item is None:
            return True
        return isinstance(item, str) and not item.strip()

    return walk(answer)


def answer_echoes_inputs(answer: object, inputs: list[str]) -> bool:
    """The answer is just one of the question's own inputs, not something the page added."""
    named = {" ".join(value.split()).casefold() for value in inputs if isinstance(value, str) and value.strip()}
    return any(len(text) >= 3 and text in named for text in _answer_strings(answer))


def asks_for_iso(goal: str) -> bool:
    return _ISO_ASK_RE.search(goal or "") is not None


def asks_for_named_form(goal: str) -> bool:
    """The question names a date layout that is not ISO. Leave the solvers' spelling alone."""
    return _OTHER_FORM_RE.search(goal or "") is not None and not asks_for_iso(goal)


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


def _page_dates(page_text: str) -> tuple[list[tuple[date, str, bool]], bool]:
    """Recognized dates, and whether some other date-like text was left unread.

    An unread date means the page may show a second spelling, so nothing is rewritten.
    """
    found: list[tuple[date, str, bool]] = []
    occupied: list[tuple[int, int]] = []
    numeric_ambiguous = False
    text = page_text or ""

    def take(match: re.Match, day: date | None, is_iso: bool) -> None:
        if day is None or any(start < match.end() and match.start() < end for start, end in occupied):
            return
        occupied.append((match.start(), match.end()))
        found.append((day, match.group(0), is_iso))

    for match in _ISO_FIND_RE.finditer(text):
        take(match, _as_date(int(match.group(1)), int(match.group(2)), int(match.group(3))), True)
    for match in _DMY_RE.finditer(text):
        month = _MONTH_INDEX.get(match.group(2).casefold().rstrip("."))
        take(match, _as_date(int(match.group(3)), month, int(match.group(1))) if month else None, False)
    for match in _MDY_RE.finditer(text):
        month = _MONTH_INDEX.get(match.group(1).casefold().rstrip("."))
        take(match, _as_date(int(match.group(3)), month, int(match.group(2))) if month else None, False)
    for match in _NUM_DATE_RE.finditer(text):
        first, second, year = int(match.group(1)), int(match.group(2)), int(match.group(3))
        days = [day for day in (_as_date(year, second, first), _as_date(year, first, second)) if day is not None]
        if len(set(days)) > 1:
            numeric_ambiguous = True
            occupied.append((match.start(), match.end()))
            continue
        if len(days) == 1:
            take(match, days[0], False)
    covered = []
    cursor = 0
    for start, end in sorted(occupied):
        covered.append(text[cursor:start])
        cursor = max(cursor, end)
    covered.append(text[cursor:])
    ambiguous = numeric_ambiguous or _DATE_LEFTOVER_RE.search(" ".join(covered)) is not None
    return found, ambiguous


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
    if len(of_day) == 1:
        return of_day[0][0] if not wants_iso else day.isoformat()
    if wants_iso:
        return day.isoformat()
    return None


def normalize_answer_dates(answer: object, goal: str, page_text: str) -> object:
    """Copy the page's date spelling, or ISO when the question asks for it.

    A value changes only when it is itself one date and the page shows exactly one spelling of
    that day (or the question asked for ISO and the day is on the page). Two spellings stay as
    the program returned them.
    """
    if asks_for_named_form(goal):
        return answer
    spellings, ambiguous = _page_dates(page_text)
    if ambiguous:
        return answer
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
