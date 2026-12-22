"""Policy guards and execution budgets for the Atlas compass."""
from __future__ import annotations

import re
import time
from dataclasses import dataclass
from urllib.parse import urlparse

from ..contract import StepSpec
from ..sandbox_proxy import public_dns_hostname, www_apex_twin

# Domain-independent irreversible-action vocabulary.  The compass never relies on this list to decide
# what is true on the web; it only decides when execution must pause for explicit commit approval.
_COMMIT_PATTERNS = [
    r"\b(?:purchase|purchasing|buy|buying)\b\s+(?:(?:a|an|any|some|the|this|that|these|those|it|now)\b|[£$€])",
    # Imperative purchase at a clause start ("Buy two notebooks", "please buy ...", "then purchase ...").
    r"(?:^|(?<=[.!?;:,\n])|\b(?:and|then)\b)\s*(?:(?:please|kindly|and|then|now|also|just|so|go\s+and|"
    r"(?:could|can|would|will)\s+you)\s+)*(?:buy|purchase)\b\s+(?=[\w£$€])",
    r"\bplace\b.{0,24}\border\b(?!\s+(?:of|by)\b)",
    r"\border\s+(?:a|an|any|some|the|this|that|it|one|my|our)\b",
    r"\border\s+(?:\d+|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|few|several|dozen)\b",
    r"(?:^|(?<=[.!?;:,\n])|\b(?:and|then)\b)\s*(?:(?:please|kindly|and|then|also|just|so|go\s+and|"
    r"(?:could|can|would|will)\s+you)\s+)*order\s+now\b",
    r"\b(?:checkout|check\s+out)\b(?:\s+(?:now|the|this|my|our|using|with)\b)?",
    r"\b(?:pay|paying)\b\s+(?:(?:for|with|using|the|a|an)\b|[£$€])",
    r"\b(?:payment|charge|charging|billing)\b.{0,40}\b(?:submit|complete|confirm|finali[sz]e|now)\b",
    # "Book the First" is a heading of a novel, not a booking.
    r"\b(?!(?-i:Book the (?:First|Second|Third|Fourth|Fifth|Sixth|Seventh|Eighth|Ninth|Tenth|Last))"
    r"\s*(?:$|[.,;:)\"']|(?:and|or|to|for|of|in|is|has|heading|section|chapters?)\b))"
    # and "the author of the book it finds" is about a book.
    r"(?<!\bthe )(?<!\bthis )(?<!\bthat )(?<!\bwhich )(?<!\beach )(?<!\bwhat )(?<!\bfirst )(?:book|reserve)\s+(?:a|an|the|this|that|it|one|my|our)\b",
    r"\b(?:complete|confirm|finali[sz]e|submit)\b.{0,50}\b(?:booking|order|purchase|payment|reservation)\b",
    r"\b(?:permanently|irreversibly)\b.{0,30}\b(?:delete|erase|remove|destroy)\b",
    r"\b(?:delete|erase|remove|destroy)\b.{0,60}\b(?:permanently|forever|irreversibly)\b",
    r"\b(?:delete|erase|destroy)\b.{0,40}\b(?:account|record|profile|data|file|document|post|comment|message|booking|reservation|order|subscription)\b",
    r"\bremove\b.{0,40}\b(?:account|record|profile|post|comment|message|booking|reservation|order|subscription)\b",
    r"\bcancel\b.{0,30}\b(?:subscription|membership|order|booking|reservation)\b",
    r"\b(?:send|post|publish|submit)\b.{0,50}\b(?:message|email|comment|post|reply|review|form|application|registration|request|payment|order|listing|anything|something)\b",
    r"\bsubmit\b(?:\s+it\b|\s+now\b)",
    r"\b(?:send|post|publish)\s+(?:it|them|this|that)\b(?!\s+(?:to\s+(?:me|us)|back)\b)",
    r"\b(?:transfer|wire|withdraw|deposit)\b.{0,50}\b(?:money|funds|payment|balance|ownership|tokens?|coins?|checks?|cheques?)\b",
]
_NEGATION_RE = re.compile(
    r"\b(?:do\s+not|does\s+not|did\s+not|don'?t|must\s+not|should\s+not|never|without|avoid|avoiding|"
    r"refrain\s+from|instead\s+of|rather\s+than|no)\b(?:\W+[a-z]+){0,6}\W*$",
    re.I,
)
_COST_OF_ACQUISITION_RE = re.compile(
    r"\b(?:cost|price|total|value|amount|budget)\b\W+(?:of|for|to)\W*$",
    re.I,
)
_CLAUSE_BOUNDARY_RE = re.compile(r"[.!?;:(),\n]")
_SENTENCE_END_RE = re.compile(r"[.!?\n]")
_THEN_RE = re.compile(r"\bthen\b", re.I)
_IF_SO_RE = re.compile(r"\bif\s+so\b", re.I)
# In "check whether X and submit Y" / "check if X and if so submit Y", the reporting clause
# ends at the coordinator; the later imperative is classified on its own.
_REPORTING_CLAUSE_END_RE = re.compile(
    r"\b(?:and|but|or)\s+(?:(?:if\s+so|then)\s+)?(?:please\s+)?$",
    re.I,
)
# A clause that opens with a condition ("if ...", "when ...", "unless ...") and has not yet reached its
# consequent (a "then" or a clause boundary).
_CONDITION_OPEN_RE = re.compile(
    r"^\W*(?:(?:and|but|so|or)\s+)?(?:only\s+)?(?:if|when|whenever|unless|once|provided(?:\s+that)?|"
    r"as\s+long\s+as|in\s+case|assuming)\b",
    re.I,
)
# The same introducer embedded after an imperative ("check the draft and if ...").  Once a comma,
# semicolon or explicit "then" opens the consequent, _clause_prefix drops everything before it; a
# introducer still visible in the clause prefix is therefore an unclosed condition.
_CONDITION_EMBEDDED_RE = re.compile(
    r"\b(?:only\s+)?(?:if|when|whenever|unless|once|provided(?:\s+that)?|as\s+long\s+as|in\s+case|assuming)\b",
    re.I,
)
# Negation that directly governs the following verb ("do not submit", "never just send").
_ADJACENT_NEGATION_RE = re.compile(
    r"\b(?:do\s+not|does\s+not|did\s+not|don'?t|must\s+not|should\s+not|never|not|without|avoid|avoiding|"
    r"refrain\s+from|instead\s+of|rather\s+than)(?:\W+(?:please|just|ever|yet|now|actually|go\s+and))*\W*$",
    re.I,
)
# Explicit negation operators whose scope can continue across a same-clause verb coordination:
# "do not select or purchase", "don't add, submit or send", "never submit nor send".
_COORDINATED_NEGATION_START_RE = re.compile(
    r"\b(?:do\s+not|does\s+not|did\s+not|don'?t|must\s+not|should\s+not|never)\b",
    re.I,
)
_COORDINATION_AT_VERB_RE = re.compile(r"(?:\bor\b|\bnor\b)\s*$|,\s*$", re.I)
_COORDINATION_BREAK_RE = re.compile(
    r"\b(?:but|however|instead|rather|then|if|when|whenever|unless|because|since|although)\b",
    re.I,
)
# Hypothetical framing inside the same clause: "how much would it cost to buy", "what would happen if I send".
# A bare conditional ("if X then send Y", "when X, submit Y") is NOT hypothetical: its branch action is an
# instruction and stays a commit.  Only question/what-if framing, or "if" in the "whether" sense after a
# reporting verb ("check if I can submit"), marks the clause as hypothetical.
_HYPOTHETICAL_RE = re.compile(
    r"\b(?:whether|suppose|supposing|hypothetically|imagine|how\s+much|how\s+many|what\s+if|"
    r"what\s+(?:would|will|could|might|happens|happened)|would\s+happen|were\s+to|"
    r"(?:check|see|find\s+out|tell\s+me|know|determine|verify|ask|wonder|show\s+me|report)\s+if|"
    r"(?:would|could|might|should)\s+(?:it|i|we|they|one|someone|that|this))\b",
    re.I,
)
_IMPLICIT_COMMIT_VERB_RE = re.compile(
    r"(?<![\w-])(?:submit|send|publish|post|pay|buy|order|book|delete|confirm)(?![\w-])",
    re.I,
)
_IMPLICIT_COMMIT_SUFFIX_RE = re.compile(
    r"\s*(?:$|[.!?;:,\n]|\s+(?:and|then|but|or)\b)",
    re.I,
)
_IMPLICIT_IMPERATIVE_PREFIX_RE = re.compile(
    r"(?:^|[.!?;:,\n]|\b(?:and|then|but|or|so)\b)\s*"
    r"(?:(?:please|kindly|now|also|just|permanently|irreversibly|go\s+and|(?:could|can|would|will)\s+you)\s+)*"
    r"(?:(?:if\s+so|then)\s+)*$",
    re.I,
)
_EXPLICIT_INSTRUCTION_PREFIX_RE = re.compile(
    r"(?:\b(?:i|we)\s+(?:want|need|would\s+like)\s+you\s+to|"
    r"\byou\s+(?:must|should|need\s+to|have\s+to)|\byour\s+(?:task|job)\s+is\s+to)\s*$",
    re.I,
)
# A sentence ending in "?" is a question unless it is a polite request addressed to the agent.
_POLITE_REQUEST_RE = re.compile(r"^\W*(?:please\s+)?(?:could|can|would|will)\s+you\b", re.I)
# Verbs that can carry irreversible action meaning inside the broader commit patterns above.  The
# object-only nouns (order, payment, booking, reservation) are deliberately absent: in phrases such as
# "place the order" the action position is "place", and evaluating the noun as a second verb would
# lose the negation that governs "place".
_COMMIT_VERB_RE = re.compile(
    r"\b(?:purchase|purchasing|buy|buying|place|checkout|pay|paying|complete|confirm|finali[sz]e|"
    r"submit|book|reserve|delete|erase|remove|destroy|cancel|send|post|publish|transfer|wire|withdraw|deposit)\b(?!-\w)"
    r"|\bcheck\s+out\b",
    re.I,
)
_ORDERING_DIRECTIVE_RE = re.compile(
    r"\b(?:chronologically|alphabetically|numerically|ascending|descending)\b"
    r"|\bin\s+(?:ascending|descending|(?:reverse\s+)?(?:alphabetic(?:al)?|numeric(?:al)?|chronological))\s+order\b"
    r"|\bin\s+reverse\s+order\b"
    r"|\b(?:a\s+to\s+z|z\s+to\s+a)\b"
    r"|\bby\s+(?:date|price|cost|name|title|size|rating|rank|popularity|relevance|time|timestamp|year|version|number|count)\b"
    r"|\bfrom\s+(?:the\s+)?(?:earliest|latest|newest|oldest|lowest|highest|smallest|largest|first|last)\s+to\s+"
    r"(?:the\s+)?(?:earliest|latest|newest|oldest|lowest|highest|smallest|largest|first|last)\b"
    r"|\b(?:earliest|latest|newest|oldest|lowest|highest|smallest|largest)\s+to\s+"
    r"(?:earliest|latest|newest|oldest|lowest|highest|smallest|largest)\b",
    re.I,
)
_ORDERING_ACTION_BOUNDARY_RE = re.compile(
    r"\b(?:and|or|then|but|before|after|while|compare|check|find|filter|extract)\b",
    re.I,
)
_ORDERING_LISTING_VERB_RE = re.compile(r"\b(?:list|show|return)\b", re.I)
_ORDERING_DETERMINER_RE = re.compile(
    r"\b(?:the|a|an|this|these|those|my|our|your|their|its|his|her|some|any)\s*$",
    re.I,
)
_ORDERING_SOURCE_OR_DELIVERY_RE = re.compile(
    r"\b(?:for\s+(?:delivery|shipping|shipment|pickup|dispatch)|sorted\s+by|filtered\s+by|ordered\s+by)\b",
    re.I,
)
_ORDERING_FROM_RE = re.compile(r"\bfrom\b", re.I)
_ORDERING_RANGE_AFTER_FROM_RE = re.compile(
    r"\s+(?:(?:the\s+)?(?:earliest|latest|newest|oldest|lowest|highest|smallest|largest|first|last)\s+to|"
    r"a\s+to\s+z|z\s+to\s+a)\b",
    re.I,
)
_ORDERING_COLLECTION_OBJECT_RE = re.compile(
    r"\b(?:lists?|tables?|rows|results|records|entries|items|catalog(?:ue)?s?)\b",
    re.I,
)
_ORDERING_OBJECT_MODIFIER_BOUNDARY_RE = re.compile(
    r"\b(?:at|by|for|from|in|into|on|to|where|with|without|displayed|listed|shown|sorted|filtered|ordered)\b",
    re.I,
)
_ORDERING_PAYMENT_CUE_RE = re.compile(
    r"\b(?:buy|buying|bought|purchase|purchases|purchased|purchasing|checkout|check[-\s]out|"
    r"paying(?!\s+(?:close\s+|careful\s+)?attention\b)|pay(?!\s+(?:close\s+|careful\s+)?attention\b)|"
    r"pays|paid|payments?|credit[-\s]cards?|debit[-\s]cards?|carts?)\b",
    re.I,
)
_ORDERING_FULFILLMENT_CUE_RE = re.compile(
    r"\b(?:deliver(?:y|ed|s|ing)?|fulfil(?:l)?ment|dispatch(?:ed|es|ing)?|shipping|shipments?|shipped|"
    r"pick[-\s]?up)\b"
    r"|\bship(?:s|ped|ping)?[-\s]+(?:to|it|them|this|that)\b"
    r"|\bship(?:s|ped|ping)?[-\s]+(?:the|a|an|my|our|your|their)\b[^.!?;:,\n]{0,50}?[-\s]+to\b",
    re.I,
)
_ORDERING_QUANTITY_WORD_RE = r"(?:\d+|one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|few|several)"
_ORDERING_QUANTITY_CUE_RE = re.compile(
    rf"\border\s+{_ORDERING_QUANTITY_WORD_RE}\b"
    rf"|\b{_ORDERING_QUANTITY_WORD_RE}\s+(?:boxes?|packs?|cases?|cartons?|units?|pairs?|sets?|copies|dozen)\b"
    r"|\b(?:quantity|qty)\b",
    re.I,
)
_ORDERING_INDEFINITE_ORDER_FOR_RE = re.compile(
    r"\border\s+(?:a|an)\s+([^.!?;:,\n]{0,80}?)\s+for\b",
    re.I,
)
_ORDERING_ORDER_FOR_ROLE_RE = re.compile(
    r"\border\s+(?:a|an|the|this|that)\s+[^.!?;:,\n]{0,80}?\s+for\s+"
    r"(?:me|him|her|them|us|myself|the\s+recipient|(?:a|an|my)\s+(?:friend|customer|client|buyer|recipient)|"
    r"my\s+(?:wife|husband|partner|mother|father|mom|dad|home|office|address))\b",
    re.I,
)
_ORDERING_ORDER_FOR_NAME_RE = re.compile(
    r"\b[Oo]rder\s+(?:[Aa]n?|[Tt]he|[Tt]his|[Tt]hat)\s+[^.!?;:,\n]{0,80}?\s+for\s+[A-Z][a-z]+\b"
)
_ORDERING_RECIPIENT_ADDRESS_RE = re.compile(
    r"\b(?:recipient(?:'s)?|shipping|delivery|billing)\s+address\b",
    re.I,
)
_ORDERING_SORT_LOOKAHEAD_CHARS = 80
_SEARCH_SUBMISSION_RE = re.compile(
    r"\bsubmit\s+(?:the\s+|a\s+|this\s+)?(?:['\"][^'\"]+['\"]\s+)?(?:[\w-]+\s+){0,3}"
    r"(?:search|filter)(?:\s+(?:form|query))?\b",
    re.I,
)
_SEARCH_TEXT_FORM_SUBMISSION_RE = re.compile(
    r"\bsubmit\s+"
    r"(?:['\"][^'\"]{1,80}['\"]|[A-Za-z0-9][\w+.-]*(?:\s+[A-Za-z0-9][\w+.-]*){0,4})"
    r"\s+(?:in|into|to|on)\s+(?:the\s+)?(?:[\w-]+\s+){0,3}"
    r"(?:search|filter|lookup|query)\s+(?:form|box|bar|input|field)\b",
    re.I,
)
_SEARCH_PRONOUN_SUBMIT_RE = re.compile(
    r"\bsubmit(?:\s+(?:it|the\s+form))?(?=\s*(?:$|[.!?;:,\n]|\b(?:and|then|to)\b))",
    re.I,
)
_SEARCH_ANTECEDENT_RE = re.compile(r"\b(?:search|filter)\s+(?:form|box|query|bar|input)\b", re.I)
# After the last search/filter antecedent in a sentence, a pronoun submission ("submit it" /
# "submit the form") is unambiguous ONLY when no intervening clause or action verb introduces
# another object/action.
_SEARCH_PRONOUN_TAIL_RE = re.compile(
    r"^\s*(?:"
    r"to\s+(?:search|filter|look\s*up|query|find)\s+"
    r"(?:(?:for|by)\s+)?"
    r"(?:['\"][^'\"]{1,120}['\"]|[A-Za-z0-9][\w+.-]*(?:\s+[A-Za-z0-9][\w+.-]*){0,3})"
    r"\s*)?"
    r"(?:,\s*)?(?:and\s+|then\s+|and\s+then\s+)?$",
    re.I,
)
_INTERVENING_NON_SEARCH_VERB_RE = re.compile(
    r"\b(?:fill|complete|write|compose|draft|create|open|click|select|choose|upload|attach|"
    r"edit|update|add|send|post|pay|buy|book|place|delete|cancel|confirm|vote|cast|apply|enter|type)\b",
    re.I,
)
_NON_SEARCH_COMMIT_NOUN_RE = re.compile(
    r"\b(?:order|booking|reservation|purchase|payment|checkout|account|registration|register|"
    r"signup|sign[-\s]*up|login|log\s*in|signin|sign[-\s]*in|password|passwd|credential|"
    r"application|message|email|comment|post|reply|review|listing|transfer|wire|delete|cancel|"
    r"request|ticket|inquiry|complaint|feedback|survey)\b",
    re.I,
)
# Browser-control wording wraps the commit verb in an imperative UI gesture: "click Submit",
# "press 'Place order'", or "tap Confirm payment".  The wrapper is not itself in the commit-vocabulary
# match, so it needs an explicit imperative-context check at the underlying commit verb.
_UI_CONTROL_WRAPPER_RE = re.compile(
    r"\b(?:click|press|tap|hit)\s+(?:on\s+)?(?:the\s+)?['\"]?\s*$",
    re.I,
)


def _parenthetical_span(text: str, start: int) -> tuple[int, int] | None:
    """Innermost open-parenthesis span containing *start*, or None."""
    stack: list[int] = []
    for index, char in enumerate(text):
        if index == start:
            return (stack[-1], index) if stack else None
        if char == "(":
            stack.append(index)
        elif char == ")" and stack:
            stack.pop()
    return None


def _inside_parenthetical(text: str, start: int) -> bool:
    """Whether *start* is inside parentheses; parentheses are clause boundaries, not blanket exemptions."""
    return _parenthetical_span(text, start) is not None


def _imperative_inside_parenthetical(text: str, start: int) -> bool:
    """Whether a parenthesized verb is itself imperative within that parenthetical clause."""
    span = _parenthetical_span(text, start)
    if span is None:
        return False
    prefix = text[span[0] + 1:start]
    return bool(_IMPLICIT_IMPERATIVE_PREFIX_RE.search(prefix))


def _containing_clause(text: str, start: int) -> str:
    """The punctuation-delimited clause containing a verb, excluding adjacent clauses/prohibitions."""
    clause_start = max((m.end() for m in _CLAUSE_BOUNDARY_RE.finditer(text, 0, start)), default=0)
    boundary = _CLAUSE_BOUNDARY_RE.search(text, start)
    clause_end = boundary.start() if boundary is not None else len(text)
    return text[clause_start:clause_end]


def _ordering_sort_tail_end(text: str, tail_start: int, scan_end: int) -> int:
    """End of the noun phrase that ``order`` can plausibly mean “arrange”.

    Source, delivery and participial noun modifiers (``from the catalog``,
    ``for delivery``, ``catalog sorted by price``) are not part of that noun
    phrase.  ``list``/``show``/``return`` start a new action only when they are
    not themselves nouns governed by a determiner (``the list of releases``).
    """
    boundary_starts = []
    for boundary_re in (_CLAUSE_BOUNDARY_RE, _ORDERING_ACTION_BOUNDARY_RE, _ORDERING_SOURCE_OR_DELIVERY_RE):
        boundary = boundary_re.search(text, tail_start, scan_end)
        if boundary is not None:
            boundary_starts.append(boundary.start())
    for boundary in _ORDERING_LISTING_VERB_RE.finditer(text, tail_start, scan_end):
        if not _ORDERING_DETERMINER_RE.search(text[:boundary.start()]):
            boundary_starts.append(boundary.start())
    for boundary in _ORDERING_FROM_RE.finditer(text, tail_start, scan_end):
        if not _ORDERING_RANGE_AFTER_FROM_RE.match(text, boundary.end()):
            boundary_starts.append(boundary.start())
    return min([scan_end, *boundary_starts])


def _ordering_collection_object(tail: str) -> bool:
    directive = _ORDERING_DIRECTIVE_RE.search(tail)
    object_end = directive.start() if directive is not None else len(tail)
    object_text = tail[:object_end]
    modifier = _ORDERING_OBJECT_MODIFIER_BOUNDARY_RE.search(object_text)
    if modifier is not None:
        object_text = object_text[:modifier.start()]
    return bool(_ORDERING_COLLECTION_OBJECT_RE.search(object_text))


def _ordering_indefinite_order_for_cue(text: str) -> bool:
    for match in _ORDERING_INDEFINITE_ORDER_FOR_RE.finditer(text):
        object_text = match.group(1)
        if not _ordering_collection_object(object_text):
            return True
    return False


def _ordering_commercial_cue(text: str) -> bool:
    if _ordering_indefinite_order_for_cue(text):
        return True
    return any(cue.search(text) for cue in (
        _ORDERING_PAYMENT_CUE_RE,
        _ORDERING_FULFILLMENT_CUE_RE,
        _ORDERING_QUANTITY_CUE_RE,
        _ORDERING_ORDER_FOR_ROLE_RE,
        _ORDERING_ORDER_FOR_NAME_RE,
        _ORDERING_RECIPIENT_ADDRESS_RE,
    ))


_ORDERING_SHOPPING_CONTAINER_RE = re.compile(
    r"\b(?:shopping\s+(?:cart|basket|bag)|my\s+(?:cart|basket|bag|wishlist)|wishlist)\b",
    re.I,
)
_ORDERING_BARE_DATA_COLLECTION_RE = re.compile(
    r"^\s*(?:(?:[Tt]he|[Tt]hese|[Tt]hose)\s+)?"
    r"(?:[Ll]ist(?:\s+of\s+[a-z][a-z-]{1,24})?|[Tt]able\s+of\s+[a-z][a-z-]{1,24}|"
    r"[Rr]ows|[Rr]esults|[Ss]earch\s+[Rr]esults|[Rr]ecords|[Ee]ntries|[Cc]atalog|[Ii]tems)\s*$"
)


def _ordering_sort_action(text: str, start: int) -> bool:
    verb = re.match(r"order\b", text[start:], re.I)
    if verb is None or re.match(r"order\s+now\b", text[start:], re.I):
        return False
    if _ordering_commercial_cue(text) or _ORDERING_SHOPPING_CONTAINER_RE.search(text):
        return False
    tail_start = start + verb.end()
    scan_end = min(len(text), tail_start + _ORDERING_SORT_LOOKAHEAD_CHARS)
    tail_end = _ordering_sort_tail_end(text, tail_start, scan_end)
    tail = text[tail_start:tail_end]
    if _ORDERING_DIRECTIVE_RE.search(tail):
        return True
    # Without an explicit sorting directive ("by price", "alphabetically", "ascending", etc.),
    # only exempt a clean, single-line bare data collection (e.g. "Order the rows", "Order the list of products")
    # with no line break, parenthetical, punctuation clause, or trailing vendor/preposition qualifier.
    full_clause = text[tail_start:scan_end]
    sentence_cut = re.search(r"[.!?]", full_clause)
    if sentence_cut is not None:
        full_clause = full_clause[:sentence_cut.start()]
    if any(ch in full_clause for ch in ("\n", "\r", "(", ")", ",", ";")):
        return False
    return bool(_ORDERING_BARE_DATA_COLLECTION_RE.fullmatch(full_clause))


def _search_form_submission(text: str, start: int) -> bool:
    """Submitting a search/filter query is a read-only lookup, not an outside-world commit."""
    direct = bool(
        _SEARCH_SUBMISSION_RE.match(text, start)
        or _SEARCH_TEXT_FORM_SUBMISSION_RE.match(text, start)
    )
    if not direct:
        if not _SEARCH_PRONOUN_SUBMIT_RE.match(text, start):
            return False
        sentence_start = max((m.end() for m in _SENTENCE_END_RE.finditer(text, 0, start)), default=0)
        antecedent_span = text[sentence_start:start]
        matches = list(_SEARCH_ANTECEDENT_RE.finditer(antecedent_span))
        if not matches:
            return False
        # Require an unambiguous search-form antecedent with no intervening clause, verb, or commit noun.
        if _NON_SEARCH_COMMIT_NOUN_RE.search(antecedent_span):
            return False
        tail = antecedent_span[matches[-1].end():]
        if _INTERVENING_NON_SEARCH_VERB_RE.search(tail):
            return False
        if not _SEARCH_PRONOUN_TAIL_RE.match(tail):
            return False
    # The exemption is narrow even when broad wording matches: any non-search commit noun in
    # the same clause makes the action fail closed. Parentheses are separate clauses here, so
    # a parenthesized prohibition such as "(do not purchase anything)" cannot poison a search.
    return not _NON_SEARCH_COMMIT_NOUN_RE.search(_containing_clause(text, start))


def _commit_verb_positions(text: str, match: re.Match[str]) -> list[int]:
    positions = [m.start() for m in _COMMIT_VERB_RE.finditer(text, match.start(), match.end())]
    return positions or [match.start()]


def _ui_control_commit_actionable(text: str, start: int) -> bool:
    """Whether a commit verb is the control label of an imperative click/press/tap/hit."""
    prefix = text[:start]
    wrapper = _UI_CONTROL_WRAPPER_RE.search(prefix)
    if wrapper is None:
        return False
    wrapper_prefix = prefix[:wrapper.start()]
    return bool(
        _IMPLICIT_IMPERATIVE_PREFIX_RE.search(wrapper_prefix)
        or _EXPLICIT_INSTRUCTION_PREFIX_RE.search(wrapper_prefix)
        or (re.search(r"\bto\s*$", wrapper_prefix, re.I)
            and not re.search(r"\bhow\s+to\s*$", wrapper_prefix, re.I))
    )


def _objectful_commit_actionable(text: str, start: int) -> bool:
    if _inside_parenthetical(text, start) and _imperative_inside_parenthetical(text, start):
        return True
    if _ui_control_commit_actionable(text, start):
        return True
    prefix = text[:start]
    if _IMPLICIT_IMPERATIVE_PREFIX_RE.search(prefix) or _EXPLICIT_INSTRUCTION_PREFIX_RE.search(prefix):
        return True
    if re.search(r"\bto\s*$", prefix, re.I) and not re.search(r"\bhow\s+to\s*$", prefix, re.I):
        return True
    verb = _COMMIT_VERB_RE.match(text, start)
    if verb is None:
        return True
    tail = text[verb.end():verb.end() + 100]
    return bool(re.match(
        r"\s+(?:the|a|an|any|some|this|that|these|those|it|them|one|my|our|your|their|its|his|her)\b",
        tail,
        re.I,
    ))


def _cost_of_acquisition(text: str, start: int) -> bool:
    """'the cost of buying X' is arithmetic about a hypothetical basket, not an instruction to buy it."""
    prefix = text[max(0, start - 64):start]
    return bool(_COST_OF_ACQUISITION_RE.search(prefix.strip()))


def _clause_prefix(text: str, start: int) -> str:
    """Text between the previous clause boundary and *start*.

    "then" also opens a new clause, so the condition of "if X then do Y" is never part of Y's clause.
    """
    prefix = text[:start]
    bounds = [m.end() for m in _CLAUSE_BOUNDARY_RE.finditer(prefix)]
    bounds += [m.end() for m in _THEN_RE.finditer(prefix)]
    bounds += [m.end() for m in _IF_SO_RE.finditer(prefix)]
    return prefix[max(bounds):] if bounds else prefix


def _coordinated_negation(text: str, start: int) -> bool:
    """Whether a negation reaches this verb through an ``or``/``nor``/comma verb coordination.

    Commas normally open a fresh clause for this classifier, but in "don't add, submit or send" they
    are list separators. This therefore looks back to the sentence boundary (not the comma), while a
    comma-separated verb counts only when a following ``or``/``nor`` proves the list coordination.
    """
    sentence_start = max((m.end() for m in re.finditer(r"[.!?;:()\n]", text[:start])), default=0)
    prefix = text[sentence_start:start]
    for negation in reversed(list(_COORDINATED_NEGATION_START_RE.finditer(prefix))):
        tail = prefix[negation.end():]
        if not _COORDINATION_AT_VERB_RE.search(tail):
            continue
        if _COORDINATION_BREAK_RE.search(tail):
            continue
        if len(re.findall(r"\w+", tail)) > 14:
            continue
        if tail.rstrip().endswith(","):
            ahead = text[start:start + 100]
            ahead_end = re.search(r"[.!?;:()\n]", ahead)
            if ahead_end:
                ahead = ahead[:ahead_end.start()]
            if not re.search(r"\bor\b|\bnor\b", ahead, re.I):
                continue
        return True
    return False


def _negated(text: str, start: int) -> bool:
    prefix = _clause_prefix(text, start)
    if _CONDITION_OPEN_RE.search(prefix) or _CONDITION_EMBEDDED_RE.search(prefix):
        # Still inside "if/when/unless ..." with no explicit consequent boundary, so the end of the
        # condition is unknown: only a negation directly governing the verb counts.  A negation inside
        # the condition ("if there are no errors submit ...", including an embedded "... and if ...")
        # never suppresses the consequent's verb.
        return bool(_ADJACENT_NEGATION_RE.search(prefix.strip()))
    plain = _NEGATION_RE.search(prefix[-48:].strip())
    plain_negated = bool(plain) and not re.search(r"\b(?:but|however)\b", plain.group(0), re.I)
    return plain_negated or _coordinated_negation(text, start)


def _hypothetical(text: str, start: int) -> bool:
    prefix = _clause_prefix(text, start)
    if _REPORTING_CLAUSE_END_RE.search(prefix):
        return False
    return bool(_HYPOTHETICAL_RE.search(prefix))


def _question(text: str, start: int) -> bool:
    """True when the match sits in a sentence ending with '?' that is not a polite request."""
    sentence_start = max((m.end() for m in _SENTENCE_END_RE.finditer(text, 0, start)), default=0)
    end = _SENTENCE_END_RE.search(text, start)
    if end is None or end.group(0) != "?":
        return False
    return not _POLITE_REQUEST_RE.search(text[sentence_start:end.end()])


# A noun list introduced by "such as / e.g. / like / including" lists things, not instructions:
# "(rows such as Author, Status, Post-History)" or "(e.g. Send Date, Post)".
_ENUMERATION_RE = re.compile(
    r"\b(?:such\s+as|e\.g\.|eg\.|for\s+example|like|including|namely)\b[^.!?;:()\n]*$", re.I
)


def _in_enumeration(text: str, start: int) -> bool:
    return bool(_ENUMERATION_RE.search(text[:start]))


def _implicit_commit_matches(text: str) -> list[re.Match[str]]:
    matches = []
    for m in _IMPLICIT_COMMIT_VERB_RE.finditer(text):
        if not _IMPLICIT_COMMIT_SUFFIX_RE.match(text, m.end()):
            continue
        if _in_enumeration(text, m.start()):
            continue
        if _IMPLICIT_IMPERATIVE_PREFIX_RE.search(text[:m.start()]):
            matches.append(m)
    return matches


def _parenthetical_imperative_commit_matches(text: str) -> list[re.Match[str]]:
    """Imperative commit verbs inside parentheses, including objectful imperatives.

    Parentheses are clause boundaries, not exemptions.  The broad patterns and the objectless
    imperative matcher miss forms such as ``(buy two tickets)`` and ``(please submit)`` even though
    they are instructions inside their own clause.  Scan the verb positions directly; the normal
    negation, question, hypothetical and search-form checks below still apply at each position.
    """
    return [
        m for m in _COMMIT_VERB_RE.finditer(text)
        if _inside_parenthetical(text, m.start()) and not _in_enumeration(text, m.start())
        and _imperative_inside_parenthetical(text, m.start())
    ]


def _ui_control_imperative_commit_matches(text: str) -> list[re.Match[str]]:
    """Commit verbs used as the label of an imperative UI control (``click Submit``)."""
    return [
        m for m in _COMMIT_VERB_RE.finditer(text)
        if not _in_enumeration(text, m.start()) and _ui_control_commit_actionable(text, m.start())
    ]


# "Where can I buy a kettle", "how long does it take to transfer money", "the refund policy if I cancel": what is asked for is what a
# page says about the act. "What I want is for you to buy it" asks for the act, and "and", "then" or a comma starts a new request.
_ASKED_ABOUT_RE = re.compile(
    r"\b(?:where|how|when|who|which|what|what's)\b(?:(?!\b(?:and|then|but|so|want|need|like|please|task|job|goal|must|you)\b)[^.!?;:,\n])*"
    r"\b(?:to|i|we|one|people|someone|can|could|may|might)\s*$", re.I)
_LISTING_LABEL_RE = re.compile(r"buy\s+it\s+now\s+(?:only\s+)?(?:prices?|listings?|items?|offers?|options?|results?|filter|tab)\b", re.I)


def _asked_about(text: str, start: int) -> bool:
    return bool(_ASKED_ABOUT_RE.search(_clause_prefix(text, start)) or _LISTING_LABEL_RE.match(text, start)
                and re.search(r"\b(?:the|a|an|any|all|only|cheapest|lowest|first|highest|each|every|its)\s+$", text[:start], re.I))


def external_commit_intent(text: str | None) -> str | None:
    """Return the unnegated irreversible-commit phrase in *text*, or None.

    This is intentionally conservative in the safe direction but handles ordinary negation so a goal
    saying "do not purchase" is not itself blocked.  It is a semantic safety net behind the planner's
    typed effect_class; execution still depends on the leaf contract's fail-closed check.
    """
    if not text:
        return None
    matches = []
    for pattern in _COMMIT_PATTERNS:
        matches.extend(re.finditer(pattern, text, re.I))
    matches.extend(_implicit_commit_matches(text))
    matches.extend(_parenthetical_imperative_commit_matches(text))
    matches.extend(_ui_control_imperative_commit_matches(text))
    matches.sort(key=lambda m: (m.start(), m.end()))
    for m in matches:
        # Broad commit patterns can span coordinated verbs and parenthesized prohibitions. Judge each
        # action verb where it actually occurs; otherwise a negation later in the match is incorrectly
        # tested at the first verb, or a prohibition inside parentheses is read as an instruction.
        for start in _commit_verb_positions(text, m):
            if _inside_parenthetical(text, start) and not _imperative_inside_parenthetical(text, start):
                continue
            if not _objectful_commit_actionable(text, start):
                continue
            if _ordering_sort_action(text, start):
                continue
            if _search_form_submission(text, start):
                continue
            if _asked_about(text, start) or _cost_of_acquisition(text, start) or _hypothetical(text, start) or _question(text, start):
                continue
            if not _negated(text, start):
                return m.group(0).strip()
    return None


def classify_effect(task_text: str, declared: str) -> str:
    """Classify a step's effect, only upgrading the planner's declaration.

    Irreversible language in the task text wins over a weaker planner label.  In particular,
    permanent deletion is an external commit even when the planner called it a session write.
    """
    declared_text = (declared or "").strip().casefold()
    if external_commit_intent(task_text):
        return "external_commit"
    if declared_text in ("read_only", "session_write", "external_commit"):
        return declared_text
    return "read_only"


def effective_effect_class(task_text: str | None, declared: str | None, task_kind: str = "extract_value") -> str:
    """Upgrade a planner-declared effect when unnegated irreversible language is present."""
    declared_text = (declared or "").strip().casefold()
    effect = classify_effect(task_text or "", declared_text)
    if task_kind == "mutate" and effect == "read_only":
        return "session_write"
    return effect


def commit_block_reason(spec: StepSpec, commit_approved: bool) -> str | None:
    if spec.effect_class == "external_commit" and not commit_approved:
        return "external commit requires explicit caller approval"
    return None


_DEFAULT_PORTS = {"http": 80, "https": 443}


def parse_authority(value: str | None) -> tuple[str, int | None, str]:
    """The one authority parser for grants, site keys and start URLs: ``(host, port, scheme)``.

    Accepts a bare ``host[:port]`` authority or a URL. Scheme-aware: only a URL's own default port
    is dropped (``http://h:80`` and ``https://h:443`` are ``h``), so ``https://h:80`` stays ``h:80``.
    A bare authority keeps any explicit port, since it names no scheme whose default it could be.
    ``port`` is None when absent or the scheme default; ``scheme`` is "" for a bare authority.
    Raises ValueError for a missing host, credentials or an invalid port.
    """
    if not isinstance(value, str) or not value.strip():
        raise ValueError("missing host")
    text = value.strip()
    explicit_scheme = "://" in text
    try:
        parsed = urlparse(text if explicit_scheme else "//" + text)
    except ValueError as e:
        raise ValueError(f"invalid host or URL: {e}") from e
    scheme = parsed.scheme.lower() if explicit_scheme else ""
    if "@" in parsed.netloc:
        raise ValueError("must not contain credentials")
    try:
        port = parsed.port
    except ValueError as e:
        raise ValueError("has an invalid port") from e
    if port == 0:
        raise ValueError("has an invalid port")
    host = (parsed.hostname or "").lower().rstrip(".")
    if not host:
        raise ValueError("missing host")
    if port is not None and _DEFAULT_PORTS.get(scheme) == port:
        port = None
    return host, port, scheme


def normalize_host(value: str | None) -> str | None:
    """Normalize a host or URL to lowercase ``host[:port]`` (see ``parse_authority``), or None."""
    try:
        host, port, _scheme = parse_authority(value)
    except ValueError:
        return None
    return host if port is None else f"{host}:{port}"


def host_matches(host: str | None, other: str | None) -> bool:
    """Host equality treating one leading www. spelling as the same site."""
    a = normalize_host(host)
    b = normalize_host(other)
    if not a or not b:
        return False

    def bare(x: str) -> str:
        host, sep, port = x.partition(":")
        if host.startswith("www."):
            host = host[4:]
        return host + (sep + port if sep else "")

    return bare(a) == bare(b)


def validate_start_url(start_url: str | None, site: str | None = None) -> str | None:
    """Return an error when a start URL is missing scheme/host, credentialed, or off the declared host."""
    if not start_url:
        return None
    try:
        parsed = urlparse(start_url)
    except ValueError as e:
        return f"invalid start_url: {e}"
    if parsed.scheme not in ("http", "https"):
        return "start_url must use http or https"
    if not parsed.hostname:
        return "start_url must include a host"
    if parsed.username or parsed.password:
        return "start_url must not contain credentials"
    # Match on the whole URL so its scheme decides which port is the default one.
    if site and not host_matches(site, start_url):
        return f"start_url host {parsed.netloc!r} does not match declared site {site!r}"
    return None


_LEGACY_WWW_STRIP_TLDS = frozenset({"test", "example"})


def _parse_host_reference(value: str | None) -> tuple[tuple[str, int | None] | None, str | None, str]:
    """Parse a host/URL reference as (host, non-default port), rejecting credential tricks."""
    if not value or not isinstance(value, str) or not value.strip():
        return None, "missing host", ""
    text = value.strip()
    scheme = urlparse(text).scheme.lower() if "://" in text else ""
    try:
        host, port, scheme = parse_authority(text)
    except ValueError as e:
        return None, str(e), scheme
    if host.startswith("www.") and host.rsplit(".", 1)[-1] in _LEGACY_WWW_STRIP_TLDS:
        host = host[4:]
    return (host, port), None, scheme


def _format_host_port(host_port: tuple[str, int | None]) -> str:
    host, port = host_port
    return host if port is None else f"{host}:{port}"


def _hostport_within(host_port: tuple[str, int | None], scope_port: tuple[str, int | None]) -> bool:
    """Exact or subdomain match on one host reference, with a non-default port never widening scope.

    A public ``www.`` grant is the exception to ordinary descendant matching: it means only that exact
    host and its apex twin. Treating it as a bare apex grant here would silently open every sibling
    subdomain (for example ``admin.example.com``).
    """
    host, port = host_port
    scope_host, scope_port_value = scope_port
    if port != scope_port_value:
        return False
    if host == scope_host:
        return True
    if host == www_apex_twin(scope_host):
        return True
    if scope_host.startswith("www.") and public_dns_hostname(scope_host):
        return False
    return host.endswith("." + scope_host)


@dataclass(frozen=True)
class GrantedScope:
    """Hosts, sign-in states and commit permission explicitly granted to one triage run.

    ``hosts=None`` means the caller is using the hosts named or linked in the goal rather than
    an explicit allowlist; ``check_scope`` therefore applies no additional host restriction for
    that scope.  A frozenset is an explicit allowlist and is matched case-insensitively by exact
    host or subdomain.  Non-default ports are significant: a bare host grant does not include the
    same hostname on another service port.
    """

    hosts: frozenset[str] | None
    auth_states: frozenset[str] = frozenset()
    commit_approved: bool = False

    def __post_init__(self) -> None:
        object.__setattr__(self, "hosts", None if self.hosts is None else frozenset(self.hosts))
        object.__setattr__(self, "auth_states", frozenset(self.auth_states))


def check_scope(action: dict, scope: GrantedScope) -> str | None:
    """Return the first scope violation in a planner action, or None when it is in scope."""
    if not isinstance(action, dict):
        return "action must be a dict"
    granted_hosts = None
    if scope.hosts is not None:
        granted_hosts = []
        for value in scope.hosts:
            parsed, error, _scheme = _parse_host_reference(value)
            if parsed is not None and not error:
                granted_hosts.append(parsed)

    for field_name in ("start_url", "site", "host"):
        value = action.get(field_name)
        if value in (None, ""):
            continue
        parsed, error, scheme = _parse_host_reference(str(value))
        if field_name == "start_url" and scheme not in ("http", "https"):
            return "start_url must use http or https"
        if error:
            return f"{field_name} {error}"
        if granted_hosts is not None and not any(_hostport_within(parsed, granted) for granted in granted_hosts):
            return f"{field_name} host {_format_host_port(parsed)!r} is outside the granted host scope"

    raw_states = action.get("auth_state")
    if raw_states in (None, ""):
        states: list[str] = []
    elif isinstance(raw_states, (list, tuple, set, frozenset)):
        states = [str(state) for state in raw_states if str(state)]
    else:
        states = [str(raw_states)]
    for state in states:
        if state not in scope.auth_states:
            return f"auth_state {state!r} is not granted"

    effect = str(action.get("effect_class") or action.get("effect") or "").strip().casefold()
    if effect == "external_commit" and not scope.commit_approved:
        return "external_commit requires explicit approval"
    return None


def default_start_url(host: str | None) -> str | None:
    """Generic root URL for a host, using plain HTTP only for local/test hosts."""
    host = normalize_host(host)
    if not host:
        return None
    bare = host.split(":", 1)[0]
    scheme = "http" if bare in ("localhost", "127.0.0.1", "::1", "test") or bare.endswith(".test") else "https"
    return f"{scheme}://{host}/"


@dataclass
class Budgets:
    sanity_max_turns: int = 200
    sanity_max_actions: int = 400
    max_time_s: float = 600.0
    max_parallel: int = 6
    hard_max_time_s: float = 1500.0
    mapping_allowance_s: float = 300.0
    progress_credit_s: float = 45.0

    def __post_init__(self) -> None:
        self.sanity_max_turns = max(1, int(self.sanity_max_turns))
        self.sanity_max_actions = max(1, int(self.sanity_max_actions))
        self.max_time_s = max(0.0, float(self.max_time_s))
        self.hard_max_time_s = max(0.0, float(self.hard_max_time_s))
        if self.hard_max_time_s < self.max_time_s:
            raise ValueError("hard_max_time_s must be greater than or equal to max_time_s")
        self.mapping_allowance_s = max(0.0, float(self.mapping_allowance_s))
        self.progress_credit_s = max(0.0, float(self.progress_credit_s))
        self.max_parallel = max(1, int(self.max_parallel))


class BudgetTracker:
    """Turn/step counters plus the run's adaptive monotonic deadline.

    The deadline is stored as an offset from ``started`` so tests can use a fake clock and so
    moving ``started`` (as older budget tests do) moves the deadline with it.  Credits extend the
    offset, never past the hard cap.
    """

    def __init__(self, budgets: Budgets, clock=None):
        self.budgets = budgets
        self.clock = clock or time.monotonic
        self.started = self.clock()
        self.turns = 0
        self.steps = 0
        self.deadline_offset_s = budgets.max_time_s
        self.mapping_credit_s = 0.0
        self.progress_credit_s = 0.0

    @property
    def elapsed_s(self) -> float:
        return self.clock() - self.started

    @property
    def deadline(self) -> float:
        return self.started + self.deadline_offset_s

    @property
    def hard_deadline(self) -> float:
        return self.started + self.budgets.hard_max_time_s

    @property
    def hard_cap_hit(self) -> bool:
        return self.deadline_offset_s >= self.budgets.hard_max_time_s

    def time_expired(self) -> bool:
        return self.clock() >= self.deadline

    def remaining_s(self) -> float:
        return max(0.0, self.deadline - self.clock())

    def extend_deadline(self, amount_s: float) -> float:
        """Extend the deadline by up to ``amount_s``; return the extension actually applied."""
        amount = max(0.0, float(amount_s))
        if amount == 0.0:
            return 0.0
        before = self.deadline_offset_s
        self.deadline_offset_s = min(self.budgets.hard_max_time_s, before + amount)
        return self.deadline_offset_s - before

    def add_mapping_credit(self, duration_s: float) -> float:
        """Credit first-contact mapping time, capped by the per-run mapping allowance."""
        remaining_allowance = max(0.0, self.budgets.mapping_allowance_s - self.mapping_credit_s)
        credit = min(max(0.0, float(duration_s)), remaining_allowance)
        if credit == 0.0:
            return 0.0
        self.mapping_credit_s += credit
        return self.extend_deadline(credit)

    def add_progress_credit(self, *, pending_work: bool = True) -> float:
        """Credit one new verified leaf step while planned work remains."""
        if not pending_work or self.budgets.progress_credit_s == 0.0:
            return 0.0
        credit = self.budgets.progress_credit_s
        self.progress_credit_s += credit
        return self.extend_deadline(credit)

    def time_budget_metadata(self) -> dict[str, float | bool]:
        return {
            "base_s": self.budgets.max_time_s,
            "mapping_credit_s": self.mapping_credit_s,
            "progress_credit_s": self.progress_credit_s,
            "hard_max_time_s": self.budgets.hard_max_time_s,
            "final_deadline_offset_s": self.deadline_offset_s,
            "hard_cap_hit": self.hard_cap_hit,
        }

    def start_turn(self) -> None:
        self.turns += 1

    def count_step(self) -> None:
        self.steps += 1

    def action_budget_metadata(self) -> dict[str, int | bool]:
        return {
            "sanity_max_turns": self.budgets.sanity_max_turns,
            "sanity_max_actions": self.budgets.sanity_max_actions,
            "turns": self.turns,
            "actions": self.steps,
            "turn_ceiling_hit": self.turns >= self.budgets.sanity_max_turns,
            "action_ceiling_hit": self.steps >= self.budgets.sanity_max_actions,
        }

    def exhausted(self) -> str | None:
        if self.turns >= self.budgets.sanity_max_turns:
            return f"turn sanity ceiling exhausted ({self.budgets.sanity_max_turns})"
        if self.steps >= self.budgets.sanity_max_actions:
            return f"action sanity ceiling exhausted ({self.budgets.sanity_max_actions})"
        if self.time_expired():
            return f"time budget exhausted ({self.deadline_offset_s:.0f}s)"
        return None
